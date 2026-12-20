import Link from "next/link";
import { Icon, type IconName } from "./Icon";
import { ago } from "../../lib/product/format";
import type { ActivityItem, ActivityKind } from "../../lib/product/dashboard";
const ICON: Record<ActivityKind, { icon: IconName; tone: string }> = { completed: { icon: "check", tone: "green" }, started: { icon: "play", tone: "blue" }, created: { icon: "plus", tone: "teal" }, failed: { icon: "alert", tone: "red" } };
export function ActivityTimeline({ items, viewAllHref = "/interviews" }: { items: ActivityItem[]; viewAllHref?: string }) {
  return (
    <section className="panel" aria-labelledby="act-h">
      <div className="panel-head"><div className="grow"><h2 id="act-h">Recent activity</h2><p>Latest updates from your interviews.</p></div>
        <Link href={viewAllHref} className="link-arrow">View all <Icon name="arrowRight" size={16} /></Link></div>
      {items.length === 0 ? <p className="muted">Nothing has happened yet. Activity appears here once candidates open your interview link.</p> : (
        <ol className="timeline">{items.map((a) => (
          <li key={a.id}><span className={`ico ${ICON[a.kind].tone} xs`}><Icon name={ICON[a.kind].icon} size={18} /></span>
            <div><Link href={a.href}><b>{a.label}</b></Link><small title={a.role}>{a.role} · {ago(new Date(a.atMs).toISOString())}</small></div></li>))}</ol>)}
    </section>);
}
