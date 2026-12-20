"use client";
/** Before the interview: ask for the microphone, show that it is hearing the candidate, and only then offer "Begin". The stream is
 *  released before the interview starts (VoiceClient opens its own), so nothing stays hot in the background. */
import { useEffect, useRef, useState } from "react";

type Phase = "asking" | "ok" | "denied" | "missing" | "error";

/** A short, soft two-note chime so the candidate can confirm they can HEAR before the interview starts. */
async function playChime(): Promise<void> {
  const ctx = new AudioContext();
  await ctx.resume();
  const now = ctx.currentTime;
  [[523.25, 0], [659.25, 0.28]].forEach(([f, at]) => {
    const o = ctx.createOscillator(), g = ctx.createGain();
    o.type = "sine"; o.frequency.value = f;
    g.gain.setValueAtTime(0.0001, now + at); g.gain.exponentialRampToValueAtTime(0.18, now + at + 0.05); g.gain.exponentialRampToValueAtTime(0.0001, now + at + 0.7);
    o.connect(g).connect(ctx.destination); o.start(now + at); o.stop(now + at + 0.75);
  });
  setTimeout(() => { ctx.close().catch(() => { /* already closed */ }); }, 1400);
}

export function MicCheck({ onReady, onBack }: { onReady: () => void; onBack?: () => void }) {
  const [phase, setPhase] = useState<Phase>("asking");
  const [level, setLevel] = useState(0);
  const [heard, setHeard] = useState(false);
  const stop = useRef<() => void>(() => {});

  async function ask() {
    setPhase("asking"); setHeard(false);
    stop.current();
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 } });
      const ctx = new AudioContext(); const an = ctx.createAnalyser(); an.fftSize = 512;
      ctx.createMediaStreamSource(stream).connect(an);
      const buf = new Uint8Array(an.fftSize); let raf = 0, alive = true, peak = 0;
      const tick = () => {
        if (!alive) return;
        an.getByteTimeDomainData(buf);
        let sum = 0; for (const v of buf) { const x = (v - 128) / 128; sum += x * x; }
        const rms = Math.sqrt(sum / buf.length); const pct = Math.min(100, Math.round(rms * 400));
        peak = Math.max(peak, pct); setLevel(pct); if (peak > 12) setHeard(true);
        raf = requestAnimationFrame(tick);
      };
      tick();
      let released = false;
      stop.current = () => { if (released) return; released = true; alive = false; cancelAnimationFrame(raf); stream.getTracks().forEach((t) => t.stop()); ctx.close().catch(() => { /* already closed */ }); };
      setPhase("ok");
    } catch (e) {
      const n = e instanceof DOMException ? e.name : "";
      setPhase(n === "NotAllowedError" || n === "SecurityError" ? "denied" : n === "NotFoundError" ? "missing" : "error");
    }
  }
  useEffect(() => { void ask(); return () => stop.current(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, []);

  return (
    <div className="card stack">
      <h2>Let&apos;s make sure we can hear each other</h2>
      <p className="reassure">This takes ten seconds. Nothing is recorded yet.</p>
      <ul className="cal-list muted">
        <li><b>Headphones help a lot.</b> Without them the interviewer&apos;s voice can leak into your microphone and the conversation may stutter.</li>
        <li>Find a quiet spot and speak naturally. You can interrupt the interviewer at any time.</li>
      </ul>
      <div className="row"><button className="btn small" type="button" onClick={() => void playChime()}>Play a test sound</button><small className="muted">Didn&apos;t hear it? Turn your volume up or check your output device.</small></div>
      {phase === "asking" && <p role="status">Waiting for permission… choose “Allow” in your browser.</p>}
      {phase === "denied" && <p className="alert bad" role="alert">Microphone access is blocked. Click the lock or camera icon in the address bar, allow the microphone, then press “Try again”.</p>}
      {phase === "missing" && <p className="alert bad" role="alert">No microphone was found. Plug one in or pick one in your system settings, then press “Try again”.</p>}
      {phase === "error" && <p className="alert bad" role="alert">Could not start the microphone. Close other apps that may be using it, then press “Try again”.</p>}
      {phase === "ok" && (<>
        <p>Say something, like “testing, one two three”.</p>
        <div style={{ height: 10, background: "#e3e6eb", borderRadius: 5, overflow: "hidden" }} role="meter" aria-valuemin={0} aria-valuemax={100} aria-valuenow={level} aria-label="Microphone level">
          <div style={{ width: `${level}%`, height: "100%", background: heard ? "#17803d" : "#9aa3b2", transition: "width .08s linear" }} />
        </div>
        <p className={heard ? "alert good" : "muted"} role="status">{heard ? "We can hear you." : "We haven't heard anything yet."}</p>
      </>)}
      <div className="row">
        {onBack && <button className="btn" onClick={() => { stop.current(); onBack(); }}>Back</button>}
        {phase !== "ok" && phase !== "asking" && <button className="btn" onClick={() => void ask()}>Try again</button>}
        <button className="btn primary" disabled={phase !== "ok" || !heard} onClick={() => { stop.current(); onReady(); }}>Begin interview</button>
      </div>
    </div>
  );
}
