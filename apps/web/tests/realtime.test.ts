import { describe, expect, it } from "vitest";
import { SeqBuffer } from "../lib/realtime/seq-buffer";
import { backoffMs, closeAction, MAX_ATTEMPTS } from "../lib/realtime/backoff";
import { initialState, reduce, type ServerMsg } from "../lib/realtime/reducer";

describe("SeqBuffer", () => {
  it("applies strictly last+1, ignores duplicates and old events, flags a gap without advancing", () => {
    const s = new SeqBuffer(0);
    expect(s.offer(1)).toBe("apply");
    expect(s.offer(1)).toBe("ignore");
    expect(s.offer(2)).toBe("apply");
    expect(s.offer(4)).toBe("gap");
    expect(s.last).toBe(2);
    expect(s.offer(3)).toBe("apply");
    expect(s.offer(2)).toBe("ignore");
  });
  it("starts from the resume point", () => {
    const s = new SeqBuffer(7);
    expect(s.offer(7)).toBe("ignore");
    expect(s.offer(8)).toBe("apply");
  });
});

describe("backoff", () => {
  it("doubles from 0.5 s to a cap of 8 s with +-20% jitter", () => {
    const base = [500, 1000, 2000, 4000, 8000, 8000, 8000];
    base.forEach((b, i) => {
      expect(backoffMs(i, () => 0)).toBeCloseTo(b * 0.8, 5);
      expect(backoffMs(i, () => 1)).toBeCloseTo(b * 1.2, 5);
      expect(backoffMs(i, () => 0.5)).toBeCloseTo(b, 5);
    });
  });
  it("follows the protocol close-code table", () => {
    expect(closeAction(1000, false)).toBe("done");
    expect(closeAction(4001, true)).toBe("stop");        // taken over: never auto-reconnect
    expect(closeAction(4001, false)).toBe("retry");      // lease lost / held elsewhere
    for (const c of [4002, 4408, 4409, 4429, 1011, 1006, 1001]) expect(closeAction(c, false)).toBe("retry");
    expect(closeAction(4400, false)).toBe("stop");       // our own bug: retrying the same frame cannot help
    expect(closeAction(4503, false)).toBe("stop");
    expect(MAX_ATTEMPTS).toBeGreaterThan(5);
  });
});

const ev = (seq: number, type: string, payload: object = {}): ServerMsg =>
  ({ type: "event", event: { session_id: "s", seq, type, payload, generation_epoch: 0 } });

describe("reducer", () => {
  it("rebuilds the transcript from events, not captions", () => {
    let s = initialState();
    s = reduce(s, { type: "ready", session_id: "s", lease_epoch: 1, resumed: false, sample_rate: 16000 });
    s = reduce(s, { type: "replay", events: [
      { session_id: "s", seq: 1, type: "AI_RESPONSE_STARTED", payload: { utterance_id: "u1", text: "Hello there." }, generation_epoch: 0 },
      { session_id: "s", seq: 2, type: "TRANSCRIPT_FINAL", payload: { text: "hi" }, generation_epoch: 0 }] });
    s = reduce(s, { type: "caption", role: "agent", text: "ignored", seq: 9 });
    expect(s.transcript.map((l) => [l.role, l.text])).toEqual([["agent", "Hello there."], ["candidate", "hi"]]);
    expect(s.lastSeq).toBe(2);
  });

  it("applies an event once even if replay and live both deliver it", () => {
    let s = initialState();
    s = reduce(s, ev(1, "TRANSCRIPT_FINAL", { text: "a" }));
    s = reduce(s, ev(1, "TRANSCRIPT_FINAL", { text: "a" }));
    expect(s.transcript.length).toBe(1);
  });

  it("flags a gap and does not apply past it", () => {
    let s = initialState();
    s = reduce(s, ev(1, "TRANSCRIPT_FINAL", { text: "a" }));
    s = reduce(s, ev(3, "TRANSCRIPT_FINAL", { text: "c" }));
    expect(s.gap).toBe(true);
    expect(s.lastSeq).toBe(1);
    expect(s.transcript.length).toBe(1);
  });

  it("an interrupted agent line shows only what was heard", () => {
    let s = initialState();
    s = reduce(s, ev(1, "AI_RESPONSE_STARTED", { utterance_id: "u1", text: "A long question about caching." }));
    s = reduce(s, { type: "playback_started" });
    s = reduce(s, ev(2, "INTERRUPTED", { utterance_id: "u1", spoken_text: "A long question" }));
    expect(s.transcript[0]).toMatchObject({ text: "A long question", interrupted: true });
  });

  it("an agent line interrupted BEFORE any audio played appears once, showing only what was heard", () => {
    let s = initialState();
    s = reduce(s, ev(1, "AI_RESPONSE_STARTED", { utterance_id: "u1", text: "A long question about caching." }));
    s = reduce(s, ev(2, "INTERRUPTED", { utterance_id: "u1", spoken_text: "" }));
    expect(s.transcript.length).toBe(1);
    expect(s.transcript[0]).toMatchObject({ text: "", interrupted: true });
    expect(s.pending.length).toBe(0);
  });

  it("tracks agent state, completion and takeover", () => {
    let s = initialState();
    s = reduce(s, { type: "agent_state", state: "speaking" });
    expect(s.agentState).toBe("speaking");
    s = reduce(s, { type: "session_taken_over" });
    expect(s.takenOver).toBe(true);
    s = reduce(s, { type: "session_completed", reason: "done" });
    expect(s.completed).toBe(true);
  });

  it("shows a candidate caption at once", () => {
    let s = initialState();
    s = reduce(s, { type: "caption", role: "candidate", text: "Hi", seq: 1 });
    expect(s.liveCaption).toBe("Hi");
  });
});

describe("caption sync (S5 GATE: the agent's text appeared before its voice)", () => {
  const STARTED = (seq: number, id = "u1", text = "Tell me about caching.") => ev(seq, "AI_RESPONSE_STARTED", { utterance_id: id, text });

  it("holds the agent line and the live caption back until its audio actually starts playing", () => {
    let s = initialState();
    s = reduce(s, STARTED(1));
    s = reduce(s, { type: "caption", role: "agent", text: "Tell me about caching.", seq: 1 });
    expect(s.transcript.length).toBe(0);                          // not shown yet: no sound yet
    expect(s.liveCaption).toBe("");
    expect(s.pending.map((l) => l.text)).toEqual(["Tell me about caching."]);
    s = reduce(s, { type: "playback_started" });                  // the first audible sample
    expect(s.transcript.map((l) => [l.role, l.text])).toEqual([["agent", "Tell me about caching."]]);
    expect(s.liveCaption).toBe("Tell me about caching.");
    expect(s.pending.length).toBe(0);
  });

  it("each playback start reveals exactly one line, in order", () => {
    let s = initialState();
    s = reduce(s, STARTED(1, "u1", "First."));
    s = reduce(s, ev(2, "AI_RESPONSE_COMPLETED", { utterance_id: "u1", played_ms: 500, spoken_text: "First." }));
    s = reduce(s, STARTED(3, "u2", "Second."));
    s = reduce(s, { type: "playback_started" });
    expect(s.transcript.map((l) => l.text)).toEqual(["First.", "Second."]);
  });

  it("never loses a line: completion without a playback signal still reveals it", () => {
    let s = initialState();
    s = reduce(s, STARTED(1));
    s = reduce(s, ev(2, "AI_RESPONSE_COMPLETED", { utterance_id: "u1", played_ms: 1000, spoken_text: "Tell me about caching." }));
    expect(s.transcript.map((l) => l.text)).toEqual(["Tell me about caching."]);
    expect(s.pending.length).toBe(0);
  });

  it("a completed session reveals anything still waiting", () => {
    let s = initialState();
    s = reduce(s, STARTED(1));
    s = reduce(s, { type: "session_completed", reason: "done" });
    expect(s.transcript.length).toBe(1);
  });

  it("a replay (reconnect) shows history immediately: those lines were already heard", () => {
    let s = initialState();
    s = reduce(s, { type: "replay", events: [
      { session_id: "s", seq: 1, type: "AI_RESPONSE_STARTED", payload: { utterance_id: "u1", text: "Hello there." }, generation_epoch: 0 }] });
    expect(s.transcript.map((l) => l.text)).toEqual(["Hello there."]);
    expect(s.pending.length).toBe(0);
  });

  it("a playback start with nothing waiting is ignored (a resume after a hold)", () => {
    let s = initialState();
    const before = s;
    s = reduce(s, { type: "playback_started" });
    expect(s.transcript).toEqual(before.transcript);
    expect(s.liveCaption).toBe("");
  });
});

import { admit } from "../lib/realtime/seq-buffer";
describe("admit (review finding: never skip a gap)", () => {
  it("accepts in-order events, drops duplicates, and stops AT a gap without advancing past it", () => {
    const b = new SeqBuffer(2);
    const r = admit(b, [{ seq: 2 }, { seq: 3 }, { seq: 4 }, { seq: 6 }, { seq: 7 }]);
    expect(r.accepted.map((e) => e.seq)).toEqual([3, 4]);
    expect(r.gap).toBe(true);
    expect(b.last).toBe(4);                       // resume_after_seq stays 4: event 5 will be replayed
  });
  it("reports no gap for a clean batch", () => {
    expect(admit(new SeqBuffer(0), [{ seq: 1 }, { seq: 2 }])).toEqual({ accepted: [{ seq: 1 }, { seq: 2 }], gap: false });
  });
});
