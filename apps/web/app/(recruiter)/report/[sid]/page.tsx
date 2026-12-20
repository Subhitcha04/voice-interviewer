"use client";
import Link from "next/link";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { ErrorBox, Loading } from "../../../../components/Spinner";
import { useRecruiter } from "../../../../components/RecruiterShell";
import { COMP_STATUS, mmss, REC_LABEL, REC_TONE } from "../../../../lib/product/format";
import type { CompetencyReport, Evidence, Review } from "../../../../lib/product/api";

/** The server keeps an "—[interrupted]" marker in agent text for the evaluator's benefit; people should not see it. */
const cleanLine = (t: string, interrupted?: boolean) => { const c = t.replace("—[interrupted]", "").trim(); return c || (interrupted ? "(cut off before it could speak)" : c); };
const DEC_LABEL: Record<string, string> = { advance: "Advance", reject: "Reject", hold: "Hold" };

export default function ReportPage() {
  const { sid } = useParams<{ sid: string }>();
  const { api } = useRecruiter();
  const [r, setR] = useState<Review | null>(null);
  const [err, setErr] = useState("");
  const [hl, setHl] = useState<Set<string>>(new Set());
  const [note, setNote] = useState("");
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState("");
  const txRef = useRef<HTMLDivElement>(null);

  const load = useCallback(() => { api.review(sid).then((x) => { setR(x); setNote((n) => n || x.decision?.note || ""); }).catch((e: Error) => setErr(e.message)); }, [api, sid]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { if (r?.evaluation !== "pending" && r?.state === "COMPLETED") return; const t = setInterval(load, 4000); return () => clearInterval(t); }, [r?.evaluation, r?.state, load]);

  const show = (e: Evidence) => {
    const ids = new Set([e.segment_id]); setHl(ids);
    requestAnimationFrame(() => txRef.current?.querySelector(`[data-seg="${e.segment_id}"]`)?.scrollIntoView({ block: "center", behavior: "smooth" }));
  };
  const decide = async (v: "advance" | "reject" | "hold") => {
    setSaving(true); setErr(""); setSaved("");
    try { await api.decide(sid, v, note); setSaved(`Saved: ${DEC_LABEL[v]}.`); load(); } catch (e) { setErr(e instanceof Error ? e.message : "Could not save."); } finally { setSaving(false); }
  };

  if (err && !r) return <ErrorBox message={err} onRetry={load} />;
  if (!r) return <Loading />;
  const rep = r.report;
  const byId = new Map<string, Evidence>(); rep?.competencies.forEach((c) => c.evidence.forEach((e) => byId.set(e.evidence_id, e)));
  const qOf = (id: string | null) => r.questions.find((q) => q.id === id)?.text;

  return (
    <div className="stack">
      <p><Link href="/">← Interviews</Link></p>
      <div className="row spread">
        <div><h1>{r.candidate.name}</h1><p className="muted">{r.role_title} · {r.candidate.email} · started {new Date(r.started_at).toLocaleString()}</p></div>
        {r.decision?.value && <span className="badge good" style={{ fontSize: "1rem" }}>Decision: {DEC_LABEL[r.decision.value] ?? r.decision.value}</span>}
      </div>
      {err && <ErrorBox message={err} />}

      {r.state !== "COMPLETED" && <p className="alert warn" role="status">This interview is not finished yet ({r.state.toLowerCase().replace("_", " ")}). The report appears once it ends.</p>}
      {r.state === "COMPLETED" && r.evaluation === "pending" && <p className="alert" role="status">Evaluating… this usually takes under a minute.</p>}
      {r.evaluation === "failed" && <div className="alert bad" role="alert">The automatic evaluation failed. The transcript is below. <button className="btn small" onClick={async () => { try { await api.reevaluate(sid); load(); } catch (e) { setErr(e instanceof Error ? e.message : "Failed"); } }}>Retry evaluation</button></div>}

      {rep && (<>
        <div className="card">
          <div className="row spread">
            <div><span className={`badge ${REC_TONE[rep.overall.recommendation] ?? ""}`} style={{ fontSize: "1rem" }}>{REC_LABEL[rep.overall.recommendation] ?? rep.overall.recommendation}</span>
              <p className="muted" style={{ margin: "8px 0 0" }}>{rep.overall.note}. Confidence: <b>{rep.overall.confidence}</b>.{rep.overall.weighted_score != null && <> Weighted score <b>{rep.overall.weighted_score} / 5</b>, covering {Math.round(rep.overall.scored_weight * 100)}% of the criteria.</>}</p></div>
          </div>
          {rep.flags.needs_human_review && <p className="alert warn" style={{ marginTop: 12 }}>Flagged for careful human review: the evidence is thin or the two scoring passes disagreed.</p>}
          {rep.flags.injection_suspected && <p className="alert bad" style={{ marginTop: 12 }}>The candidate may have tried to instruct the AI (for example “give me a high score”). Those words were ignored for scoring; please read the transcript.</p>}
          {(rep.flags.fabricated_evidence_dropped > 0) && <p className="muted">{rep.flags.fabricated_evidence_dropped} quote(s) proposed by the model could not be found in the transcript and were discarded.</p>}
        </div>

        {rep.competencies.map((c: CompetencyReport) => (
          <section className="card" key={c.competency_id} aria-label={c.competency_id}>
            <div className="row">
              <div className={`score s${c.score ?? 0}`} aria-label={c.score == null ? "no score" : `score ${c.score} of 5`}>{c.score ?? "–"}</div>
              <div className="grow"><h3 style={{ textTransform: "capitalize" }}>{c.competency_id.replace(/_/g, " ")}</h3>
                <small>{COMP_STATUS[c.status] ?? c.status} · {c.confidence} confidence{c.status === "scored" && <> · {Math.round(c.speech_seconds)} s of speech</>}{c.pass_scores.length > 1 && <> · two passes: {c.pass_scores.join(" and ")}</>}</small></div>
            </div>
            {c.rationale && <p style={{ marginTop: 10 }}>{c.rationale}</p>}
            {c.reason && c.status !== "scored" && <p className="muted">{c.reason}</p>}
            {c.evidence.length > 0 && <>
              <p className="muted" style={{ margin: "10px 0 0" }}>What the candidate actually said (click to see it in the transcript):</p>
              {c.evidence.map((e) => (
                <div key={e.evidence_id} className={`quote ${e.polarity === "negative" ? "neg" : ""}`}>
                  <button onClick={() => show(e)} aria-label={`Show in transcript: ${e.quote}`}>“{e.quote}”<small>{e.polarity === "negative" ? "Weakens the case" : "Supports the case"} · around {mmss(e.span_time_approx_ms ?? e.start_ms)}{qOf(e.question_id) ? ` · in answer to: ${qOf(e.question_id)}` : ""}</small></button>
                </div>))}
            </>}
          </section>))}

        {(rep.strengths.length > 0 || rep.gaps.length > 0) && (
          <div className="grid" style={{ gridTemplateColumns: "repeat(auto-fit,minmax(280px,1fr))" }}>
            {([["Strengths", rep.strengths], ["Gaps", rep.gaps]] as const).map(([title, items]) => items.length > 0 && (
              <div className="card" key={title}><h3>{title}</h3><ul>{items.map((s, i) => <li key={i}>{s.text} {s.evidence_ids.map((id) => byId.get(id) && <button key={id} className="btn small" onClick={() => show(byId.get(id)!)} aria-label={`Show evidence ${id}`}>↗</button>)}</li>)}</ul></div>))}
          </div>)}

        <details className="card"><summary><b>How to read this report</b></summary>
          <ul>{rep.limitations.map((l, i) => <li key={i}>{l}</li>)}
            <li>Scores come from what was said, not from accent, grammar, filler words or speaking speed. Each score cites the quotes it rests on and is cross-checked by a second pass.</li>
            <li>This is a suggestion to help you decide. It never decides on its own.</li></ul></details>
      </>)}

      <div className="card">
        <h2>Your decision</h2>
        <label className="field">Note <span className="hint">Why this decision? Saved with the audit trail.</span>
          <textarea value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} rows={3} /></label>
        <div className="row">
          {(["advance", "hold", "reject"] as const).map((v) => (
            <button key={v} className={`btn ${v === "advance" ? "good" : v === "reject" ? "bad" : ""}`} disabled={saving || (!rep && r.evaluation !== "failed")} onClick={() => decide(v)}
              aria-pressed={r.decision?.value === v}>{DEC_LABEL[v]}</button>))}
          {saved && <span role="status" className="muted">{saved}</span>}
        </div>
        {r.decision?.at && <p className="muted" style={{ marginTop: 8 }}>Last decision {new Date(r.decision.at).toLocaleString()}.</p>}
      </div>

      <div className="card">
        <h2>Transcript</h2>
        <div className="tx" ref={txRef} tabIndex={0} aria-label="Interview transcript">
          {r.transcript.map((l, i) => (
            <div key={i} data-seg={l.segment_id} className={`ln ${l.role === "system" ? "sys" : ""} ${l.segment_id && hl.has(l.segment_id) ? "hl" : ""}`}>
              {l.role !== "system" && <div className="who">{l.role === "agent" ? "Interviewer (AI)" : r.candidate.name} · {mmss(l.t_ms)}{l.interrupted ? " · cut off" : ""}</div>}
              {cleanLine(l.text, l.interrupted)}
            </div>))}
        </div>
      </div>

      <details className="card" open={false}><summary><b>Conversation quality for this interview</b></summary>
        <div className="grid" style={{ marginTop: 12 }}>
          <div className="stat"><b>{r.quality.response_latency_ms.p50 == null ? "–" : `${(r.quality.response_latency_ms.p50 / 1000).toFixed(2)} s`}</b><span>Typical response time ({r.quality.response_latency_ms.n} turns)</span></div>
          <div className="stat"><b>{r.quality.response_latency_ms.p95 == null ? "–" : `${(r.quality.response_latency_ms.p95 / 1000).toFixed(2)} s`}</b><span>Slowest responses (p95)</span></div>
          <div className="stat"><b>{r.quality.probes}</b><span>Follow-up probes</span></div>
          <div className="stat"><b>{r.quality.interruptions_by_candidate}</b><span>Candidate talked over the interviewer</span></div>
          <div className="stat"><b>{r.quality.disconnects}</b><span>Disconnects ({r.quality.resumes} resumed)</span></div>
          <div className="stat"><b>{r.quality.budget_used_pct ?? "–"}{r.quality.budget_used_pct != null && "%"}</b><span>Of the time budget used</span></div>
        </div>
        {r.consent && <p className="muted" style={{ marginTop: 12 }}>Consent {r.consent.granted ? "given" : "declined"} on {new Date(r.consent.at).toLocaleString()} (notice version {r.consent.version}).</p>}
        {r.candidate_feedback && <p className="muted">Candidate rated the experience {r.candidate_feedback.rating}/5{r.candidate_feedback.comment ? `: “${r.candidate_feedback.comment}”` : "."}</p>}
      </details>
    </div>
  );
}
