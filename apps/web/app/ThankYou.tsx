"use client";
/** Shown when the interview is over, and on every later visit from this browser. There is no Start button here, by design. */
import { useState } from "react";
import { InterviewerFace } from "../components/InterviewerFace";
import { feedbackSent, markFeedbackSent, MAX_COMMENT, sendFeedback, type FeedbackResult, type FeedbackTarget } from "../lib/realtime/completion";

const MESSAGE: Record<Exclude<FeedbackResult, "sent"> | "sent", string> = {
  sent: "Thank you. Your feedback has been sent.",
  duplicate: "Your feedback was already received. Thank you.",
  rejected: "Please choose a rating from 1 to 5 stars.",
  failed: "We could not reach the server. Please try again in a moment.",
};

export function ThankYou({ sessionId, api, target }: { sessionId: string; api: string; target?: FeedbackTarget }) {
  const [rating, setRating] = useState(0);
  const [comment, setComment] = useState("");
  const [status, setStatus] = useState<FeedbackResult | "sending" | "idle">(
    () => (feedbackSent(window.localStorage, sessionId) ? "sent" : "idle"));
  const finished = status === "sent" || status === "duplicate";

  async function submit() {
    if (!rating) { setStatus("rejected"); return; }
    setStatus("sending");
    const r = await sendFeedback(fetch, api, { sessionId, rating, comment: comment.trim() }, target);
    if (r === "sent" || r === "duplicate") markFeedbackSent(window.localStorage, sessionId);
    setStatus(r);
  }

  return (
    <main className="narrow"><div className="brandbar"><span className="logo" aria-hidden="true" />Voice interviews</div>
      <div className="welcome"><div className="face-mini"><InterviewerFace mode="waiting" size={92} /></div><div><h1 style={{ marginBottom: 4 }}>Thank you. You did it.</h1><p className="muted" style={{ margin: 0 }}>Your interview is complete. A person on the hiring team will review it and be in touch.</p></div></div>

      <div className="card" style={{ margin: "1.5rem 0" }}>
      <h2>How was your interview experience?</h2>
      <fieldset disabled={finished} className="plain">
        <div role="radiogroup" aria-label="Rating" style={{ display: "flex", gap: 6, margin: "8px 0" }}>
          {[1, 2, 3, 4, 5].map((n) => (
            <button key={n} type="button" role="radio" aria-checked={rating === n} aria-label={`${n} star${n > 1 ? "s" : ""}`}
              onClick={() => setRating(n)}
              style={{ fontSize: 30, lineHeight: 1, background: "none", border: "none", cursor: "pointer", color: n <= rating ? "#f5a623" : "#ccc" }}>
              ★
            </button>))}
        </div>
        <label htmlFor="fb" style={{ display: "block", margin: "12px 0 4px" }}>Any feedback for us? (optional)</label>
        <textarea id="fb" value={comment} onChange={(e) => setComment(e.target.value)} maxLength={MAX_COMMENT} rows={5}
          style={{ width: "100%", boxSizing: "border-box", padding: 8, font: "inherit" }} />
        <div style={{ color: "#888", fontSize: 12, textAlign: "right" }}>{comment.length}/{MAX_COMMENT}</div>
        <button type="button" onClick={submit} disabled={status === "sending"} style={{ padding: "8px 18px", fontSize: 16, marginTop: 8 }}>
          {status === "sending" ? "Sending…" : "Send feedback"}
        </button>
      </fieldset>
      </div>

      {status !== "idle" && status !== "sending" && (
        <p role={status === "sent" || status === "duplicate" ? "status" : "alert"}
          style={{ color: status === "sent" || status === "duplicate" ? "#2a7a2a" : "#c22" }}>{MESSAGE[status]}</p>)}
      <p style={{ color: "#777", fontSize: 14 }}>You can now close this window.</p>
    </main>
  );
}
