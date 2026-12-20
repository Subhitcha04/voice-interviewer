"""Publish a ready-made demo interview through the real API and print the candidate link.

    python -m scripts.seed_demo      # uses API_URL (default http://localhost:8000) and RECRUITER_TOKEN
"""
from __future__ import annotations

import os
import sys

import httpx

import app.config  # noqa: F401  (loads .env)

API = os.environ.get("API_URL", "http://localhost:8000").rstrip("/")
DEMO = {
    "title": "Backend Engineer (demo)", "jd": "Builds and operates payment APIs used by thousands of merchants.", "duration_min": 20,
    "competencies": [
        {"label": "API design", "weight": 2,
         "questions": ["How would you design a payments endpoint so that a client can safely retry it?",
                       "Walk me through making a create-payment call idempotent."],
         "expected_points": ["idempotency key", "deduplicate on the server", "consistent response on retry", "transactions"]},
        {"label": "Debugging in production", "weight": 1,
         "questions": ["Tell me about a time a service was slow in production. How did you find the cause?"],
         "expected_points": ["metrics or tracing", "narrowing down the cause", "fix and verification", "what changed afterwards"]},
    ],
}


def main() -> int:
    token = os.environ.get("RECRUITER_TOKEN", "")
    if not token:
        print("RECRUITER_TOKEN is not set (put it in .env or your shell).", file=sys.stderr)
        return 2
    try:
        r = httpx.post(f"{API}/api/interviews", json=DEMO, headers={"Authorization": f"Bearer {token}"}, timeout=20)
    except httpx.HTTPError as e:
        print(f"Could not reach the API at {API}: {e}. Is it running?", file=sys.stderr)
        return 1
    if r.status_code != 200:
        print(f"API said {r.status_code}: {r.text[:300]}", file=sys.stderr)
        return 1
    print("Demo interview published.\nCandidate link:", r.json()["share_url"])
    print("Hiring team: open the web app and sign in with your RECRUITER_TOKEN.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
