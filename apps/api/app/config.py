"""Settings from the environment. A `.env` file (repo root or apps/api) is read too, but a real environment variable always
wins, so `$env:GNANI_API_KEY = ...` in PowerShell and docker-compose `environment:` keep working.

Kept dependency-free on purpose: os.environ + a frozen dataclass.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv() -> None:
    """Minimal KEY=VALUE reader (no export, no interpolation). Never overrides a variable that is already set; never logs values."""
    here = Path(__file__).resolve()
    for d in (Path.cwd(), here.parents[1], here.parents[3]):          # cwd, apps/api, repo root
        f = d / ".env"
        if not f.is_file():
            continue
        try:
            for raw in f.read_text(encoding="utf-8-sig").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                k, v = k.strip(), v.strip()
                if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                    v = v[1:-1]
                if k and k not in os.environ:
                    os.environ[k] = v
        except OSError:
            pass


_load_dotenv()


def _f(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Settings:
    database_url: str = _f("DATABASE_URL", "postgresql://interviewer:interviewer@localhost:5432/interviewer")
    gnani_api_key: str = _f("GNANI_API_KEY", "")
    gnani_stt_url: str = _f("GNANI_STT_URL", "wss://api.vachana.ai/stt/v3/stream")
    gnani_tts_url: str = _f("GNANI_TTS_URL", "wss://api.vachana.ai/api/v1/tts")
    gnani_voice: str = _f("GNANI_VOICE", "Shivani")
    # LLM adapters (S5). Keys are secrets: never log, print, or echo them.
    groq_api_key: str = _f("GROQ_API_KEY", "")
    groq_url: str = _f("GROQ_URL", "https://api.groq.com/openai/v1/chat/completions")
    # Measured on the owner's key: llama-3.* are NOT available (404 model_not_found); gpt-oss-20b answers in ~0.5 s.
    groq_model: str = _f("GROQ_MODEL", "openai/gpt-oss-20b")
    groq_fallback_model: str = _f("GROQ_FALLBACK_MODEL", "openai/gpt-oss-120b")
    gemini_api_key: str = _f("GEMINI_API_KEY", "")
    gemini_base_url: str = _f("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")
    gemini_model: str = _f("GEMINI_MODEL", "gemini-3.5-flash")
    lease_ttl_s: float = float(_f("LEASE_TTL_S", "15"))
    lease_renew_s: float = float(_f("LEASE_RENEW_S", "5"))
    instance_id: str = _f("INSTANCE_ID", f"web-{os.getpid()}")
    # HMAC key for WS session tokens (>= 16 bytes). Empty = gateway refuses every token. Never log it.
    session_token_secret: str = _f("SESSION_TOKEN_SECRET", "")
    ws_token_ttl_s: float = float(_f("WS_TOKEN_TTL_S", "30"))
    # ---- product (S7) ----
    recruiter_token: str = _f("RECRUITER_TOKEN", "")            # empty = recruiter API disabled (safe default)
    public_web_url: str = _f("PUBLIC_WEB_URL", "http://localhost:3000")
    cors_origins: str = _f("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000")
    trust_proxy: bool = _f("TRUST_PROXY", "0") == "1"           # honour X-Forwarded-For (only behind your own proxy)
    app_role: str = _f("APP_ROLE", "all")                       # web | worker | all
    eval_provider: str = _f("EVAL_PROVIDER", "auto")            # gemini | groq | auto
    eval_groq_model: str = _f("EVAL_GROQ_MODEL", "openai/gpt-oss-120b")
    worker_poll_s: float = float(_f("WORKER_POLL_S", "2"))
    rate_limit_scale: float = float(_f("RATE_LIMIT_SCALE", "1"))   # >1 only for load tests; production leaves it at 1
    auto_migrate: bool = _f("AUTO_MIGRATE", "1") == "1"


settings = Settings()
