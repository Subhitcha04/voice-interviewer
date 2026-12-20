"use client";
/** The interviewer. Two renderers behind one component, both driven by the same CSS variables (see lib/motion):
 *    1. PORTRAIT mode, used automatically when public/interviewer/portrait.jpg exists (a real photo you are licensed to use):
 *       the photo is moved as a head, eyelids are drawn over the eyes for blinks, and a mouth overlay opens with the audio.
 *    2. Otherwise the built-in illustrated face (original SVG, no asset needed).
 *  The component never decides when to blink/nod/speak; useNaturalMotion writes --hx --hy --hr --blink --mouth --smile --brow --gx --gy
 *  onto the element `rigRef` points at. With no motion hook (the small avatars on the welcome pages) it just sits still. */
import { forwardRef, useEffect, useState } from "react";
import type { FaceMode } from "../lib/motion/natural-motion";
export type { FaceMode } from "../lib/motion/natural-motion";

interface Box { x: number; y: number; w: number; h: number }
interface PortraitCfg { eyeL: Box; eyeR: Box; mouth: Box; skin: string; pivot: { x: number; y: number } }
/** Percentages of the square portrait. Edit public/interviewer/portrait.json to fit your photo (see the README next to it). */
const DEFAULT_CFG: PortraitCfg = { eyeL: { x: 36, y: 38, w: 11, h: 5.5 }, eyeR: { x: 53, y: 38, w: 11, h: 5.5 }, mouth: { x: 50, y: 63, w: 15, h: 7 }, skin: "#d4a283", pivot: { x: 50, y: 92 } };

function usePortrait(): { url: string; cfg: PortraitCfg } | null {
  const [p, setP] = useState<{ url: string; cfg: PortraitCfg } | null>(null);
  useEffect(() => {
    let dead = false;
    const img = new Image();
    img.onload = async () => {
      let cfg = DEFAULT_CFG;
      try { const r = await fetch("/interviewer/portrait.json"); if (r.ok) cfg = { ...DEFAULT_CFG, ...(await r.json()) }; } catch { /* defaults */ }
      if (!dead) setP({ url: "/interviewer/portrait.jpg", cfg });
    };
    img.onerror = () => { /* no portrait supplied: keep the illustrated face */ };
    img.src = "/interviewer/portrait.jpg";
    return () => { dead = true; };
  }, []);
  return p;
}

const box = (b: Box, centred = true): React.CSSProperties => ({ left: `${b.x}%`, top: `${b.y}%`, width: `${b.w}%`, height: `${b.h}%`, transform: centred ? "translate(-50%,-50%)" : undefined });

export const InterviewerFace = forwardRef<HTMLDivElement, { mode: FaceMode; size?: number }>(function InterviewerFace({ mode, size = 300 }, rigRef) {
  const portrait = usePortrait();
  return (
    <div ref={rigRef} className={`face-rig mode-${mode}`} style={{ width: size, height: size }} role="img" aria-label="Your AI interviewer">
      {portrait ? (
        <div className="portrait-clip">
          <div className="portrait-head" style={{ backgroundImage: `url(${portrait.url})`, transformOrigin: `${portrait.cfg.pivot.x}% ${portrait.cfg.pivot.y}%` }}>
            <span className="lid" style={{ ...box(portrait.cfg.eyeL), background: portrait.cfg.skin }} />
            <span className="lid" style={{ ...box(portrait.cfg.eyeR), background: portrait.cfg.skin }} />
            <span className="pmouth" style={box(portrait.cfg.mouth)} />
          </div>
        </div>
      ) : <VectorFace size={size} />}
    </div>
  );
});

function VectorFace({ size }: { size: number }) {
  const eye = (cx: number) => (
    <g className="eye"><ellipse cx={cx} cy="189" rx="11" ry="8" fill="#fff" />
      <g className="gaze"><circle cx={cx} cy="189" r="6" fill="#5b4636" /><circle cx={cx} cy="189" r="3" fill="#1f1712" /><circle cx={cx + 2} cy="187" r="1.6" fill="#fff" /></g></g>
  );
  return (
    <svg className="face" width={size} height={size} viewBox="4 24 352 352" aria-hidden="true">
      <defs>
        <linearGradient id="fbg" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stopColor="#dcefe9" /><stop offset="1" stopColor="#e8eefa" /></linearGradient>
        <linearGradient id="fblazer" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor="#4a6f80" /><stop offset="1" stopColor="#35566a" /></linearGradient>
        <clipPath id="fclip"><circle cx="180" cy="200" r="176" /></clipPath>
      </defs>
      <circle cx="180" cy="200" r="176" fill="url(#fbg)" />
      <g clipPath="url(#fclip)">
        <g className="body">
          <path d="M20 420 C20 340 96 304 180 304 C264 304 340 340 340 420 Z" fill="url(#fblazer)" />
          <path d="M148 304 L180 356 L212 304 Z" fill="#f8f5ef" />
          <path d="M148 304 L132 322 L166 372 L180 356 Z M212 304 L228 322 L194 372 L180 356 Z" fill="#2c4a5c" />
        </g>
        <g className="head">
          <path d="M104 170 C92 236 100 282 128 296 L146 232 Z M256 170 C268 236 260 282 232 296 L214 232 Z" fill="#4a3426" />
          <rect x="158" y="236" width="44" height="76" rx="20" fill="#e2b48e" />
          <ellipse cx="118" cy="196" rx="12" ry="19" fill="#eec19b" /><ellipse cx="242" cy="196" rx="12" ry="19" fill="#eec19b" />
          <ellipse cx="180" cy="190" rx="64" ry="78" fill="#f3cca8" />
          <path d="M112 176 C108 112 148 90 184 90 C224 90 254 112 248 176 C238 142 214 124 186 124 C150 124 124 142 112 176 Z" fill="#4a3426" />
          <g className="brows" fill="none" stroke="#3a2a20" strokeWidth="4.5" strokeLinecap="round"><path d="M142 162 Q157 153 173 160" /><path d="M187 160 Q203 153 218 162" /></g>
          {eye(158)}{eye(202)}
          <path d="M180 194 Q175 213 183 217" fill="none" stroke="rgba(160,110,80,.55)" strokeWidth="2.6" strokeLinecap="round" />
          <circle cx="140" cy="216" r="11" fill="#f2a79a" opacity=".32" /><circle cx="220" cy="216" r="11" fill="#f2a79a" opacity=".32" />
          <path className="smile" d="M158 236 Q180 254 202 236" fill="none" stroke="#b2564a" strokeWidth="4.2" strokeLinecap="round" />
          <g className="talk"><ellipse cx="180" cy="241" rx="14" ry="9" fill="#8f3b3b" /><ellipse cx="180" cy="247" rx="8" ry="3.4" fill="#d9777a" /></g>
        </g>
      </g>
    </svg>
  );
}
