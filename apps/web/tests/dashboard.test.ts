import { describe, expect, it } from "vitest";
import { activity, kpis, pending, plural } from "../lib/product/dashboard";
import type { CandidateRow, InterviewDetail, InterviewRow } from "../lib/product/api";

const row = (o: Partial<InterviewRow>): InterviewRow => ({ id: "i1", title: "Role", created_at: "2026-12-21T01:00:00Z", accepting: true, duration_min: 25, started: 0, completed: 0, reports: 0, undecided: 0, ...o });
const cand = (o: Partial<CandidateRow>): CandidateRow => ({ session_id: "s1", name: "A", email: "a@x.io", state: "completed", status: "ready", started_at: "2026-12-21T01:10:00Z", minutes: 5, recommendation: null, weighted_score: null, confidence: null, decision: null, ...o });
const detail = (id: string, candidates: CandidateRow[]): InterviewDetail => ({ id, title: "Role", accepting: true, duration_min: 25, rubric_version: "1", share_url: "", plan: { warnings: [] }, competencies: [], candidates });

describe("dashboard derivations", () => {
  it("counts each entity once", () => {
    const rows = [row({ id: "a", started: 3, completed: 2, undecided: 2 }), row({ id: "b", started: 1, completed: 0 })];
    const d = new Map([["a", detail("a", [cand({ status: "ready" }), cand({ session_id: "s2", status: "ready" }), cand({ session_id: "s3", status: "in_progress" })])]]);
    expect(kpis(rows, d)).toEqual({ total: 2, completed: 2, awaiting: 2, inProgress: 1 + 1 });   // a: exact (1); b: no detail, started-completed (1)
  });
  it("never reports a negative in-progress count", () => { expect(kpis([row({ started: 0, completed: 2 })], new Map()).inProgress).toBe(0); });
  it("lists only interviews with undecided candidates and links a single one straight to its report", () => {
    const rows = [row({ id: "a", undecided: 1 }), row({ id: "b", undecided: 0 }), row({ id: "c", undecided: 2 })];
    const d = new Map([["a", detail("a", [cand({ session_id: "sx" })])]]);
    const p = pending(rows, d);
    expect(p.map((x) => x.id).sort()).toEqual(["a", "c"]);
    expect(p.find((x) => x.id === "a")!.href).toBe("/report/sx");
    expect(p.find((x) => x.id === "c")!.href).toBe("/interviews/c");
  });
  it("builds a newest-first feed from real records only", () => {
    const rows = [row({ id: "a" })];
    const d = new Map([["a", detail("a", [cand({ status: "evaluation_failed" }), cand({ session_id: "s2", status: "in_progress", started_at: "2026-12-21T02:00:00Z" })])]]);
    const kinds = activity(rows, d, 10).map((x) => x.kind);
    expect(kinds).toEqual(["started", "failed", "completed", "started", "created"]);
    expect(activity([], new Map())).toEqual([]);
  });
  it("pluralises", () => { expect(plural(1, "candidate")).toBe("1 candidate"); expect(plural(3, "candidate")).toBe("3 candidates"); });
});
