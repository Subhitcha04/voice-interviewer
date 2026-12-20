import { Icon, type IconName } from "./Icon";
import type { QualityOverview } from "../../lib/product/api";
const sec = (v: number | null | undefined) => (v == null ? "–" : `${(v / 1000).toFixed(2)} s`);
export function ConversationQualityCard({ q }: { q: QualityOverview }) {
  const m: { icon: IconName; tone: string; value: string; label: string }[] = [
    { icon: "zap", tone: "teal", value: sec(q.response_latency_ms.p50), label: `Typical response time (p50, ${q.response_latency_ms.turns} turns)` },
    { icon: "hourglass", tone: "green", value: sec(q.response_latency_ms.p95), label: "Slowest 5% (p95)" },
    { icon: "target", tone: "teal", value: q.completion_rate == null ? "–" : `${Math.round(q.completion_rate * 100)}%`, label: "Candidates who finished" },
    { icon: "unlink", tone: "red", value: String(q.disconnects), label: `Disconnects (${q.resumes} resumed)` },
  ];
  return (
    <section className="panel" aria-labelledby="q-h">
      <h2 id="q-h">Conversation quality <span className="dot-sep">·</span> <span className="thin">Last {q.window_days} days</span></h2><p className="panel-sub">Interview experience and system performance.</p>
      <div className="qgrid">{m.map((x) => (
        <div className="qcard" key={x.label}><span className={`ico ${x.tone} sm`}><Icon name={x.icon} size={22} /></span><div><b>{x.value}</b><span>{x.label}</span></div></div>))}</div>
    </section>);
}
