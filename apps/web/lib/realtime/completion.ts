/** After the interview: a lock that stops the candidate starting another one, and the feedback call. Pure (storage and
 *  fetch are injected) so it is unit-tested; the page only wires it up.
 *
 *  LIMIT, said plainly: this lock lives in the browser's localStorage, so clearing site data or using another browser or
 *  a private window gets around it. The real guarantee is a single-use invitation checked by the server (BUILD_PLAN S7).
 *  Until then the dev gateway also refuses a new ticket for a session that already completed. */
export interface KV { getItem(k: string): string | null; setItem(k: string, v: string): void }

const DONE_KEY = "interview.completed";
const FEEDBACK_KEY = "interview.feedback_sent";
export const MAX_COMMENT = 2000;

function safeGet(kv: KV, k: string): string | null { try { return kv.getItem(k); } catch { return null; } }
function safeSet(kv: KV, k: string, v: string): void { try { kv.setItem(k, v); } catch { /* storage blocked: the lock cannot persist */ } }

export function markCompleted(kv: KV, sessionId: string): void { safeSet(kv, DONE_KEY, sessionId || "unknown"); }
/** The id of the completed session, or null when no interview has been completed in this browser. */
export function completedSession(kv: KV): string | null { return safeGet(kv, DONE_KEY); }

export function markFeedbackSent(kv: KV, sessionId: string): void { safeSet(kv, FEEDBACK_KEY, sessionId); }
export function feedbackSent(kv: KV, sessionId: string): boolean { return safeGet(kv, FEEDBACK_KEY) === sessionId; }

export type FeedbackResult = "sent" | "duplicate" | "rejected" | "failed";

export interface FeedbackTarget { url: string; headers: Record<string, string> }

/** `target` overrides where the feedback goes (the product page posts to /api/sessions/{id}/feedback with the resume token);
 *  without it the S4 dev endpoint is used. */
export async function sendFeedback(
  f: typeof fetch, api: string, p: { sessionId: string; rating: number; comment: string }, target?: FeedbackTarget,
): Promise<FeedbackResult> {
  if (!Number.isInteger(p.rating) || p.rating < 1 || p.rating > 5 || p.comment.length > MAX_COMMENT) return "rejected";
  try {
    const r = await f(target?.url ?? `${api}/dev/feedback`, {
      method: "POST", headers: { "Content-Type": "application/json", ...(target?.headers ?? {}) },
      body: JSON.stringify({ session_id: p.sessionId, rating: p.rating, comment: p.comment }),
    });
    if (r.ok) return "sent";
    if (r.status === 409) return "duplicate";
    return r.status >= 400 && r.status < 500 ? "rejected" : "failed";
  } catch { return "failed"; }
}

/** On a normal close (the interview finished) the client must let the queued agent audio play out before it releases
 *  the AudioContext, or the closing sentence is cut off. `waitedMs` bounds the wait. */
export const CLOSE_DRAIN_MAX_MS = 8000;
export function closingAudioDone(audioStillQueued: boolean, waitedMs: number): boolean {
  return !audioStillQueued || waitedMs >= CLOSE_DRAIN_MAX_MS;
}
