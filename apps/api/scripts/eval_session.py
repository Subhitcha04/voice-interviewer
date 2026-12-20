"""Evaluate one exported session offline (S6 gate). No database needed.

    $env:GEMINI_API_KEY = "..."          # never printed, never logged
    .\\.venv\\Scripts\\python.exe -m scripts.eval_session --events ..\\..\\s5_events.json --dev-config [--out report.json]

--events      JSON from GET /dev/events/{sid}: {"session_id", "events": [...]} (or a bare list)
--dev-config  use the five-question DEV_CONFIG of scripts/dev_gateway.py; else pass --config FILE.json
              (the EvalConfig shape: rubric_version, weights, questions[{id, competency, expected_points}]).
The printed report contains the candidate's words (quotes): treat the output as personal data.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

import httpx

from app.config import settings
from app.evaluation.pipeline import EvaluationIncomplete, evaluate
from app.evaluation.transcript import EvalConfig, QuestionCfg
from app.llm.gemini_eval import GeminiEvaluator


def dev_eval_config() -> EvalConfig:
    from scripts.dev_gateway import DEV_CONFIG
    return EvalConfig(
        rubric_version="dev-1", weights=dict(DEV_CONFIG.weights),
        questions=[QuestionCfg(id=q.id, competency=q.competency, expected_points=list(q.expected_points))
                   for q in DEV_CONFIG.questions])


async def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--events", required=True, type=Path)
    ap.add_argument("--config", type=Path)
    ap.add_argument("--dev-config", action="store_true")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    if not settings.gemini_api_key:
        print("GEMINI_API_KEY is not set", file=sys.stderr)
        return 2
    raw = json.loads(a.events.read_text(encoding="utf-8-sig"))
    events, sid = (raw, "offline") if isinstance(raw, list) else (raw["events"], raw.get("session_id", "offline"))
    if a.dev_config:
        cfg = dev_eval_config()
    elif a.config:
        cfg = EvalConfig.model_validate_json(a.config.read_text(encoding="utf-8-sig"))
    else:
        print("pass --dev-config or --config", file=sys.stderr)
        return 2
    async with httpx.AsyncClient() as client:
        ev = GeminiEvaluator(settings.gemini_api_key, client=client, model=settings.gemini_model,
                             base_url=settings.gemini_base_url)
        try:
            report = await evaluate(session_id=sid, events=events, cfg=cfg, evaluator=ev)
        except EvaluationIncomplete as e:
            print(f"evaluation incomplete (nothing published): {e}", file=sys.stderr)
            return 1
    out = report.model_dump_json(indent=2)
    if a.out:
        a.out.write_text(out, encoding="utf-8")
        print(f"wrote {a.out}")
    else:
        print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
