"""Background worker: evaluation jobs + the completion sweeper.   python -m app.worker

Stateless and horizontally scalable: any number of workers claim jobs with FOR UPDATE SKIP LOCKED. A worker that crashes
mid-job leaves a visibility timeout behind and another worker takes the job over (jobs/queue.py).
Also started inside the web process when APP_ROLE=all (single-container deployments).
"""
from __future__ import annotations

import asyncio
import logging
import os
import signal

import asyncpg
import httpx

from app.config import settings
from app.db.migrate import apply_schema
from app.jobs.eval_worker import PgEvalStore, run_once
from app.llm.eval_factory import build_evaluator
from app.observability import METRICS
from app.product.completion import sweep

log = logging.getLogger("worker")
SWEEP_EVERY_S = 30.0
ERROR_PAUSE_S = 3.0           # a failing job is requeued at once; do not hot-loop on a provider outage


async def run_worker(pool: asyncpg.Pool, evaluator, stop: asyncio.Event, *, worker_id: str, poll_s: float = 2.0) -> None:
    store = PgEvalStore(pool)
    last_sweep = 0.0
    loop = asyncio.get_running_loop()
    while not stop.is_set():
        try:
            if loop.time() - last_sweep > SWEEP_EVERY_S:
                last_sweep = loop.time()
                r = await sweep(pool)
                if r["enqueued"] or r["abandoned"]:
                    log.info("sweep: %s", r)
            outcome = await run_once(pool, worker_id, store, evaluator) if evaluator is not None else None
        except Exception as e:  # noqa: BLE001 - the loop must survive a DB blip
            log.error("worker loop error: %s", type(e).__name__)
            outcome = "failed"
        if outcome is not None:
            METRICS.inc("vi_eval_jobs_total", outcome=outcome)
        delay = ERROR_PAUSE_S if outcome == "failed" else (0.0 if outcome else poll_s)
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay) if delay else await asyncio.sleep(0)
        except asyncio.TimeoutError:
            pass


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    pool = await asyncpg.create_pool(settings.database_url, min_size=1, max_size=4)
    if settings.auto_migrate:
        async with pool.acquire() as c:
            await apply_schema(c)
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        except NotImplementedError:      # Windows event loops
            pass
    async with httpx.AsyncClient() as client:
        evaluator = await build_evaluator(settings, client, gemini_model_explicit="GEMINI_MODEL" in os.environ)
        if evaluator is None:
            log.error("no GEMINI_API_KEY or GROQ_API_KEY: evaluations will queue but not run")
        await run_worker(pool, evaluator, stop, worker_id=f"worker-{os.getpid()}", poll_s=settings.worker_poll_s)
    await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
