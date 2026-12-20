/** Display helpers. Pure. */
export function mmss(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}
/** Time left in the interview. `liveSinceMs` is how long this connection has been live; the server's figure is the baseline. */
export function remainingMs(durationS: number, usedAtReadyMs: number, liveSinceMs: number): number {
  return Math.max(0, durationS * 1000 - usedAtReadyMs - Math.max(0, liveSinceMs));
}
export const REC_LABEL: Record<string, string> = {
  advance: "Suggest advancing", review: "Needs a closer look", do_not_advance: "Suggest not advancing", insufficient_evidence: "Not enough evidence to judge",
};
export const REC_TONE: Record<string, "good" | "warn" | "bad" | "muted"> = { advance: "good", review: "warn", do_not_advance: "bad", insufficient_evidence: "muted" };
export const STATUS_LABEL: Record<string, string> = {
  in_progress: "In progress", abandoned: "Did not finish", evaluating: "Evaluating…", evaluation_failed: "Evaluation failed", ready: "Ready to review", decided: "Decided",
};
export const COMP_STATUS: Record<string, string> = {
  scored: "Scored", insufficient_evidence: "Not enough evidence", not_assessed: "Not asked", evaluation_unreliable: "Could not be evaluated reliably",
};
export function ago(iso: string, now: number = Date.now()): string {
  const m = Math.round((now - Date.parse(iso)) / 60000);
  if (!Number.isFinite(m)) return "";
  if (m < 1) return "just now"; if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60); if (h < 48) return `${h} h ago`;
  return `${Math.round(h / 24)} days ago`;
}
/** Parse "one per line" textarea input into trimmed, non-empty lines. */
export const lines = (t: string): string[] => t.split("\n").map((x) => x.trim()).filter(Boolean);
