import { Icon, type IconName } from "./Icon";
export type Tone = "teal" | "green" | "amber" | "indigo" | "blue" | "red";
export function MetricCard({ icon, tone, value, label, chip, note }: { icon: IconName; tone: Tone; value: React.ReactNode; label: string; chip?: string; note?: string }) {
  return (
    <div className="kpi">
      <span className={`ico ${tone}`}><Icon name={icon} size={26} /></span>
      <div className="kpi-body"><div className="kpi-top"><b title={typeof value === "string" ? value : undefined}>{value}</b>{chip && <span className="chip good">{chip}</span>}</div><span className="kpi-label">{label}</span>{note && <small>{note}</small>}</div>
    </div>);
}
