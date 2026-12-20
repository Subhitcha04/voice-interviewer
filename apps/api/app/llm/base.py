"""Shared plumbing for the LLM adapters (S5): versioned prompts, JSON extraction, one HTTP POST.

Design notes
------------
* Prompts live in ``app/prompts/*.md`` and are *versioned in the file itself* (a ``version:``
  header line). ``PromptBundle`` also hashes the raw file, so any edit to the wording changes
  the hash even when the version label is left the same. The adapters expose this hash and the
  runner stamps it onto every AGENT_DECISION event, so a replayed interview can be tied back to
  the exact prompt that produced it.
* Rendering substitutes only ``{{name}}`` placeholders. It deliberately does NOT use
  ``str.format`` because the prompt bodies contain literal JSON braces (the output schema) that
  ``format`` would try to interpret.
* ``extract_json`` pulls the first balanced JSON object out of a model reply, tolerating code
  fences and surrounding prose (models add both even when told not to). It never evaluates the
  string; it finds the object span and hands it to ``json.loads``.
* Transport errors are mapped to three typed exceptions so each adapter can apply its own retry
  policy (repair / fallback model / 429 backoff) without re-parsing httpx internals.
"""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

import httpx

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"

_VERSION_RE = re.compile(r"^version:\s*(.+?)\s*$", re.MULTILINE)
_VAR_RE = re.compile(r"\{\{\s*(\w+)\s*\}\}")


class LlmError(Exception):
    """Base for recoverable LLM transport problems (the adapter decides what to do)."""


class LlmTimeout(LlmError):
    """The request did not return within the budget."""


class LlmRateLimited(LlmError):
    """HTTP 429. ``retry_after`` is seconds if the server sent a usable Retry-After, else 0."""

    def __init__(self, retry_after: float = 0.0):
        super().__init__(f"rate limited (retry_after={retry_after})")
        self.retry_after = retry_after


class LlmBadResponse(LlmError):
    """A non-2xx status other than 429, or a transport-level failure."""


@dataclass(frozen=True)
class PromptBundle:
    name: str
    version: str
    hash: str   # first 12 hex chars of sha256(raw file) -- edits change it
    body: str   # the prompt text with the version header removed

    @classmethod
    def load(cls, name: str, *, prompts_dir: Path | None = None) -> "PromptBundle":
        raw = (prompts_dir or PROMPTS_DIR).joinpath(f"{name}.md").read_text(encoding="utf-8")
        m = _VERSION_RE.search(raw)
        if m is None:
            raise ValueError(f"prompt {name!r} is missing a 'version:' header line")
        body = raw[m.end():].lstrip("\n")
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
        return cls(name=name, version=m.group(1), hash=digest, body=body)

    def render(self, **values: object) -> str:
        def repl(mo: re.Match[str]) -> str:
            key = mo.group(1)
            if key not in values:
                raise KeyError(f"prompt {self.name!r}: no value supplied for {{{{{key}}}}}")
            return str(values[key])

        return _VAR_RE.sub(repl, self.body)


def extract_json(text: str) -> dict:
    """Return the first balanced JSON object in ``text``. Raises ValueError if there is none."""
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z0-9]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s).strip()
    start = s.find("{")
    if start == -1:
        raise ValueError("no JSON object found in response")
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(s)):
        c = s[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return json.loads(s[start:i + 1])
    raise ValueError("no balanced JSON object found in response")


def wrap_as_data(tag: str, content: str, *, marker: str | None = None) -> str:
    """Enclose untrusted ``content`` in a delimiter the content cannot forge.

    Interpolating a candidate answer straight between ``<tag>``/``</tag>`` is unsafe: if the
    answer itself contains the literal ``</tag>``, the region ends early and whatever follows is
    read as instructions -- the exact prompt-injection the data framing exists to stop. We put a
    random per-call marker on the delimiter, so an attacker cannot close the region (they cannot
    guess the marker). The content is never modified, so verbatim quoting stays exact for the
    evaluation verifier downstream.
    """
    m = marker or secrets.token_hex(6)
    return f"<{tag} {m}>\n{content}\n</{tag} {m}>"


async def post_json(
    client: httpx.AsyncClient,
    url: str,
    *,
    headers: dict[str, str],
    body: dict,
    timeout_s: float,
) -> dict:
    """POST ``body`` as JSON and return the parsed response, mapping failures to LlmError."""
    try:
        resp = await client.post(url, headers=headers, json=body, timeout=timeout_s)
    except httpx.TimeoutException as e:
        raise LlmTimeout(str(e)) from e
    except httpx.HTTPError as e:
        raise LlmBadResponse(str(e)) from e
    if resp.status_code == 429:
        raise LlmRateLimited(_retry_after(resp.headers.get("retry-after")))
    if resp.status_code >= 400:
        raise LlmBadResponse(f"HTTP {resp.status_code}")
    return resp.json()


def _retry_after(value: str | None) -> float:
    try:
        return max(0.0, float(value)) if value else 0.0
    except ValueError:
        return 0.0
