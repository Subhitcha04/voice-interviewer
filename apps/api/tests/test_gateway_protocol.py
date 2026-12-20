"""S3 gateway: wire protocol, session token and Outbox unit tests (no sockets).

Safety-critical tests name the mutation they were hand-checked against in their docstring.
"""
from __future__ import annotations

import pytest

from app.gateway.outbox import Outbox
from app.gateway.protocol import (
    MAX_AUDIO_BYTES,
    ProtocolError,
    TokenError,
    check_audio_frame,
    mint_token,
    parse_client_message,
    verify_token,
)

SECRET = b"s" * 32
SID = "11111111-1111-1111-1111-111111111111"


# ------------------------------------------------------------------ token
def test_token_round_trip():
    t = mint_token(SECRET, SID, ttl_s=30, now=1000.0)
    assert verify_token(SECRET, t, SID, now=1010.0) is None


def test_token_expires():
    """Mutation-checked: change `now >= exp` to `now > exp + 1e9` in verify_token -> this fails."""
    t = mint_token(SECRET, SID, ttl_s=30, now=1000.0)
    with pytest.raises(TokenError, match="expired"):
        verify_token(SECRET, t, SID, now=1030.0)


def test_token_bound_to_session():
    """Mutation-checked: drop the `sid != session_id` comparison -> a token for session A opens B."""
    t = mint_token(SECRET, SID, ttl_s=30, now=1000.0)
    with pytest.raises(TokenError, match="session"):
        verify_token(SECRET, t, "22222222-2222-2222-2222-222222222222", now=1001.0)


def test_token_tampered_or_wrong_secret_rejected():
    """Mutation-checked: skip the compare_digest check -> a flipped signature or payload is accepted."""
    t = mint_token(SECRET, SID, ttl_s=30, now=1000.0)
    head, body, sig = t.split(".")
    forged_body = body[:-2] + ("AA" if not body.endswith("AA") else "BB")
    for bad in (f"{head}.{forged_body}.{sig}", f"{head}.{body}.{sig[:-2]}AA", "garbage", "", "a.b", "v1.x.y"):
        with pytest.raises(TokenError):
            verify_token(SECRET, bad, SID, now=1001.0)
    with pytest.raises(TokenError):
        verify_token(b"o" * 32, t, SID, now=1001.0)


def test_weak_secret_refused():
    with pytest.raises(ValueError):
        mint_token(b"short", SID, ttl_s=30)
    with pytest.raises(TokenError):
        verify_token(b"", "v1.a.b", SID)


# ------------------------------------------------------------------ client messages
def test_parse_hello_and_heartbeat():
    m = parse_client_message('{"type":"hello","resume_after_seq":7,"sample_rate":16000}')
    assert m.type == "hello" and m.resume_after_seq == 7
    h = parse_client_message('{"type":"heartbeat","client_ts":12.5,"last_seq":3}')
    assert h.type == "heartbeat" and h.last_seq == 3
    b = parse_client_message('{"type":"barge_in","played_ms":1200}')
    assert b.type == "barge_in" and b.played_ms == 1200


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[]",
        "null",
        '{"type":"nope"}',
        '{"type":"hello"}',                                          # missing resume_after_seq
        '{"type":"hello","resume_after_seq":-1,"sample_rate":16000}',
        '{"type":"hello","resume_after_seq":"x","sample_rate":16000}',
        '{"type":"hello","resume_after_seq":0,"sample_rate":8000}',  # only 16 kHz exists
        '{"type":"barge_in","played_ms":-5}',
        '{"type":"barge_in"}',
        '{"type":"heartbeat","client_ts":1,"last_seq":0,"extra":1}',  # extra keys forbidden
        "x" * 70_000,
    ],
)
def test_malformed_text_rejected(raw):
    with pytest.raises(ProtocolError):
        parse_client_message(raw)


def test_deeply_nested_json_and_nan_are_protocol_errors_not_crashes():
    """Mutation-checked: catch only ValueError in parse_client_message -> RecursionError escapes."""
    with pytest.raises(ProtocolError):
        parse_client_message("[" * 60_000)
    with pytest.raises(ProtocolError):
        parse_client_message('{"type":"heartbeat","client_ts":NaN,"last_seq":0}')
    with pytest.raises(ProtocolError):
        parse_client_message('{"type":"heartbeat","client_ts":Infinity,"last_seq":0}')


def test_audio_frame_validation():
    check_audio_frame(b"\x00\x01" * 512)
    for bad in (b"", b"\x00", b"\x00" * 3, b"\x00" * (MAX_AUDIO_BYTES + 2)):
        with pytest.raises(ProtocolError):
            check_audio_frame(bad)


# ------------------------------------------------------------------ outbox
def test_outbox_fifo_and_types():
    o = Outbox(max_bytes=1000, max_items=100, max_captions=3)
    o.put_control({"type": "a"})
    o.put_audio(b"\x00\x00")
    o.put_control({"type": "b"})
    assert [(i.kind, i.data) for i in (o.pop_nowait(), o.pop_nowait(), o.pop_nowait())] == [
        ("control", {"type": "a"}), ("audio", b"\x00\x00"), ("control", {"type": "b"})]
    assert o.pop_nowait() is None


def test_outbox_drops_oldest_caption_only():
    """Mutation-checked: let the eviction pick any oldest item (not just captions) -> an event or
    audio chunk is dropped and the assertions on the surviving control/audio items fail."""
    o = Outbox(max_bytes=10_000, max_items=100, max_captions=2)
    o.put_control({"type": "event", "seq": 1})
    o.put_audio(b"\x01\x01")
    for i in range(5):
        o.put_caption({"type": "caption", "n": i})
    items = []
    while (it := o.pop_nowait()) is not None:
        items.append(it)
    captions = [i.data["n"] for i in items if i.kind == "caption"]
    assert captions == [3, 4]                                  # newest 2 survive
    assert any(i.kind == "control" for i in items) and any(i.kind == "audio" for i in items)
    assert not o.overflowed


def test_outbox_overflow_on_audio_sets_flag_instead_of_dropping():
    o = Outbox(max_bytes=10, max_items=100, max_captions=2)
    o.put_audio(b"\x00" * 8)
    assert not o.overflowed
    o.put_audio(b"\x00" * 8)
    assert o.overflowed
    o2 = Outbox(max_bytes=10_000, max_items=3, max_captions=2)
    for i in range(4):
        o2.put_control({"type": "event", "seq": i})
    assert o2.overflowed


def test_outbox_flush_audio_drops_only_audio():
    o = Outbox(max_bytes=1000, max_items=100, max_captions=2)
    o.put_audio(b"\x00\x00")
    o.put_control({"type": "event"})
    o.put_audio(b"\x00\x00")
    o.flush_audio()
    kinds = []
    while (it := o.pop_nowait()) is not None:
        kinds.append(it.kind)
    assert kinds == ["control"]
