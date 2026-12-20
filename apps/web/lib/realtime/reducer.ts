/** Pure state for the live page, driven by server messages. Mirrors the server, never overrides it:
 *  the transcript is rebuilt from persisted `event`s (captions are droppable, so they only feed `liveCaption`). */
import { SeqBuffer } from "./seq-buffer";

export interface WireEvent { session_id: string; seq: number; type: string; payload: Record<string, any>; generation_epoch: number }
export type ServerMsg =
  | { type: "ready"; session_id: string; lease_epoch: number; resumed: boolean; sample_rate: number; duration_s?: number; time_used_ms?: number }
  | { type: "replay"; events: WireEvent[] }
  | { type: "event"; event: WireEvent }
  | { type: "caption"; role: "agent" | "candidate"; text: string; seq: number }
  /** Synthesised by the browser client (never sent by the server): the first audible sample of an agent utterance. */
  | { type: "playback_started" }
  | { type: "agent_state"; state: AgentState }
  | { type: "playback_flush"; generation_epoch: number }
  | { type: "heartbeat_ack"; client_ts: number; server_ts: number }
  | { type: "session_taken_over" }
  | { type: "session_completed"; reason: string }
  | { type: "error"; code: string; message: string };

export type AgentState = "speaking" | "listening" | "paused" | "completed" | "idle";
export interface Line { id: string; role: "agent" | "candidate"; text: string; interrupted?: boolean }
export interface State {
  agentState: AgentState; lastSeq: number; transcript: Line[]; liveCaption: string;
  /** Agent lines whose audio has not started yet. Shown only when it does, so the text never runs ahead of the voice. */
  pending: Line[]; pendingCaption: string;
  gap: boolean; takenOver: boolean; completed: boolean; ready: boolean; error: string | null;
  /** From the server's `ready`: the interview budget and how much of it was already used (a resume starts part-way). */
  durationS: number; timeUsedMs: number; resumed: boolean;
}

export const initialState = (lastSeq = 0): State => ({
  agentState: "idle", lastSeq, transcript: [], liveCaption: "", pending: [], pendingCaption: "", gap: false, takenOver: false, completed: false, ready: false, error: null, durationS: 0, timeUsedMs: 0, resumed: false,
});

/** `live` = delivered as it happened (hold the agent line until its audio plays); false = history from a replay
 *  (already heard, show at once). */
function applyEvent(s: State, e: WireEvent, live = true): State {
  const v = new SeqBuffer(s.lastSeq).offer(e.seq);
  if (v === "ignore") return s;
  if (v === "gap") return { ...s, gap: true };
  let { transcript, pending } = s;
  const uid = String(e.payload.utterance_id);
  if (e.type === "AI_RESPONSE_STARTED") {
    const line: Line = { id: String(e.payload.utterance_id ?? e.seq), role: "agent", text: String(e.payload.text ?? "") };
    if (live) pending = [...pending, line]; else transcript = [...transcript, line];
  } else if (e.type === "TRANSCRIPT_FINAL" && e.payload.text) {
    transcript = [...transcript, { id: `c${e.seq}`, role: "candidate", text: String(e.payload.text) }];
  } else if (e.type === "INTERRUPTED") {
    const waiting = pending.find((l) => l.id === uid);
    if (waiting) {                       // cut off before (or just as) it played: show only what was heard
      pending = pending.filter((l) => l !== waiting);
      transcript = [...transcript, { ...waiting, text: String(e.payload.spoken_text ?? ""), interrupted: true }];
    } else {
      transcript = transcript.map((l) => l.id === uid ? { ...l, text: String(e.payload.spoken_text ?? l.text), interrupted: true } : l);
    }
  } else if (e.type === "AI_RESPONSE_COMPLETED") {
    const waiting = pending.find((l) => l.id === uid);
    if (waiting) {                       // never lose a line if the playback signal was missed
      pending = pending.filter((l) => l !== waiting);
      transcript = [...transcript, waiting];
    }
  }
  return { ...s, lastSeq: e.seq, transcript, pending, gap: false };
}

/** The first audible sample of an agent utterance: reveal its line and caption together with the voice. */
function revealNext(s: State): State {
  const [next, ...rest] = s.pending;
  if (!next) return s;
  return { ...s, transcript: [...s.transcript, next], pending: rest, liveCaption: s.pendingCaption || next.text, pendingCaption: "" };
}

export function reduce(s: State, m: ServerMsg): State {
  switch (m.type) {
    case "ready": return { ...s, ready: true, error: null, resumed: m.resumed, durationS: m.duration_s ?? s.durationS, timeUsedMs: m.time_used_ms ?? s.timeUsedMs };
    case "replay": return m.events.reduce((acc, e) => applyEvent(acc, e, false), s);
    case "event": return applyEvent(s, m.event);
    case "caption": return m.role === "agent" ? { ...s, pendingCaption: m.text } : { ...s, liveCaption: m.text };
    case "playback_started": return revealNext(s);
    case "agent_state": return { ...s, agentState: m.state };
    case "session_taken_over": return { ...s, takenOver: true };
    case "session_completed": return { ...s, transcript: [...s.transcript, ...s.pending], pending: [], completed: true, agentState: "completed" };
    case "error": return { ...s, error: m.code };
    default: return s;
  }
}
