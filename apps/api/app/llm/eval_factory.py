"""Which model evaluates interviews, decided at worker start-up.

Why this exists: the default model name in S6 (`gemini-2.0-flash`) was shut down by Google on 1 June 2026, so a worker
that trusted a hard-coded name would dead-letter every evaluation. So:
  1. GEMINI_MODEL, if set, is used as given;
  2. otherwise the worker asks the API which models this key can use and takes the newest "flash" generateContent model;
  3. with no Gemini key (or EVAL_PROVIDER=groq) it evaluates with Groq (OpenAI-compatible, gpt-oss-120b by default).
The evaluation CODE (verifier, reconcile, evidence gate) is identical whichever model is behind it: a weaker model gives
fewer verified quotes and more "needs review", never an unverified score.
"""
from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx
from pydantic import ValidationError

from app.config import Settings
from app.llm import base
from app.llm.gemini_eval import GeminiEvaluator, _Outcome, _short_error
from app.llm.groq_turn import request_params

log = logging.getLogger(__name__)
EVAL_MAX_OUT = 4096


class GroqEvaluator(GeminiEvaluator):
    """Same prompts, parsers and retry policy as GeminiEvaluator; only the wire format differs."""

    def __init__(self, api_key: str, *, client: httpx.AsyncClient, model: str, url: str, **kw: Any) -> None:
        super().__init__(api_key, client=client, model=model, max_output_tokens=EVAL_MAX_OUT, **kw)
        self._url = url

    async def _call(self, system: str, user: str, deadline: float, parse) -> _Outcome:
        remaining = self._remaining(deadline)
        if remaining <= 0:
            return _Outcome("timeout")
        body = request_params(self._model)
        body.update({"model": self._model, "max_tokens": EVAL_MAX_OUT,
                     "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        try:
            data = await base.post_json(self._client, self._url, headers={"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"},
                                        body=body, timeout_s=remaining)
        except base.LlmTimeout:
            return _Outcome("timeout")
        except base.LlmRateLimited as e:
            return _Outcome("ratelimited", retry_after=e.retry_after)
        except base.LlmBadResponse:
            return _Outcome("transport")
        try:
            text = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            return _Outcome("invalid", error="response had no message content")
        try:
            obj = base.extract_json(text)
        except ValueError as e:
            return _Outcome("invalid", raw=text, error=f"not JSON: {e}")
        try:
            return _Outcome("ok", value=parse(obj))
        except (ValueError, ValidationError) as e:
            return _Outcome("invalid", raw=text, error=_short_error(e))


_VERSION = re.compile(r"gemini-(\d+)(?:\.(\d+))?-flash$")


def pick_gemini_model(listed: list[dict[str, Any]]) -> str | None:
    """Newest stable `gemini-N[.M]-flash` that supports generateContent (no -lite, -image, -preview, -tts, -live)."""
    best: tuple[tuple[int, int], str] | None = None
    for m in listed:
        name = str(m.get("name", "")).removeprefix("models/")
        mo = _VERSION.fullmatch(name)
        if not mo or "generateContent" not in (m.get("supportedGenerationMethods") or []):
            continue
        ver = (int(mo.group(1)), int(mo.group(2) or 0))
        if best is None or ver > best[0]:
            best = (ver, name)
    return best[1] if best else None


async def resolve_gemini_model(client: httpx.AsyncClient, key: str, base_url: str, configured: str, *, explicit: bool) -> str:
    return (await _resolve_gemini(client, key, base_url, configured, explicit=explicit))[0]


async def _resolve_gemini(client: httpx.AsyncClient, key: str, base_url: str, configured: str, *, explicit: bool) -> tuple[str, bool]:
    """-> (model, key_rejected). `key_rejected` = Google answered the model list with 400/401/403, i.e. this key cannot be used."""
    if explicit:
        return configured, False
    try:
        r = await client.get(f"{base_url.rstrip('/')}/models", headers={"x-goog-api-key": key}, params={"pageSize": 200}, timeout=10.0)
        if r.status_code == 200:
            picked = pick_gemini_model(r.json().get("models", []))
            if picked:
                log.info("evaluation model resolved to %s", picked)
                return picked, False
        log.warning("could not list Gemini models (HTTP %s); using %s", r.status_code, configured)
        return configured, r.status_code in (400, 401, 403)
    except (httpx.HTTPError, ValueError):
        log.warning("could not list Gemini models; using %s", configured)
    return configured, False


async def build_evaluator(s: Settings, client: httpx.AsyncClient, *, gemini_model_explicit: bool = False):
    """-> an EvaluatorPort, or None when no provider key is configured."""
    use_gemini = s.eval_provider in ("gemini", "auto") and bool(s.gemini_api_key)
    if use_gemini:
        model, rejected = await _resolve_gemini(client, s.gemini_api_key, s.gemini_base_url, s.gemini_model, explicit=gemini_model_explicit)
        if rejected and s.eval_provider == "auto" and s.groq_api_key:        # a bad key would fail EVERY evaluation: use Groq instead
            log.error("GEMINI_API_KEY was rejected by Google (invalid or not enabled): evaluating with Groq %s instead. Fix or remove the key.", s.eval_groq_model)
            return GroqEvaluator(s.groq_api_key, client=client, model=s.eval_groq_model, url=s.groq_url)
        return GeminiEvaluator(s.gemini_api_key, client=client, model=model, base_url=s.gemini_base_url, max_output_tokens=EVAL_MAX_OUT)
    if s.eval_provider in ("groq", "auto") and s.groq_api_key:
        return GroqEvaluator(s.groq_api_key, client=client, model=s.eval_groq_model, url=s.groq_url)
    return None
