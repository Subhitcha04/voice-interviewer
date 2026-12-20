/** Reconnect policy from docs/PROTOCOL.md. A fresh ticket is fetched for EVERY connect, so 4002 is a plain retry. */
export const MAX_ATTEMPTS = 12;
const BASE_MS = 500, CAP_MS = 8000, JITTER = 0.2;

export function backoffMs(attempt: number, rand: () => number = Math.random): number {
  const base = Math.min(CAP_MS, BASE_MS * 2 ** attempt);
  return base * (1 - JITTER + 2 * JITTER * rand());
}

export type CloseAction = "done" | "stop" | "retry";

export function closeAction(code: number, takenOver: boolean): CloseAction {
  if (code === 1000) return "done";
  if (code === 4001) return takenOver ? "stop" : "retry";
  if (code === 4400 || code === 4503) return "stop";
  return "retry";
}
