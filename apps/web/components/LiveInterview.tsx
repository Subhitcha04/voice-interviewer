"use client";
/** The live call. All behaviour (barge-in, reconnect, replay) is in VoiceClient and the reducer; this renders their state:
 *  a friendly illustrated interviewer (speaking / listening / nodding), the current caption, the last few lines, time left, and honest messages when the network drops. */
import { useEffect, useReducer, useRef, useState } from "react";
import { ApiError, candidateApi } from "../lib/product/api";
import { remainingMs, mmss } from "../lib/product/format";
import { InterviewerFace, type FaceMode } from "./InterviewerFace";
import { useNaturalMotion } from "../lib/motion/use-natural-motion";
import { initialState, reduce, type ServerMsg } from "../lib/realtime/reducer";
import { TicketRefused, VoiceClient, type Connection } from "../lib/realtime/rtc-client";

export interface LiveProps {
  title: string; sessionId: string; resumeToken: string;
  onCompleted(): void;               // the interview ended AND the closing sentence finished playing
  onFinishedElsewhere(): void;       // the server says this session is already complete / closed
  onLeave(): void;
}

export function LiveInterview({ title, sessionId, resumeToken, onCompleted, onFinishedElsewhere, onLeave }: LiveProps) {
  const [s, dispatch] = useReducer(reduce, undefined, () => initialState());
  const [conn, setConn] = useState<{ c: Connection; attempt: number; reason: string }>({ c: "connecting", attempt: 0, reason: "" });
  const [level, setLevel] = useState(0);
  const [liveMs, setLiveMs] = useState(0);
  const [failed, setFailed] = useState("");
  const [heardYou, setHeardYou] = useState(false);
  const [audioTrouble, setAudioTrouble] = useState(false);
  const [tip, setTip] = useState(0);
  const [noHear, setNoHear] = useState(false);
  const rig = useRef<HTMLDivElement>(null);
  const [faceSize, setFaceSize] = useState(300);
  useEffect(() => {
    const fit = () => setFaceSize(Math.round(Math.max(180, Math.min(340, window.innerHeight * 0.37, window.innerWidth - 80))));
    fit(); window.addEventListener("resize", fit); return () => window.removeEventListener("resize", fit);
  }, []);
  const agentLevel = useRef(0);
  const live = useRef({ mode: "waiting" as FaceMode, speaking: false });
  const client = useRef<VoiceClient | null>(null);
  const cb = useRef({ onCompleted, onFinishedElsewhere });
  cb.current = { onCompleted, onFinishedElsewhere };

  useEffect(() => {
    const api = candidateApi();
    const vc = new VoiceClient({
      onMessage: (m: ServerMsg) => { if (m.type === "ready") setLiveMs(0); if (m.type === "playback_started") setAudioTrouble(false); dispatch(m); },
      onConnection: (c, i) => {
        setConn({ c, attempt: i.attempt ?? 0, reason: i.reason ?? "" });
        if (c === "failed") setFailed(i.reason ?? "failed");
      },
      onAgentLevel: (l) => { agentLevel.current = l; },
      onLevel: (db, speaking) => { setLevel(Math.max(0, Math.min(100, (db + 70) * (100 / 70)))); setHeardYou(speaking); },
    }, {
      sessionId,
      ticket: async (sid) => {
        try { return await api.ticket(sid, resumeToken); }
        catch (e) {
          if (e instanceof ApiError && (e.code === "completed" || e.code === "closed")) { cb.current.onFinishedElsewhere(); throw new TicketRefused(e.message, e.code); }
          if (e instanceof ApiError && (e.status === 401 || e.status === 404 || e.status === 403)) throw new TicketRefused(e.message, e.code);
          throw e;                                                         // network / 429 / 5xx: the client retries with backoff
        }
      },
    });
    client.current = vc;
    vc.start().catch((e: unknown) => { setFailed(e instanceof DOMException && e.name === "NotAllowedError" ? "mic_denied" : "start_failed"); vc.stop(); });
    return () => vc.stop();                                                // navigation must never leave the mic hot
  }, [sessionId, resumeToken]);

  // The interview is over only when the server said so AND the connection closed (the client waits for the last audio to drain).
  const done = s.completed && conn.c === "closed";
  useEffect(() => { if (done) cb.current.onCompleted(); }, [done]);

  // Time left: the server's figure at `ready`, then counted locally while connected.
  useEffect(() => {
    if (conn.c !== "live" || s.agentState === "completed") return;
    const t = setInterval(() => setLiveMs((v) => v + 500), 500);
    return () => clearInterval(t);
  }, [conn.c, s.agentState]);
  const left = s.durationS > 0 ? remainingMs(s.durationS, s.timeUsedMs, liveMs) : null;

  // If the interviewer's line is waiting for audio that never starts (provider error, blocked output), do not leave the candidate
  // staring at a silent screen: show the text after 3 s and say what to check. A real playback start clears the notice again.
  const waiting = s.agentState === "speaking" && s.pending.length > 0;
  useEffect(() => {
    if (!waiting) return;
    const t = setTimeout(() => { setAudioTrouble(true); dispatch({ type: "playback_started" }); }, 3000);
    return () => clearTimeout(t);
  }, [waiting, s.pending.length]);
  useEffect(() => { const t = setInterval(() => setTip((v) => v + 1), 9000); return () => clearInterval(t); }, []);

  const recent = s.transcript.slice(-6);
  const lastLine = s.transcript[s.transcript.length - 1];
  const mode: FaceMode =
    failed || s.error || s.takenOver ? "error"
    : conn.c !== "live" ? "paused"
    : s.agentState === "speaking" ? "speaking"
    : s.agentState === "paused" ? "paused"
    : heardYou ? "listening"
    : lastLine?.role === "candidate" && s.agentState !== "completed" ? "thinking"       // the answer is in; the interviewer is working out what to say
    : "waiting";
  const status = conn.c === "connecting" ? "Connecting…" : mode === "speaking" ? "Speaking" : mode === "listening" ? "Listening to your answer" : mode === "thinking" ? "Thinking…"
    : mode === "paused" ? (conn.c === "reconnecting" ? "Reconnecting…" : "Paused") : mode === "error" ? "Something needs your attention" : s.agentState === "completed" ? "Wrapping up…" : "Waiting for your answer. Take your time";
  live.current.mode = mode; live.current.speaking = heardYou;
  useNaturalMotion(rig, () => ({ mode: live.current.mode, candidateSpeaking: live.current.speaking, agentLevel: agentLevel.current }));

  // Tell the candidate EARLY when we are not hearing them: waiting for an answer for 8 s with no voice at all.
  const waitingSince = useRef(0); const heardSince = useRef(false);
  useEffect(() => { waitingSince.current = Date.now(); heardSince.current = false; setNoHear(false); }, [mode === "waiting"]);   // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (heardYou) { heardSince.current = true; setNoHear(false); } }, [heardYou]);
  useEffect(() => {
    if (mode !== "waiting" || s.agentState !== "listening") return;
    const t = setInterval(() => { if (!heardSince.current && Date.now() - waitingSince.current >= 8000) setNoHear(true); }, 1000);
    return () => clearInterval(t);
  }, [mode, s.agentState]);

  const TIPS = ["It's okay to pause and think before you answer.", "Answer in your own words. There are no trick questions.", "You can ask me to repeat or clarify any question.", "A real example from your experience is always a good answer."];

  return (
    <div className="stage">
      <header>
        <div><span className="eyebrow">Voice interview</span><b className="ttl">{title}</b></div>
        <span className="pill" aria-live="off">{left != null ? <>About <b>{mmss(left)}</b> left</> : "Starting"}</span>
      </header>
      <div className="center">
        <div className={`face-frame ${mode}`}><InterviewerFace ref={rig} mode={mode} size={faceSize} /></div>
        <p className={`status ${mode}`} role="status" aria-live="polite">{status}</p>
        {mode === "waiting" && !noHear && <p className="tip" aria-hidden="true" key={tip}>{TIPS[tip % TIPS.length]}</p>}
        {conn.c === "reconnecting" && <p className="banner" role="alert">Connection lost. Reconnecting{conn.attempt > 1 ? ` (attempt ${conn.attempt})` : ""}… Your answers so far are saved and the interview will pick up where you left off.</p>}
        {s.takenOver && <p className="banner bad" role="alert">This interview was opened in another window, so this one has stopped. Close the other window, then reload this page to continue here.</p>}
        {failed === "mic_denied" && <p className="banner bad" role="alert">The microphone is blocked. Allow it in your browser, then reload this page to continue.</p>}
        {failed && failed !== "mic_denied" && !s.takenOver && <p className="banner bad" role="alert">We could not keep the connection. Your progress is saved. Check your network and reload this page to continue.</p>}
        {s.error && <p className="banner bad" role="alert">Something went wrong ({s.error}). If it persists, reload this page.</p>}
        {noHear && <p className="banner" role="alert">We can&apos;t hear you yet. Check that your microphone isn&apos;t muted and that the right one is selected, then try speaking again.</p>}
        {audioTrouble && <p className="banner" role="alert">We&apos;re having trouble playing the interviewer&apos;s voice, so the words are shown here instead. You can keep answering out loud. Check your volume, try headphones, or reload this page.</p>}
        {s.liveCaption && <div className="caption-card"><small>Interviewer</small><p className="caption" aria-live="off">{s.liveCaption}</p></div>}
        {recent.length > 0 && <details className="recent-wrap"><summary>Conversation so far</summary>
          <div className="recent" aria-label="Recent conversation">
            {recent.map((l) => <p key={l.id} className={l.role === "candidate" ? "me" : ""}><b>{l.role === "agent" ? "Interviewer" : "You"}:</b> {l.text.replace("—[interrupted]", "").trim() || "…"}{l.interrupted ? " —" : ""}</p>)}
          </div></details>}
      </div>
      <footer>
        <div className="row"><span className="muted">Your mic</span><div className="meter" role="meter" aria-label="Microphone level" aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(level)}><div style={{ width: `${level}%` }} /></div></div>
        <small className="muted foot-note">AI interviewer · a person reviews every interview</small>
        <button className="btn" onClick={() => { if (window.confirm("Leave the interview? Your progress is saved and you can come back with the same link.")) { client.current?.stop(); onLeave(); } }}>Leave</button>
      </footer>
    </div>
  );
}
