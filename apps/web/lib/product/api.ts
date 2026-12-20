/** Thin typed client for the product API. Pure fetch wrappers: no React, so they are unit-testable with an injected fetch. */
export const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) { super(message); }
}

export type Fetch = typeof fetch;

async function call<T>(f: Fetch, url: string, init: RequestInit): Promise<T> {
  let r: Response;
  try { r = await f(url, init); }
  catch { throw new ApiError(0, "network", "Could not reach the server. Check your connection and try again."); }
  if (r.ok) return (await r.json()) as T;
  let body: { error?: string; message?: string; detail?: unknown } = {};
  try { body = await r.json(); } catch { /* not JSON */ }
  const fallback = r.status === 429 ? "Too many attempts. Please wait a few minutes." : r.status >= 500 ? "Something went wrong on our side. Please try again." : "Request failed.";
  throw new ApiError(r.status, body.error ?? "error", typeof body.message === "string" && body.message ? body.message : fallback);
}

export const json = (method: string, body?: unknown, headers: Record<string, string> = {}): RequestInit => ({
  method, headers: { "Content-Type": "application/json", ...headers }, body: body === undefined ? undefined : JSON.stringify(body),
});

// ---- types (mirror apps/api/app/product) -----------------------------------------------------------------------------
export interface Competency { label: string; key?: string; weight: number; questions: string[]; expected_points: string[] }
export interface InterviewDef { title: string; jd: string; duration_min: number; competencies: Competency[] }
export interface Plan { warnings: string[]; [k: string]: unknown }
export interface InterviewRow { id: string; title: string; created_at: string; accepting: boolean; duration_min: number | null; started: number; completed: number; reports: number; undecided: number }
export interface CandidateRow {
  session_id: string; name: string; email: string; state: string; status: "in_progress" | "abandoned" | "evaluating" | "evaluation_failed" | "ready" | "decided";
  started_at: string; minutes: number; recommendation: string | null; weighted_score: number | null; confidence: string | null; decision: string | null;
}
export interface InterviewDetail { id: string; title: string; accepting: boolean; duration_min: number; rubric_version: string; share_url: string; plan: Plan; competencies: { key: string; label: string; weight: number }[]; candidates: CandidateRow[] }
export interface Evidence { span_time_approx_ms?: number; end_segment_id?: string; evidence_id: string; quote: string; polarity: "positive" | "negative"; segment_id: string; start_ms: number; end_ms: number; question_id: string | null; rubric_signal?: string }
export interface CompetencyReport { competency_id: string; status: string; score: number | null; confidence: string; rationale: string; reason: string; evidence: Evidence[]; speech_seconds: number; pass_scores: number[] }
export interface Report {
  overall: { recommendation: string; weighted_score: number | null; confidence: string; scored_weight: number; note: string };
  competencies: CompetencyReport[]; strengths: { text: string; evidence_ids: string[] }[]; gaps: { text: string; evidence_ids: string[] }[];
  flags: { needs_human_review: boolean; injection_suspected: boolean; fabricated_evidence_dropped: number; other_evidence_dropped: number; audio_quality_issue_pct: number };
  limitations: string[];
}
export interface TranscriptLine { role: "agent" | "candidate" | "system"; text: string; t_ms: number; segment_id?: string; question_id?: string | null; action?: string | null; interrupted?: boolean }
export interface Quality {
  response_latency_ms: { p50: number | null; p95: number | null; max: number | null; n: number }; hold_ms: { p50: number | null; p95: number | null };
  probes: number; reprompts: number; interruptions_by_candidate: number; disconnects: number; resumes: number; budget_used_pct: number | null; agent_to_candidate_word_ratio: number | null;
}
export interface Review {
  session_id: string; state: string; role_title: string; candidate: { name: string; email: string }; started_at: string; completed_at: string | null;
  consent: { granted: boolean; version: string; at: string } | null; questions: { id: string; competency: string; text: string }[];
  evaluation: "ready" | "pending" | "failed"; report: Report | null; decision: { value: string | null; note: string | null; at: string | null } | null;
  transcript: TranscriptLine[]; quality: Quality; candidate_feedback: { rating: number; comment: string } | null;
}
export interface QualityOverview {
  window_days: number; response_latency_ms: { p50: number | null; p95: number | null; turns: number }; sessions: Record<string, number>;
  completion_rate: number | null; interruptions: number; disconnects: number; resumes: number; llm_failures: number; candidate_rating: { avg: number | null; n: number };
}
export interface JoinInfo { title: string; duration_min: number; accepting: boolean; disclosure: { version: string; text: string } }

// ---- recruiter -------------------------------------------------------------------------------------------------------
const TOKEN_KEY = "vi.recruiter.token";
export const recruiterToken = {
  get: (): string => { try { return window.sessionStorage.getItem(TOKEN_KEY) ?? ""; } catch { return ""; } },
  set: (t: string): void => { try { window.sessionStorage.setItem(TOKEN_KEY, t); } catch { /* storage blocked */ } },
  clear: (): void => { try { window.sessionStorage.removeItem(TOKEN_KEY); } catch { /* ignore */ } },
};

export function recruiterApi(token: string, f: Fetch = (...a) => fetch(...a), api: string = API) {
  const h = { Authorization: `Bearer ${token}` };
  const get = <T,>(p: string) => call<T>(f, `${api}/api${p}`, { headers: h });
  const send = <T,>(m: string, p: string, b?: unknown) => call<T>(f, `${api}/api${p}`, json(m, b, h));
  return {
    me: () => get<{ ok: boolean }>("/me"),
    draft: (b: { title: string; jd: string; duration_min: number; criteria: { label: string; weight: number }[] }) =>
      send<{ source: "llm" | "template"; definition: InterviewDef; plan: Plan }>("POST", "/interviews/draft", b),
    preview: (d: InterviewDef) => send<{ definition: InterviewDef; plan: Plan }>("POST", "/interviews/preview", d),
    publish: (d: InterviewDef) => send<{ id: string; share_url: string }>("POST", "/interviews", d),
    interviews: () => get<{ interviews: InterviewRow[] }>("/interviews"),
    interview: (id: string) => get<InterviewDetail>(`/interviews/${id}`),
    setAccepting: (id: string, accepting: boolean) => send<{ accepting: boolean }>("POST", `/interviews/${id}/accepting`, { accepting }),
    review: (sid: string) => get<Review>(`/sessions/${sid}/review`),
    decide: (sid: string, decision: "advance" | "reject" | "hold", note: string) => send<{ decision: string }>("POST", `/sessions/${sid}/decision`, { decision, note }),
    allowRetry: (sid: string) => send<{ ok: boolean }>("POST", `/sessions/${sid}/allow-retry`),
    reevaluate: (sid: string) => send<{ ok: boolean }>("POST", `/sessions/${sid}/reevaluate`),
    quality: (days = 7) => get<QualityOverview>(`/metrics/quality?days=${days}`),
  };
}
export type RecruiterApi = ReturnType<typeof recruiterApi>;

// ---- candidate -------------------------------------------------------------------------------------------------------
export function candidateApi(f: Fetch = (...a) => fetch(...a), api: string = API) {
  return {
    join: (token: string) => call<JoinInfo>(f, `${api}/api/join/${encodeURIComponent(token)}`, {}),
    start: (token: string, b: { name: string; email: string; consent: boolean; disclosure_version: string }) =>
      call<{ session_id: string; resume_token: string } | { declined: true }>(f, `${api}/api/join/${encodeURIComponent(token)}/start`, json("POST", b)),
    ticket: (sid: string, resumeToken: string) =>
      call<{ session_id: string; ticket: string }>(f, `${api}/api/sessions/${sid}/ticket`, json("POST", undefined, { "X-Resume-Token": resumeToken })),
  };
}
