"use client";
/** Runs NaturalMotion on every animation frame and writes the pose to CSS variables on `ref`, so React never re-renders at 60 fps.
 *  `read()` supplies the live state (mode, whether the candidate is speaking, the agent's playback loudness). */
import { useEffect, useRef, type RefObject } from "react";
import { NaturalMotion, REST, type MotionInput, type Pose } from "./natural-motion";

export function applyPose(el: HTMLElement | SVGElement, p: Pose): void {
  const s = el.style;
  s.setProperty("--hx", p.hx.toFixed(2)); s.setProperty("--hy", p.hy.toFixed(2)); s.setProperty("--hr", p.hr.toFixed(2));
  s.setProperty("--blink", p.blink.toFixed(3)); s.setProperty("--mouth", p.mouth.toFixed(3)); s.setProperty("--smile", p.smile.toFixed(3));
  s.setProperty("--brow", p.brow.toFixed(3)); s.setProperty("--gx", p.gx.toFixed(2)); s.setProperty("--gy", p.gy.toFixed(2));
}

export function useNaturalMotion(ref: RefObject<HTMLElement | SVGElement | null>, read: () => MotionInput): void {
  const readRef = useRef(read); readRef.current = read;
  useEffect(() => {
    const el = ref.current; if (!el) return;
    const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const m = new NaturalMotion(); let raf = 0;
    const frame = (t: number) => {
      const inp = readRef.current();
      applyPose(el, reduce ? { ...REST, mouth: inp.mode === "speaking" ? Math.min(0.6, inp.agentLevel * 2) : 0 } : m.update(t, inp));
      raf = requestAnimationFrame(frame);
    };
    raf = requestAnimationFrame(frame);
    return () => cancelAnimationFrame(raf);
  }, [ref]);
}
