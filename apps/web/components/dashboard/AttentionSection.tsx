import Link from "next/link";
import { Icon } from "./Icon";
import { ago } from "../../lib/product/format";
import { plural, type PendingItem } from "../../lib/product/dashboard";

export function PendingInterviewItem({ item }: { item: PendingItem }) {
  return (
    <li className="pending-item">
      <span className="ico teal sm"><Icon name="layers" size={22} /></span>
      <div className="pi-text"><b title={item.title}>{item.title}</b>
        <small>{item.completedAtMs != null ? `Completed ${ago(new Date(item.completedAtMs).toISOString())}` : "Awaiting your decision"} · {plural(item.count, "candidate")}</small></div>
      <Link href={item.href} className="review-btn" aria-label={`Review ${item.title}`}>Review <Icon name="arrowRight" size={16} /></Link>
    </li>);
}
export function AttentionSection({ items }: { items: PendingItem[] }) {
  const total = items.reduce((n, i) => n + i.count, 0);
  return (
    <section className="panel attention" aria-labelledby="att-h">
      <div className="panel-head"><span className="att-ico"><Icon name="clock" size={26} /></span>
        <div className="grow"><h2 id="att-h">Needs your attention</h2><p>Completed interviews waiting for your decision.</p></div>
        {total > 0 && <span className="chip warn">{total} pending</span>}</div>
      {items.length === 0
        ? <div className="empty"><span className="ico green"><Icon name="checkCircle" size={26} /></span><b>You&apos;re all caught up</b><small>No completed interviews are waiting for a decision.</small></div>
        : <ul className="pending-list">{items.map((i) => <PendingInterviewItem key={i.id} item={i} />)}</ul>}
    </section>);
}
