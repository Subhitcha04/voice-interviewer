import { describe, expect, it } from "vitest";
import { ApiError, candidateApi, recruiterApi } from "../lib/product/api";
import { loadStored, patchStored, saveStored, type Stored } from "../lib/product/candidate-session";
import { ago, lines, mmss, remainingMs } from "../lib/product/format";
import { sendFeedback, type KV } from "../lib/realtime/completion";
import { initialState, reduce } from "../lib/realtime/reducer";

const mem = (): KV & { m: Map<string, string> } => { const m = new Map<string, string>(); return { m, getItem: (k) => m.get(k) ?? null, setItem: (k, v) => void m.set(k, v) }; };
const reply = (status: number, body: unknown = {}) => (async () => new Response(JSON.stringify(body), { status })) as unknown as typeof fetch;

describe("candidate session storage", () => {
  it("round-trips per link and keeps links apart", () => {
    const kv = mem(); const a: Stored = { sessionId: "s1", resumeToken: "r1" };
    saveStored(kv, "tokA", a); saveStored(kv, "tokB", { sessionId: "s2", resumeToken: "r2" });
    expect(loadStored(kv, "tokA")).toEqual({ sessionId: "s1", resumeToken: "r1", done: false, feedbackSent: false });
    expect(loadStored(kv, "tokB")?.sessionId).toBe("s2");
    expect(loadStored(kv, "other")).toBeNull();
  });
  it("patch marks done without losing the resume token", () => {
    const kv = mem(); saveStored(kv, "t", { sessionId: "s", resumeToken: "r" }); patchStored(kv, "t", { done: true });
    expect(loadStored(kv, "t")).toMatchObject({ sessionId: "s", resumeToken: "r", done: true });
  });
  it("ignores corrupt or hostile storage and never throws on blocked storage", () => {
    const kv = mem(); kv.setItem("vi.candidate.t", "{not json"); expect(loadStored(kv, "t")).toBeNull();
    kv.setItem("vi.candidate.t", JSON.stringify({ sessionId: 5 })); expect(loadStored(kv, "t")).toBeNull();
    const blocked: KV = { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); } };
    expect(loadStored(blocked, "t")).toBeNull(); expect(() => saveStored(blocked, "t", { sessionId: "s", resumeToken: "r" })).not.toThrow();
  });
});

describe("format", () => {
  it("formats time", () => { expect(mmss(0)).toBe("0:00"); expect(mmss(65_400)).toBe("1:05"); expect(mmss(-5)).toBe("0:00"); });
  it("remaining time starts from the server's figure and never goes negative", () => {
    expect(remainingMs(1500, 0, 0)).toBe(1_500_000);
    expect(remainingMs(1500, 600_000, 30_000)).toBe(870_000);
    expect(remainingMs(1500, 1_499_000, 60_000)).toBe(0);
  });
  it("parses one-per-line input", () => { expect(lines(" a \n\n b\n  ")).toEqual(["a", "b"]); });
  it("ago", () => { const now = Date.parse("2026-12-20T12:00:00Z"); expect(ago("2026-12-20T11:59:40Z", now)).toBe("just now"); expect(ago("2026-12-20T10:00:00Z", now)).toBe("2 h ago"); expect(ago("nonsense", now)).toBe(""); });
});

describe("product API client", () => {
  it("sends the bearer token and surfaces the server's message", async () => {
    let seen: { url: string; init: RequestInit } | null = null;
    const f = (async (url: string, init: RequestInit) => { seen = { url, init }; return new Response(JSON.stringify({ error: "unauthorized", message: "Nope." }), { status: 401 }); }) as unknown as typeof fetch;
    await expect(recruiterApi("tok", f, "http://api").me()).rejects.toMatchObject({ status: 401, code: "unauthorized", message: "Nope." });
    expect(seen!.url).toBe("http://api/api/me");
    expect((seen!.init.headers as Record<string, string>).Authorization).toBe("Bearer tok");
  });
  it("turns a network failure into a plain message, and 429 / 5xx into friendly ones", async () => {
    const down = (async () => { throw new TypeError("fetch failed"); }) as unknown as typeof fetch;
    await expect(candidateApi(down, "http://api").join("t")).rejects.toMatchObject({ status: 0, code: "network" });
    await expect(candidateApi(reply(429), "http://api").join("t")).rejects.toThrow(/Too many/);
    await expect(candidateApi(reply(503), "http://api").join("t")).rejects.toBeInstanceOf(ApiError);
  });
  it("candidate ticket carries the resume token header, not the recruiter token", async () => {
    let init: RequestInit | undefined;
    const f = (async (_u: string, i: RequestInit) => { init = i; return new Response(JSON.stringify({ session_id: "s", ticket: "t" })); }) as unknown as typeof fetch;
    await candidateApi(f, "http://api").ticket("s", "rt");
    expect((init!.headers as Record<string, string>)["X-Resume-Token"]).toBe("rt");
    expect((init!.headers as Record<string, string>).Authorization).toBeUndefined();
  });
  it("start posts consent exactly as given (a decline is explicit)", async () => {
    let body = "";
    const f = (async (_u: string, i: RequestInit) => { body = String(i.body); return new Response(JSON.stringify({ declined: true })); }) as unknown as typeof fetch;
    const r = await candidateApi(f, "http://api").start("t", { name: "A", email: "a@b.co", consent: false, disclosure_version: "v" });
    expect(JSON.parse(body).consent).toBe(false); expect(r).toEqual({ declined: true });
  });
});

describe("feedback target", () => {
  it("goes to the product endpoint with the resume token when a target is given", async () => {
    let seen: { url: string; init: RequestInit } | null = null;
    const f = (async (url: string, init: RequestInit) => { seen = { url, init }; return new Response("{}"); }) as unknown as typeof fetch;
    await sendFeedback(f, "http://api", { sessionId: "s", rating: 5, comment: "" }, { url: "http://api/api/sessions/s/feedback", headers: { "X-Resume-Token": "rt" } });
    expect(seen!.url).toBe("http://api/api/sessions/s/feedback");
    expect((seen!.init.headers as Record<string, string>)["X-Resume-Token"]).toBe("rt");
  });
  it("still rejects a bad rating before any request", async () => { expect(await sendFeedback(reply(200), "http://api", { sessionId: "s", rating: 9, comment: "" })).toBe("rejected"); });
});

describe("reducer: budget from ready", () => {
  it("keeps the interview length and time already used (a resume starts part-way)", () => {
    const s = reduce(initialState(), { type: "ready", session_id: "s", lease_epoch: 1, resumed: true, sample_rate: 16000, duration_s: 1500, time_used_ms: 420000 });
    expect(s).toMatchObject({ ready: true, resumed: true, durationS: 1500, timeUsedMs: 420000 });
  });
  it("is fine with an older server that sends neither", () => {
    const s = reduce(initialState(), { type: "ready", session_id: "s", lease_epoch: 1, resumed: false, sample_rate: 16000 });
    expect(s.durationS).toBe(0);
  });
});
