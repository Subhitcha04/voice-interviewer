"use client";
/** S4 bare page: start/stop, connection badge, mic level, agent state, transcript. Consent/FSM/timer are S7. */
import { useEffect, useReducer, useRef, useState } from "react";
import { VoiceClient, type Connection } from "../../lib/realtime/rtc-client";
import { initialState, reduce, type ServerMsg } from "../../lib/realtime/reducer";
import { completedSession, markCompleted } from "../../lib/realtime/completion";
import { ThankYou } from "../ThankYou";

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

const COLOR: Record<Connection, string> = { idle: "#888", connecting: "#d90", live: "#2a2", reconnecting: "#d90", closed: "#888", failed: "#c22" };

export default function Page() {
  const [s, dispatch] = useReducer(reduce, undefined, () => initialState());
  const [conn, setConn] = useState<{ c: Connection; info: string }>({ c: "idle", info: "" });
  const [level, setLevel] = useState<{ db: number; speaking: boolean }>({ db: -120, speaking: false });
  const [stats, setStats] = useState({ holds: 0, drains: 0 });
  const [err, setErr] = useState("");
  const client = useRef<VoiceClient | null>(null);
  const sid = useRef("");                                     // this interview's session id (the client is dropped once it closes)
  const [locked, setLocked] = useState<string | null | undefined>(undefined);   // undefined = not checked yet

  useEffect(() => () => client.current?.stop(), []);          // navigation / HMR must not leave the mic hot
  useEffect(() => { setLocked(completedSession(window.localStorage)); }, []);   // a finished candidate who comes back lands on the thank-you page

  function onMessage(m: ServerMsg) {
    if (m.type === "ready") sid.current = m.session_id;
    if (m.type === "session_completed") markCompleted(window.localStorage, sid.current);   // locked from this moment, even if the tab is closed during the last sentence
    dispatch(m);
  }

  async function start() {
    if (client.current) return;                                 // Start pressed twice while the permission prompt is open
    setErr("");
    client.current = new VoiceClient({
      onMessage,
      onConnection: (c, i) => { if (c === "failed" || c === "closed") client.current = null; setConn({ c, info: [i.attempt ? `attempt ${i.attempt}` : "", i.rttMs ? `${i.rttMs} ms` : "", i.reason ?? ""].filter(Boolean).join(" · ") }); },
      onLevel: (db, speaking) => setLevel({ db, speaking }),
      onStats: setStats,
    });
    try { await client.current.start(); }
    catch (e) { setErr(e instanceof Error && e.name === "NotAllowedError" ? "Microphone blocked: allow it in the address bar and press Start again." : `Could not start: ${String(e)}`); client.current?.stop(); client.current = null; }
  }
  // Interview over AND its closing sentence has finished playing (the client closes only after the audio drains).
  const finished = s.completed && conn.c === "closed";
  if (locked === undefined) return null;                      // do not flash a Start button before we know
  if (finished || locked !== null) return <ThankYou sessionId={sid.current || locked || "unknown"} api={API} />;

  const running = conn.c !== "idle" && conn.c !== "closed" && conn.c !== "failed";
  const bar = Math.max(0, Math.min(100, (level.db + 70) * (100 / 70)));

  return (
    <main style={{ maxWidth: 720, margin: "2rem auto", padding: "0 1rem" }}>
      <h1>Voice interviewer <small style={{ fontWeight: 400, color: "#777" }}>(S4 dev page)</small></h1>
      <p style={{ color: "#555" }}>Use headphones. Start, answer out loud, and talk over the agent to interrupt it.</p>
      <div style={{ display: "flex", gap: 12, alignItems: "center", margin: "1rem 0" }}>
        <button onClick={running ? () => { client.current?.stop(); client.current = null; } : start} style={{ padding: "8px 18px", fontSize: 16 }}>{running ? "Stop" : "Start"}</button>
        <span style={{ color: COLOR[conn.c] }}>● {conn.c}{conn.info ? ` (${conn.info})` : ""}</span>
        <span>agent: <b>{s.agentState}</b></span>
        {s.takenOver && <b style={{ color: "#c22" }}>another tab took over this interview</b>}
        {s.completed && <b>Interview complete.</b>}
      </div>
      <div title="mic level" style={{ height: 8, background: "#ddd", borderRadius: 4 }}>
        <div style={{ height: 8, width: `${bar}%`, borderRadius: 4, background: level.speaking ? "#2a2" : "#999" }} />
      </div>
      <p style={{ color: "#888", fontSize: 12, margin: "4px 0" }} title="Dev diagnostics: how often the agent was paused by your mic, and how often its audio queue ran dry">
        audio debug: paused by mic {stats.holds}× · queue ran dry {stats.drains}× · agent lines {s.transcript.filter((l) => l.role === "agent").length}
      </p>
      {err && <p role="alert" style={{ color: "#c22" }}>{err}</p>}
      {s.error && <p role="alert" style={{ color: "#c22" }}>Server error: {s.error}</p>}
      <p style={{ minHeight: "1.5em", fontSize: 20, margin: "1.5rem 0" }}>{s.liveCaption}</p>
      <ol style={{ listStyle: "none", padding: 0 }}>
        {s.transcript.map((l) => (
          <li key={l.id} style={{ margin: "8px 0", textAlign: l.role === "agent" ? "left" : "right" }}>
            <span style={{ display: "inline-block", padding: "6px 12px", borderRadius: 12, background: l.role === "agent" ? "#e8eefc" : "#e6f4e6" }}>
              {l.text}{l.interrupted ? " —" : ""}
            </span>
          </li>))}
      </ol>
    </main>
  );
}
