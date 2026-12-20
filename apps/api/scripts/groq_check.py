"""Diagnose why the live Groq adapter returns None (runner records LLM_FAILED).

    .\\.venv\\Scripts\\python.exe -m scripts.groq_check

Prints HTTP status, latency and Groq's error text for one raw call, then runs the real GroqTurnJudge with
the same 2.5 s budget the interview uses, cold and warm. The key is read from the environment and never
printed; the test answer is a fixed sentence, not candidate data.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time

import httpx

from app.config import settings
from app.engine.ports import TurnRequest
from app.llm.groq_turn import GroqTurnJudge, request_params


async def main() -> int:
    if not settings.groq_api_key:
        print("GROQ_API_KEY is not set in this window")
        return 1
    headers = {"Authorization": f"Bearer {settings.groq_api_key}"}
    async with httpx.AsyncClient() as client:
        try:
            r = await client.get(settings.groq_url.rsplit("/chat/", 1)[0] + "/models", headers=headers, timeout=15)
            ids = sorted(m["id"] for m in r.json().get("data", [])) if r.status_code == 200 else []
            print(f"models available to this key (status {r.status_code}):")
            for i in ids:
                print("  ", i)
        except Exception as e:  # noqa: BLE001 - diagnostic only
            print(f"could not list models: {type(e).__name__}: {e}")
        for model in (settings.groq_model, settings.groq_fallback_model):
            body = {**request_params(model), "model": model,
                    "messages": [{"role": "user", "content": 'Reply with the JSON object {"ok": true}'}]}
            t = time.monotonic()
            try:
                r = await client.post(settings.groq_url, headers=headers, json=body, timeout=15)
                ms = (time.monotonic() - t) * 1000
                text = r.text if r.status_code != 200 else json.dumps(r.json()["choices"][0]["message"])
                print(f"raw  model={model}  status={r.status_code}  {ms:.0f} ms  {text[:300]}")
            except Exception as e:  # noqa: BLE001 - diagnostic only
                print(f"raw  model={model}  EXCEPTION {type(e).__name__}: {e}")

        judge = GroqTurnJudge(settings.groq_api_key, client=client, model=settings.groq_model,
                              fallback_model=settings.groq_fallback_model, url=settings.groq_url)
        req = TurnRequest("How do you make payment retries safe?", ("idempotency", "pagination"),
                          "I would send an idempotency key and store the response against a unique constraint.",
                          ("next_question", "probe"), 0, ())
        for label in ("adapter (warm connection)", "adapter (2nd call)"):
            t = time.monotonic()
            j = await judge.judge(req, timeout_ms=2500)
            ms = (time.monotonic() - t) * 1000
            print(f"{label}: {'OK depth=' + str(j.depth) + ' action=' + j.recommended_action if j else 'None (failed)'}  {ms:.0f} ms")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
