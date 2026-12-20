export function Loading({ text = "Loading…" }: { text?: string }) { return <p className="muted" role="status">{text}</p>; }
export function ErrorBox({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (<div className="alert bad" role="alert">{message}{onRetry && <> <button className="btn small" onClick={onRetry}>Try again</button></>}</div>);
}
