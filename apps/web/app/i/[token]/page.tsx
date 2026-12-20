"use client";
/** Candidate journey: details -> AI disclosure + explicit consent -> mic check -> live interview -> thank-you.
 *  Consent is recorded server-side BEFORE a session exists, and a ticket (so any audio) is only issued for a consented session. */
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { LiveInterview } from "../../../components/LiveInterview";
import { InterviewerFace } from "../../../components/InterviewerFace";
import { MicCheck } from "../../../components/MicCheck";
import { ErrorBox, Loading } from "../../../components/Spinner";
import { ThankYou } from "../../ThankYou";
import { API, ApiError, candidateApi, type JoinInfo } from "../../../lib/product/api";
import { loadStored, patchStored, saveStored, type Stored } from "../../../lib/product/candidate-session";

type Phase = "loading" | "invalid" | "closed" | "details" | "consent" | "declined" | "mic" | "live" | "left" | "done";

export default function CandidatePage() {
  const { token } = useParams<{ token: string }>();
  const [phase, setPhase] = useState<Phase>("loading");
  const [info, setInfo] = useState<JoinInfo | null>(null);
  const [stored, setStored] = useState<Stored | null>(null);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [agree, setAgree] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const api = candidateApi();

  useEffect(() => {
    const st = loadStored(window.localStorage, token);
    setStored(st);
    api.join(token).then((i) => {
      setInfo(i);
      setPhase(st?.done ? "done" : st ? "left" : i.accepting ? "details" : "closed");
    }).catch((e: unknown) => {
      if (st?.done) setPhase("done");
      else if (e instanceof ApiError && e.status === 404) setPhase("invalid");
      else { setErr(e instanceof Error ? e.message : "Could not load the interview."); setPhase("invalid"); }
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  async function begin(consent: boolean) {
    if (!info) return;
    setBusy(true); setErr("");
    try {
      const r = await api.start(token, { name, email, consent, disclosure_version: info.disclosure.version });
      if ("declined" in r) { setPhase("declined"); return; }
      const st = { sessionId: r.session_id, resumeToken: r.resume_token };
      saveStored(window.localStorage, token, st); setStored(st); setPhase("mic");
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Could not start.");
      if (e instanceof ApiError && e.code === "disclosure_changed") setPhase("details");
    } finally { setBusy(false); }
  }

  const frame = (c: React.ReactNode) => <main className="narrow"><div className="brandbar"><span className="logo" aria-hidden="true" />Voice interviews</div>{c}</main>;
  if (phase === "loading") return frame(<Loading />);
  if (phase === "invalid") return frame(<div className="card"><h1>We couldn&apos;t open this interview</h1><p>{err || "This link isn't valid. Please check that you copied the whole link, or ask the person who sent it."}</p></div>);
  if (phase === "closed") return frame(<div className="card"><h1>This interview is closed</h1><p>The hiring team is no longer accepting new interviews on this link. If you think this is a mistake, please contact them.</p></div>);
  if (phase === "declined") return frame(<div className="card"><h1>No problem</h1><p>You chose not to continue, so nothing was recorded. You can close this window. If you would like another way to be assessed, please contact the hiring team.</p></div>);
  if (phase === "done" && stored) return <ThankYou sessionId={stored.sessionId} api={API} target={{ url: `${API}/api/sessions/${stored.sessionId}/feedback`, headers: { "X-Resume-Token": stored.resumeToken } }} />;
  if (phase === "done") return frame(<div className="card"><h1>Interview complete</h1><p>Thank you. The hiring team will review it and be in touch.</p></div>);
  if (!info) return null;

  if (phase === "left" && stored) return frame(
    <div className="card stack"><h1>Welcome back</h1>
      <p>You have an interview in progress for <b>{info.title}</b>. We&apos;ll pick up where you left off.</p>
      {err && <ErrorBox message={err} />}
      <button className="btn primary" onClick={() => setPhase("mic")}>Continue interview</button></div>);

  if (phase === "mic" && stored) return frame(<MicCheck onReady={() => setPhase("live")} />);

  if (phase === "live" && stored) return (
    <LiveInterview title={info.title} sessionId={stored.sessionId} resumeToken={stored.resumeToken}
      onCompleted={() => { patchStored(window.localStorage, token, { done: true }); setStored({ ...stored, done: true }); setPhase("done"); }}
      onFinishedElsewhere={() => { patchStored(window.localStorage, token, { done: true }); setStored({ ...stored, done: true }); setPhase("done"); }}
      onLeave={() => setPhase("left")} />);

  if (phase === "consent") return frame(
    <div className="card stack">
      <h1>Before we begin</h1>
      <div className="consent-box" tabIndex={0} aria-label="Notice about this interview">{info.disclosure.text}</div>
      <label className="row" style={{ alignItems: "flex-start", gap: 10, flexWrap: "nowrap" }}>
        <input type="checkbox" checked={agree} onChange={(e) => setAgree(e.target.checked)} style={{ marginTop: 3, width: 20, height: 20, flex: "none" }} />
        <span>I understand I will be speaking with an <b>AI interviewer</b>, and I consent to my voice being recorded and transcribed for this interview.</span>
      </label>
      {err && <ErrorBox message={err} />}
      <div className="row">
        <button className="btn" onClick={() => setPhase("details")} disabled={busy}>Back</button>
        <button className="btn primary" disabled={!agree || busy} onClick={() => void begin(true)}>{busy ? "Starting…" : "I agree: continue"}</button>
        <button className="btn" disabled={busy} onClick={() => void begin(false)}>I do not consent</button>
      </div>
      <p className="muted">Nothing is recorded until you agree. You can stop at any time.</p>
    </div>);

  return frame(
    <div className="card stack">
      <div className="welcome">
        <div className="face-mini"><InterviewerFace mode="waiting" size={92} /></div>
        <div><h1 style={{ marginBottom: 4 }}>{info.title}</h1>
          <p className="muted" style={{ margin: 0 }}>A relaxed conversation of about {info.duration_min} minutes with an AI interviewer.</p></div>
      </div>
      <p className="reassure">You don&apos;t need to be perfect. Think of it as a friendly chat about your experience. Take your time with every answer.</p>
      <ul className="cal-list">
        <li>Answer out loud, in your own words. There are no trick questions.</li>
        <li>It&apos;s fine to pause and think, to ask for a question to be repeated, or to ask what it means.</li>
        <li>If your connection drops or you refresh the page, reopen this link and the interview continues where you left off.</li>
        <li>A person on the hiring team reviews the result and makes every decision. The AI never decides alone.</li>
      </ul>
      <form onSubmit={(e) => { e.preventDefault(); setErr(""); setPhase("consent"); }}>
        <label className="field">Your name<input type="text" value={name} onChange={(e) => setName(e.target.value)} maxLength={100} required autoComplete="name" /></label>
        <label className="field">Your email<input type="email" value={email} onChange={(e) => setEmail(e.target.value)} maxLength={254} required autoComplete="email" /></label>
        {err && <ErrorBox message={err} />}
        <button className="btn primary" disabled={!name.trim() || !email.trim()}>Continue</button>
      </form>
    </div>);
}
