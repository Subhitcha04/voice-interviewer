/** What the candidate's browser remembers about THIS interview link, so a refresh, a closed tab or a crashed browser resumes the
 *  same interview instead of starting a new one. Pure (storage injected). The resume token is a bearer secret for one session
 *  only; the server, not this lock, is what enforces one attempt per candidate. */
import type { KV } from "../realtime/completion";

export interface Stored { sessionId: string; resumeToken: string; done?: boolean; feedbackSent?: boolean }
const key = (linkToken: string) => `vi.candidate.${linkToken.slice(0, 64)}`;

export function loadStored(kv: KV, linkToken: string): Stored | null {
  try {
    const raw = kv.getItem(key(linkToken));
    if (!raw) return null;
    const v = JSON.parse(raw) as Partial<Stored>;
    return typeof v.sessionId === "string" && typeof v.resumeToken === "string" ? { sessionId: v.sessionId, resumeToken: v.resumeToken, done: !!v.done, feedbackSent: !!v.feedbackSent } : null;
  } catch { return null; }
}
export function saveStored(kv: KV, linkToken: string, s: Stored): void {
  try { kv.setItem(key(linkToken), JSON.stringify(s)); } catch { /* storage blocked: resume then relies on the same tab staying open */ }
}
export function patchStored(kv: KV, linkToken: string, patch: Partial<Stored>): void {
  const cur = loadStored(kv, linkToken);
  if (cur) saveStored(kv, linkToken, { ...cur, ...patch });
}
