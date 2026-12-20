import { NewInterviewButton } from "./NewInterviewButton";
import { greeting } from "../../lib/product/dashboard";
export function DashboardHeader({ title = "Overview", subtitle = "Your AI voice interview activity at a glance.", hello = true, now = new Date() }: { title?: string; subtitle?: string; hello?: boolean; now?: Date }) {
  return (
    <header className="dash-head">
      <div>{hello && <p className="hello">{greeting(now.getHours())} <span aria-hidden="true">👋</span></p>}<h1>{title}</h1><p className="sub">{subtitle}</p></div>
      <NewInterviewButton />
    </header>);
}
