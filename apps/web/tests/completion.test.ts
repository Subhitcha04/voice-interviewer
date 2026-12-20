import { describe, expect, it } from "vitest";
import { completedSession, feedbackSent, markCompleted, markFeedbackSent, sendFeedback, type KV } from "../lib/realtime/completion";

const memory = (): KV & { data: Map<string, string> } => {
  const data = new Map<string, string>();
  return { data, getItem: (k) => data.get(k) ?? null, setItem: (k, v) => void data.set(k, v) };
};
const reply = (status: number) => (async () => new Response("{}", { status })) as unknown as typeof fetch;

describe("completion lock (the candidate must not start a second interview)", () => {
  it("is not locked before the interview is completed", () => {
    expect(completedSession(memory())).toBeNull();
  });

  it("is locked, remembering which session, once completed - and stays locked on a reload", () => {
    const kv = memory();
    markCompleted(kv, "sess-1");
    expect(completedSession(kv)).toBe("sess-1");
    expect(completedSession(kv)).toBe("sess-1");                 // a second read (a page reload) still locked
  });

  it("remembers that feedback was sent, per session", () => {
    const kv = memory();
    expect(feedbackSent(kv, "sess-1")).toBe(false);
    markFeedbackSent(kv, "sess-1");
    expect(feedbackSent(kv, "sess-1")).toBe(true);
    expect(feedbackSent(kv, "sess-2")).toBe(false);
  });

  it("does not throw if storage is unavailable (private mode): the lock just cannot persist", () => {
    const broken: KV = { getItem: () => { throw new Error("denied"); }, setItem: () => { throw new Error("denied"); } };
    expect(() => markCompleted(broken, "s")).not.toThrow();
    expect(completedSession(broken)).toBeNull();
    expect(feedbackSent(broken, "s")).toBe(false);
  });
});

describe("sendFeedback", () => {
  const p = { sessionId: "s", rating: 4, comment: "Good." };

  it("posts the rating and comment as JSON to /dev/feedback", async () => {
    let seen: { url: string; init: RequestInit } | null = null;
    const f = (async (url: string, init: RequestInit) => { seen = { url, init }; return new Response("{}", { status: 200 }); }) as unknown as typeof fetch;
    expect(await sendFeedback(f, "http://api", p)).toBe("sent");
    expect(seen!.url).toBe("http://api/dev/feedback");
    expect(seen!.init.method).toBe("POST");
    expect(JSON.parse(String(seen!.init.body))).toEqual({ session_id: "s", rating: 4, comment: "Good." });
  });

  it("maps the server's answers", async () => {
    expect(await sendFeedback(reply(409), "http://api", p)).toBe("duplicate");
    expect(await sendFeedback(reply(422), "http://api", p)).toBe("rejected");
    expect(await sendFeedback(reply(500), "http://api", p)).toBe("failed");
  });

  it("reports a network failure instead of throwing", async () => {
    const down = (async () => { throw new TypeError("fetch failed"); }) as unknown as typeof fetch;
    expect(await sendFeedback(down, "http://api", p)).toBe("failed");
  });

  it("never calls the server for a rating outside 1-5 or an over-long comment", async () => {
    let calls = 0;
    const f = (async () => { calls++; return new Response("{}"); }) as unknown as typeof fetch;
    expect(await sendFeedback(f, "http://api", { ...p, rating: 0 })).toBe("rejected");
    expect(await sendFeedback(f, "http://api", { ...p, rating: 6 })).toBe("rejected");
    expect(await sendFeedback(f, "http://api", { ...p, rating: 2.5 })).toBe("rejected");
    expect(await sendFeedback(f, "http://api", { ...p, comment: "a".repeat(2001) })).toBe("rejected");
    expect(calls).toBe(0);
  });
});

import { CLOSE_DRAIN_MAX_MS, closingAudioDone } from "../lib/realtime/completion";

describe("closingAudioDone (S5 GATE: the closing sentence was cut off because the client tore down audio the moment the socket closed)", () => {
  it("waits while agent audio is still queued", () => {
    expect(closingAudioDone(true, 0)).toBe(false);
    expect(closingAudioDone(true, 3000)).toBe(false);
  });
  it("is done as soon as the queue is empty", () => {
    expect(closingAudioDone(false, 0)).toBe(true);
    expect(closingAudioDone(false, 500)).toBe(true);
  });
  it("gives up after the limit so a stuck queue can never keep the page from finishing", () => {
    expect(closingAudioDone(true, CLOSE_DRAIN_MAX_MS - 1)).toBe(false);
    expect(closingAudioDone(true, CLOSE_DRAIN_MAX_MS)).toBe(true);
    expect(CLOSE_DRAIN_MAX_MS).toBeGreaterThanOrEqual(5000);     // long enough for the ~4 s closing line plus the 250 ms buffer
  });
});
