"use client";
import Link from "next/link";
import { useParams, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { ErrorBox, Loading } from "../../../../components/Spinner";
import { useRecruiter } from "../../../../components/RecruiterShell";
import { ago, REC_LABEL, REC_TONE, STATUS_LABEL } from "../../../../lib/product/format";
import type { InterviewDetail } from "../../../../lib/product/api";

export default function InterviewPage() {
  const { id } = useParams<{ id: string }>();
  const { api } = useRecruiter();
  const router = useRouter();
  const [d, setD] = useState<InterviewDetail | null>(null);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [copied, setCopied] = useState(false);
  const load = useCallback(() => { api.interview(id).then(setD).catch((e: Error) => setErr(e.message)); }, [api, id]);
  useEffect(() => { load(); const t = setInterval(load, 8000); return () => clearInterval(t); }, [load]);   // evaluations finish in the background

  const act = async (fn: () => Promise<unknown>, done: string) => { setErr(""); setMsg(""); try { await fn(); setMsg(done); load(); } catch (e) { setErr(e instanceof Error ? e.message : "Failed."); } };

  if (err && !d) return <ErrorBox message={err} onRetry={load} />;
  if (!d) return <Loading />;
  return (
    <div className="stack">
      <p><Link href="/">← All interviews</Link></p>
      <div className="row spread"><h1>{d.title}</h1>
        <button className="btn" onClick={() => act(() => api.setAccepting(d.id, !d.accepting), d.accepting ? "Link closed. New candidates cannot start." : "Link reopened.")}>
          {d.accepting ? "Close link" : "Reopen link"}</button></div>
      {err && <ErrorBox message={err} />}{msg && <p className="alert good" role="status">{msg}</p>}
      <div className="card stack">
        <div className="row"><b>Candidate link</b>{d.accepting ? <span className="badge good">Open</span> : <span className="badge">Closed</span>}</div>
        <div className="row"><input readOnly type="text" aria-label="Interview link" value={d.share_url} className="grow" onFocus={(e) => e.currentTarget.select()} />
          <button className="btn" onClick={() => { void navigator.clipboard?.writeText(d.share_url).then(() => { setCopied(true); setTimeout(() => setCopied(false), 1500); }); }}>{copied ? "Copied" : "Copy"}</button></div>
        <p className="muted">{d.duration_min} minutes · {d.competencies.map((c) => `${c.label} (${Math.round(c.weight * 100)}%)`).join(" · ")}</p>
      </div>
      <div className="card">
        <h2>Candidates ({d.candidates.length})</h2>
        {d.candidates.length === 0 ? <p className="muted">Nobody has started yet.</p> : (
          <table>
            <thead><tr><th>Candidate</th><th>Status</th><th>Suggestion</th><th>Score</th><th>Started</th><th></th></tr></thead>
            <tbody>{d.candidates.map((c) => {
              const open = c.status === "ready" || c.status === "decided";
              return (
                <tr key={c.session_id} className={open ? "click" : ""} onClick={open ? () => router.push(`/report/${c.session_id}`) : undefined}>
                  <td><b>{c.name}</b><br /><small>{c.email}</small></td>
                  <td><span className={`badge ${c.status === "ready" ? "warn" : c.status === "decided" ? "good" : c.status === "evaluation_failed" ? "bad" : ""}`}>{STATUS_LABEL[c.status] ?? c.status}</span>
                    {c.decision && <><br /><small>Decision: {c.decision}</small></>}</td>
                  <td>{c.recommendation ? <span className={`badge ${REC_TONE[c.recommendation] ?? ""}`}>{REC_LABEL[c.recommendation] ?? c.recommendation}</span> : "–"}</td>
                  <td>{c.weighted_score ?? "–"}{c.confidence ? <><br /><small>{c.confidence} confidence</small></> : null}</td>
                  <td>{ago(c.started_at)}<br /><small>{c.minutes} min spoken</small></td>
                  <td onClick={(e) => e.stopPropagation()}>
                    {open && <Link className="btn small" href={`/report/${c.session_id}`}>Review</Link>}
                    {c.status === "evaluation_failed" && <button className="btn small" onClick={() => act(() => api.reevaluate(c.session_id), "Evaluation queued again.")}>Retry evaluation</button>}
                    {(c.status === "in_progress" || c.status === "abandoned") && <button className="btn small" title="Let this candidate start a fresh attempt" onClick={() => { if (window.confirm(`Allow ${c.name} to start over? Their current attempt will be closed.`)) void act(() => api.allowRetry(c.session_id), "Retry allowed. They can use the same link.") }}>Allow retry</button>}
                  </td>
                </tr>);
            })}</tbody>
          </table>)}
      </div>
    </div>
  );
}
