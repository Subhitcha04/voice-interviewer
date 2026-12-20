/** Server events are applied strictly in order: seq == last+1. Duplicates are ignored; a gap means reconnect-and-resume. */
export type SeqVerdict = "apply" | "ignore" | "gap";

export class SeqBuffer {
  constructor(public last = 0) {}
  offer(seq: number): SeqVerdict {
    if (seq <= this.last) return "ignore";
    if (seq !== this.last + 1) return "gap";
    this.last = seq;
    return "apply";
  }
}

/** Admit a batch of events in order: returns those to apply, and whether a gap stopped the batch (caller must reconnect). */
export function admit<T extends { seq: number }>(buf: SeqBuffer, events: T[]): { accepted: T[]; gap: boolean } {
  const accepted: T[] = [];
  for (const e of events) {
    const v = buf.offer(e.seq);
    if (v === "gap") return { accepted, gap: true };
    if (v === "apply") accepted.push(e);
  }
  return { accepted, gap: false };
}
