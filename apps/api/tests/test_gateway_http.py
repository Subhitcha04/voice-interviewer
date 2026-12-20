"""S3: the real FastAPI/Starlette websocket route through TestClient (handshake, auth and close codes as a
browser sees them). Scenario logic lives in test_gateway.py; this file proves the wiring."""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.gateway.protocol import CLOSE_AUTH, CLOSE_MALFORMED
from app.gateway.ws import router
from tests.gateway_fakes import SID, make_deps, token


def _app(configured: bool = True) -> tuple[FastAPI, object]:
    app = FastAPI()
    app.include_router(router)
    deps = make_deps(scripts=[[]])
    if configured:
        app.state.gateway = deps
    return app, deps


def test_handshake_ready_and_binary_agent_audio():
    app, deps = _app()
    with TestClient(app) as c, c.websocket_connect(f"/ws/sessions/{SID}?ticket={token()}") as ws:
        ws.send_json({"type": "hello", "resume_after_seq": 0, "sample_rate": 16000})
        ready = ws.receive_json()
        assert ready["type"] == "ready" and ready["lease_epoch"] == 1
        got_audio = got_event = False
        for _ in range(40):
            m = ws.receive()
            if m.get("bytes"):
                got_audio = True
            elif m.get("text") and '"SESSION_STARTED"' in m["text"]:
                got_event = True
            if got_audio and got_event:
                break
        assert got_audio and got_event
        ws.send_bytes(b"\x01\x00" * 160)       # valid PCM16 up: accepted, connection stays open
        ws.send_json({"type": "heartbeat", "client_ts": 1.0, "last_seq": 0})
        for _ in range(40):
            m = ws.receive()
            if m.get("text") and "heartbeat_ack" in m["text"]:
                break
        else:
            pytest.fail("no heartbeat_ack")


@pytest.mark.parametrize("query", ["", "?ticket=garbage"])
def test_missing_or_bad_ticket_is_4002(query):
    app, _ = _app()
    with TestClient(app) as c, c.websocket_connect(f"/ws/sessions/{SID}{query}") as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == CLOSE_AUTH


def test_binary_before_hello_is_4400():
    app, _ = _app()
    with TestClient(app) as c, c.websocket_connect(f"/ws/sessions/{SID}?ticket={token()}") as ws:
        ws.send_bytes(b"\x00\x00")
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == CLOSE_MALFORMED


def test_unconfigured_gateway_is_4503():
    app, _ = _app(configured=False)
    with TestClient(app) as c, c.websocket_connect(f"/ws/sessions/{SID}?ticket={token()}") as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_text()
        assert e.value.code == 4503
