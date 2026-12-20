import { Icon, type IconName } from "./Icon";
export interface Stage { icon: IconName; tone: "teal" | "blue" | "green" | "amber"; count: number; label: string }
export function InterviewPipeline({ stages }: { stages: Stage[] }) {
  return (
    <section className="panel" aria-labelledby="pipe-h">
      <h2 id="pipe-h">Interview pipeline</h2><p className="panel-sub">Candidate progress across all interviews.</p>
      <ol className="pipeline">{stages.map((s, i) => (
        <li key={s.label} className="stage-wrap">
          <div className={`stage-tile ${s.tone}`}><Icon name={s.icon} size={24} /><b>{s.count}</b><span>{s.label}</span></div>
          {i < stages.length - 1 && <Icon name="arrowRight" size={18} className="stage-arrow" />}
        </li>))}</ol>
    </section>);
}
