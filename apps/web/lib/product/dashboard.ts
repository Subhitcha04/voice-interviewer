/** Pure derivations for the overview page. Everything comes from the two list/detail API responses; nothing is invented.
 *  Caveat (stated in the UI copy and README): the API has no event log, so "completed at" is the candidate's start time plus the minutes they spent. */
import type { InterviewDetail, InterviewRow } from "./api";

export interface Kpis { total: number; completed: number; awaiting: number; inProgress: number }
export function kpis(rows: InterviewRow[], details: Map<string, InterviewDetail>): Kpis {
  let completed = 0, awaiting = 0, inProgress = 0;
  for (const r of rows) {
    completed += r.completed; awaiting += r.undecided;
    const d = details.get(r.id);
    inProgress += d ? d.candidates.filter((c) => c.status === "in_progress").length : Math.max(0, r.started - r.completed);
  }
  return { total: rows.length, completed, awaiting, inProgress };
}

export interface PendingItem { id: string; title: string; count: number; completedAtMs: number | null; href: string }
const FINISHED = new Set(["evaluating", "evaluation_failed", "ready", "decided"]);
const doneAt = (startedAt: string, minutes: number) => new Date(startedAt).getTime() + Math.max(0, minutes) * 60_000;
export function pending(rows: InterviewRow[], details: Map<string, InterviewDetail>): PendingItem[] {
  return rows.filter((r) => r.undecided > 0).map((r) => {
    const ready = details.get(r.id)?.candidates.filter((c) => c.status === "ready") ?? [];
    const latest = ready.length ? Math.max(...ready.map((c) => doneAt(c.started_at, c.minutes))) : null;
    const href = r.undecided === 1 && ready.length === 1 ? `/report/${ready[0].session_id}` : `/interviews/${r.id}`;
    return { id: r.id, title: r.title, count: r.undecided, completedAtMs: latest, href };
  }).sort((a, b) => (b.completedAtMs ?? 0) - (a.completedAtMs ?? 0));
}

export type ActivityKind = "completed" | "started" | "created" | "failed";
export interface ActivityItem { id: string; kind: ActivityKind; label: string; role: string; atMs: number; href: string }
const LABEL: Record<ActivityKind, string> = { completed: "Candidate completed interview", started: "Candidate started interview", created: "Interview created", failed: "Evaluation failed" };
export function activity(rows: InterviewRow[], details: Map<string, InterviewDetail>, limit = 6): ActivityItem[] {
  const out: ActivityItem[] = [];
  for (const r of rows) {
    out.push({ id: `c-${r.id}`, kind: "created", label: LABEL.created, role: r.title, atMs: new Date(r.created_at).getTime(), href: `/interviews/${r.id}` });
    for (const c of details.get(r.id)?.candidates ?? []) {
      const href = `/interviews/${r.id}`;
      out.push({ id: `s-${c.session_id}`, kind: "started", label: LABEL.started, role: r.title, atMs: new Date(c.started_at).getTime(), href });
      if (FINISHED.has(c.status)) out.push({ id: `d-${c.session_id}`, kind: "completed", label: LABEL.completed, role: r.title, atMs: doneAt(c.started_at, c.minutes), href });
      if (c.status === "evaluation_failed") out.push({ id: `f-${c.session_id}`, kind: "failed", label: LABEL.failed, role: r.title, atMs: doneAt(c.started_at, c.minutes) + 1, href });
    }
  }
  return out.filter((a) => Number.isFinite(a.atMs)).sort((a, b) => b.atMs - a.atMs).slice(0, limit);
}
export function greeting(hour: number): string { return hour < 5 ? "Hello" : hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening"; }
export const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;
