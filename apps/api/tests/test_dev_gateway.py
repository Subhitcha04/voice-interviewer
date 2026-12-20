"""S4: the dev server hands the browser a ticket that the real gateway route accepts, and refuses a foreign one."""
from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.gateway.protocol import CLOSE_AUTH, mint_token
from scripts.dev_gateway import DEV_SECRET, build_app


def _client() -> TestClient:
    return TestClient(build_app("ws://127.0.0.1:1/stt", "ws://127.0.0.1:1/tts", "k"))


def test_ticket_is_accepted_by_the_gateway():
    with _client() as c:
        r = c.get("/dev/ticket").json()
        with c.websocket_connect(f"/ws/sessions/{r['session_id']}?ticket={r['ticket']}") as ws:
            ws.send_json({"type": "hello", "resume_after_seq": 0, "sample_rate": 16000})
            assert ws.receive_json()["type"] == "ready"


def test_ticket_is_bound_to_its_session():
    with _client() as c:
        r = c.get("/dev/ticket").json()
        other = str(uuid.uuid4())
        with pytest.raises(WebSocketDisconnect) as e:
            with c.websocket_connect(f"/ws/sessions/{other}?ticket={r['ticket']}") as ws:
                ws.receive_json()
        assert e.value.code == CLOSE_AUTH


def test_ticket_reuses_a_valid_session_id_and_replaces_garbage():
    with _client() as c:
        sid = str(uuid.uuid4())
        assert c.get("/dev/ticket", params={"session_id": sid}).json()["session_id"] == sid
        assert c.get("/dev/ticket", params={"session_id": "x"}).json()["session_id"] != "x"


def test_cors_allows_only_the_web_origin():
    with _client() as c:
        ok = c.get("/dev/ticket", headers={"Origin": "http://localhost:3000"})
        bad = c.get("/dev/ticket", headers={"Origin": "http://evil.example"})
        assert ok.headers.get("access-control-allow-origin") == "http://localhost:3000"
        assert "access-control-allow-origin" not in bad.headers


def test_extra_web_origin_can_be_allowed():
    c = TestClient(build_app("ws://x/s", "ws://x/t", "k", extra_origins=("http://localhost:3100",)))
    with c:
        r = c.get("/dev/ticket", headers={"Origin": "http://localhost:3100"})
        assert r.headers.get("access-control-allow-origin") == "http://localhost:3100"


# ---- end-of-interview screen: feedback + no second attempt --------------------------------------------------


def _done_session(c: TestClient) -> str:
    """Put a COMPLETED session in the in-memory backend (what a finished interview leaves behind)."""
    sid = str(uuid.uuid4())
    c.app.state.gateway.backend.events[sid] = [{"seq": 1, "type": "SESSION_STARTED"}, {"seq": 2, "type": "SESSION_COMPLETED"}]
    return sid


def test_feedback_is_stored_for_a_completed_session_and_exportable():
    with _client() as c:
        sid = _done_session(c)
        r = c.post("/dev/feedback", json={"session_id": sid, "rating": 4, "comment": "Clear questions."})
        assert r.status_code == 200
        assert c.get("/dev/feedback").json()["feedback"] == [{"session_id": sid, "rating": 4, "comment": "Clear questions."}]


def test_feedback_cannot_be_submitted_twice():
    with _client() as c:
        sid = _done_session(c)
        assert c.post("/dev/feedback", json={"session_id": sid, "rating": 5}).status_code == 200
        assert c.post("/dev/feedback", json={"session_id": sid, "rating": 1}).status_code == 409
        assert [f["rating"] for f in c.get("/dev/feedback").json()["feedback"]] == [5]      # the first one stands


def test_feedback_is_refused_for_an_interview_that_did_not_finish():
    with _client() as c:
        unknown = c.post("/dev/feedback", json={"session_id": str(uuid.uuid4()), "rating": 3})
        assert unknown.status_code == 409
        sid = str(uuid.uuid4())
        c.app.state.gateway.backend.events[sid] = [{"seq": 1, "type": "SESSION_STARTED"}]    # still running
        assert c.post("/dev/feedback", json={"session_id": sid, "rating": 3}).status_code == 409


@pytest.mark.parametrize("bad", [{"rating": 0}, {"rating": 6}, {"rating": "x"}, {"rating": 3, "comment": "a" * 2001}, {}])
def test_feedback_validates_its_input(bad):
    with _client() as c:
        sid = _done_session(c)
        assert c.post("/dev/feedback", json={"session_id": sid, **bad}).status_code == 422
        assert c.get("/dev/feedback").json()["feedback"] == []


def test_no_new_ticket_for_a_finished_interview():
    """The candidate must not get back in once the interview is complete. Mutation-checked: drop the completed
    check in /dev/ticket -> a ticket is minted and this fails."""
    with _client() as c:
        sid = _done_session(c)
        assert c.get("/dev/ticket", params={"session_id": sid}).status_code == 403
        assert c.get("/dev/ticket").status_code == 200                                      # a brand-new session is still fine


def test_cors_allows_posting_feedback_from_the_web_origin():
    with _client() as c:
        r = c.options("/dev/feedback", headers={"Origin": "http://localhost:3000",
                                                "Access-Control-Request-Method": "POST",
                                                "Access-Control-Request-Headers": "content-type"})
        assert r.status_code == 200 and "POST" in r.headers.get("access-control-allow-methods", "")
