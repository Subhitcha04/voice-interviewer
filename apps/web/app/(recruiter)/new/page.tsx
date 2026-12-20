"use client";
import Link from "next/link";
import { useState } from "react";
import { ErrorBox } from "../../../components/Spinner";
import { useRecruiter } from "../../../components/RecruiterShell";
import { lines } from "../../../lib/product/format";
import type { InterviewDef, Plan } from "../../../lib/product/api";

interface Crit { label: string; weight: number }
interface Draft { label: string; weight: number; questions: string; points: string }
const SUGGESTIONS = ["Problem solving", "Communication", "System design", "Ownership", "Debugging", "Collaboration"];

export default function NewInterview() {
  const { api } = useRecruiter();
  const [step, setStep] = useState<1 | 2 | 3>(1);
  const [title, setTitle] = useState("");
  const [jd, setJd] = useState("");
  const [minutes, setMinutes] = useState(25);
  const [crit, setCrit] = useState<Crit[]>([{ label: "", weight: 1 }, { label: "", weight: 1 }]);
  const [drafts, setDrafts] = useState<Draft[]>([]);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [source, setSource] = useState<"llm" | "template">("template");
  const [share, setShare] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [copied, setCopied] = useState(false);

  const filled = crit.filter((c) => c.label.trim().length >= 2);
  const def = (): InterviewDef => ({
    title: title.trim(), jd, duration_min: minutes,
    competencies: drafts.map((d) => ({ label: d.label.trim(), weight: d.weight, questions: lines(d.questions), expected_points: lines(d.points) })),
  });
  const guard = async (fn: () => Promise<void>) => { setBusy(true); setErr(""); try { await fn(); } catch (e) { setErr(e instanceof Error ? e.message : "Something went wrong."); } finally { setBusy(false); } };

  const makeDraft = () => guard(async () => {
    const r = await api.draft({ title: title.trim(), jd, duration_min: minutes, criteria: filled.map((c) => ({ label: c.label.trim(), weight: c.weight })) });
    setDrafts(r.definition.competencies.map((c) => ({ label: c.label, weight: c.weight, questions: c.questions.join("\n"), points: c.expected_points.join("\n") })));
    setPlan(r.plan); setSource(r.source); setStep(2);
  });
  const recheck = () => guard(async () => { const r = await api.preview(def()); setPlan(r.plan); });
  const publish = () => guard(async () => { const r = await api.publish(def()); setShare(r.share_url); setStep(3); });
  const set = (i: number, p: Partial<Draft>) => setDrafts((d) => d.map((x, j) => (j === i ? { ...x, ...p } : x)));
  const setC = (i: number, p: Partial<Crit>) => setCrit((d) => d.map((x, j) => (j === i ? { ...x, ...p } : x)));

  return (
    <div className="stack">
      <h1>New interview</h1>
      <ol className="steps" aria-label="Progress">{[1, 2, 3].map((n) => <li key={n} className={step >= n ? "on" : ""} />)}</ol>
      {err && <ErrorBox message={err} />}

      {step === 1 && (
        <form className="card" onSubmit={(e) => { e.preventDefault(); void makeDraft(); }}>
          <h2>1 · What are you hiring for?</h2>
          <label className="field">Role title<input type="text" value={title} onChange={(e) => setTitle(e.target.value)} maxLength={80} required placeholder="e.g. Backend Engineer, Payments" /></label>
          <label className="field">Role description <span className="hint">Optional. Paste the job description: questions are tailored to it.</span>
            <textarea value={jd} onChange={(e) => setJd(e.target.value)} maxLength={8000} rows={5} /></label>
          <label className="field">Interview length (minutes)<input type="number" min={10} max={60} value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} required /></label>
          <h3>What should the interview evaluate?</h3>
          <p className="muted">2 to 6 criteria. Weight shows how much each counts toward the overall suggestion. Stick to skills and behaviours; questions about protected characteristics are blocked.</p>
          {crit.map((c, i) => (
            <div className="row" key={i} style={{ marginBottom: 8 }}>
              <input aria-label={`Criterion ${i + 1}`} className="grow" type="text" value={c.label} maxLength={80} placeholder="e.g. API design" onChange={(e) => setC(i, { label: e.target.value })} />
              <input aria-label={`Weight for criterion ${i + 1}`} type="number" min={1} max={10} step={1} value={c.weight} style={{ width: 80 }} onChange={(e) => setC(i, { weight: Number(e.target.value) || 1 })} />
              <button type="button" className="btn small" disabled={crit.length <= 2} onClick={() => setCrit(crit.filter((_, j) => j !== i))} aria-label={`Remove criterion ${i + 1}`}>✕</button>
            </div>))}
          <div className="row" style={{ marginBottom: 16 }}>
            <button type="button" className="btn small" disabled={crit.length >= 6} onClick={() => setCrit([...crit, { label: "", weight: 1 }])}>+ Add criterion</button>
            {SUGGESTIONS.filter((s) => !crit.some((c) => c.label === s)).slice(0, 4).map((s) => (
              <button type="button" key={s} className="btn small" disabled={crit.length >= 6 && !crit.some((c) => !c.label.trim())}
                onClick={() => { const empty = crit.findIndex((c) => !c.label.trim()); empty >= 0 ? setC(empty, { label: s }) : setCrit([...crit, { label: s, weight: 1 }]); }}>{s}</button>))}
          </div>
          <button className="btn primary" disabled={busy || !title.trim() || filled.length < 2}>{busy ? "Drafting questions…" : "Draft interview"}</button>
        </form>)}

      {step === 2 && (
        <div className="stack">
          <div className="card">
            <h2>2 · Review the plan</h2>
            <p className="muted">{source === "llm" ? "Questions were drafted from your criteria and role description." : "Starter questions were generated from templates. Edit them to fit the role."} Each candidate hears one question per criterion; if you add several variants, they are rotated so candidates are not all asked the same thing.</p>
            {plan?.warnings?.map((w, i) => <p key={i} className="alert warn">{w}</p>)}
          </div>
          {drafts.map((d, i) => (
            <div className="card" key={i}>
              <div className="row"><h3 className="grow">{d.label}</h3>
                <label className="muted">Weight <input aria-label={`Weight of ${d.label}`} type="number" min={0.05} max={10} step={0.05} value={d.weight} style={{ width: 70 }} onChange={(e) => set(i, { weight: Number(e.target.value) || 0.5 })} /></label></div>
              <label className="field">Questions <span className="hint">One per line. The first is asked by default; extra lines are alternative wordings of the same question.</span>
                <textarea rows={4} value={d.questions} onChange={(e) => set(i, { questions: e.target.value })} /></label>
              <label className="field">What a strong answer covers <span className="hint">One point per line. Used to decide when to probe deeper and what counts as evidence.</span>
                <textarea rows={3} value={d.points} onChange={(e) => set(i, { points: e.target.value })} /></label>
            </div>))}
          <div className="row">
            <button className="btn" onClick={() => setStep(1)} disabled={busy}>Back</button>
            <button className="btn" onClick={recheck} disabled={busy}>Check plan</button>
            <button className="btn primary" onClick={publish} disabled={busy}>{busy ? "Publishing…" : "Publish interview"}</button>
          </div>
        </div>)}

      {step === 3 && (
        <div className="card stack">
          <h2>3 · Share this link</h2>
          <p>Candidates open it, read the AI disclosure, give consent and start. Each person gets one attempt; you can allow a retry from the interview page.</p>
          <div className="row"><input type="text" readOnly value={share} aria-label="Interview link" onFocus={(e) => e.currentTarget.select()} className="grow" />
            <button className="btn primary" onClick={() => { void navigator.clipboard?.writeText(share).then(() => setCopied(true)); }}>{copied ? "Copied" : "Copy link"}</button></div>
          <p className="muted">Everyone with this link can start an interview, so share it only with the people you invite. You can close it at any time.</p>
          <div className="row"><Link className="btn" href="/">All interviews</Link></div>
        </div>)}
    </div>
  );
}
