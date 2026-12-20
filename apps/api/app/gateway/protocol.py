"""Wire protocol of the voice gateway (docs/PROTOCOL.md is the human-readable contract for S4).

Everything a client can send is validated here with pydantic; anything that does not parse is a
ProtocolError and the gateway closes the socket with CLOSE_MALFORMED (a client sending bad frames is
broken, not slow). Also: the short-lived HMAC session token (not the provider API key).
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

# ---- close codes (4000-4999 are application-defined) -------------------------------------
CLOSE_NORMAL = 1000
CLOSE_LEASE_LOST = 4001      # fenced out / taken over / lease unavailable: do NOT auto-retry on a takeover
CLOSE_AUTH = 4002            # missing, expired, tampered or wrong-session token
CLOSE_MALFORMED = 4400       # bad binary or JSON frame
CLOSE_HANDSHAKE = 4408       # no `hello` in time
CLOSE_SLOW = 4429            # client cannot keep up with the outbound queue; reconnect and resume
CLOSE_IDLE = 4409            # no frame of any kind within the idle window (Scenario D)
CLOSE_UNAVAILABLE = 4503     # gateway not configured on this instance

SAMPLE_RATE = 16_000
MAX_AUDIO_BYTES = 32_768     # 1 s of PCM16/16k; browsers send ~20-100 ms chunks
MAX_TEXT_BYTES = 65_536


class ProtocolError(Exception):
    pass


class TokenError(Exception):
    pass


# ---- client -> server --------------------------------------------------------------------
class _Msg(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Hello(_Msg):
    type: Literal["hello"]
    resume_after_seq: int = Field(ge=0)
    sample_rate: Literal[16000]


class Heartbeat(_Msg):
    type: Literal["heartbeat"]
    client_ts: float
    last_seq: int = Field(ge=0)


class BargeIn(_Msg):
    """Advisory telemetry only: CODE (the runner) decides barge-in from STT, never the client."""

    type: Literal["barge_in"]
    played_ms: int = Field(ge=0, le=3_600_000)


class PlaybackPosition(_Msg):
    type: Literal["playback_position"]
    played_ms: int = Field(ge=0, le=3_600_000)


ClientMessage = Annotated[Hello | Heartbeat | BargeIn | PlaybackPosition, Field(discriminator="type")]
_ADAPTER: TypeAdapter[ClientMessage] = TypeAdapter(ClientMessage)


def parse_client_message(raw: str) -> Hello | Heartbeat | BargeIn | PlaybackPosition:
    if len(raw.encode("utf-8", "ignore")) > MAX_TEXT_BYTES:
        raise ProtocolError("text frame too large")
    def _no_const(name: str):                       # NaN / Infinity are not JSON; JSON.parse would choke on our echo
        raise ValueError(name)

    try:
        obj = json.loads(raw, parse_constant=_no_const)
    except (ValueError, RecursionError) as e:
        raise ProtocolError("invalid JSON") from e
    if not isinstance(obj, dict):
        raise ProtocolError("control message must be a JSON object")
    try:
        return _ADAPTER.validate_python(obj)
    except ValidationError as e:
        # Never echo field values: they may be transcript text. Names of failing fields only.
        bad = ",".join(str(err["loc"][-1]) if err["loc"] else "?" for err in e.errors())
        raise ProtocolError(f"invalid control message ({bad})") from None


def check_audio_frame(data: bytes) -> None:
    n = len(data)
    if n == 0 or n % 2 != 0:
        raise ProtocolError("audio must be non-empty PCM16 (even byte count)")
    if n > MAX_AUDIO_BYTES:
        raise ProtocolError("audio frame too large")


# ---- session token: v1.<b64url(json)>.<b64url(hmac-sha256)> ------------------------------
def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _sign(secret: bytes, signing_input: str) -> bytes:
    return hmac.new(secret, signing_input.encode(), hashlib.sha256).digest()


def mint_token(secret: bytes, session_id: str, *, ttl_s: float, now: float | None = None) -> str:
    if len(secret) < 16:
        raise ValueError("session token secret must be at least 16 bytes")
    exp = (time.time() if now is None else now) + ttl_s
    body = _b64(json.dumps({"sid": session_id, "exp": exp}, separators=(",", ":")).encode())
    head = f"v1.{body}"
    return f"{head}.{_b64(_sign(secret, head))}"


def verify_token(secret: bytes, token: str, session_id: str, *, now: float | None = None) -> None:
    """Raise TokenError unless `token` is a fresh, untampered token for exactly this session."""
    if len(secret) < 16:
        raise TokenError("gateway has no usable secret")
    parts = token.split(".") if isinstance(token, str) else []
    if len(parts) != 3 or parts[0] != "v1":
        raise TokenError("malformed token")
    head = f"{parts[0]}.{parts[1]}"
    try:
        sig = _unb64(parts[2])
    except (binascii.Error, ValueError) as e:
        raise TokenError("malformed token") from e
    if not hmac.compare_digest(sig, _sign(secret, head)):
        raise TokenError("bad signature")
    try:
        claims = json.loads(_unb64(parts[1]))
        sid, exp = claims["sid"], float(claims["exp"])
    except (ValueError, KeyError, TypeError, binascii.Error) as e:
        raise TokenError("malformed token") from e
    if sid != session_id:
        raise TokenError("token is for another session")
    if (time.time() if now is None else now) >= exp:
        raise TokenError("token expired")
