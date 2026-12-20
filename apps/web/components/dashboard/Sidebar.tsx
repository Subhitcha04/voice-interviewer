"use client";
import Link from "next/link";
import { Icon, type IconName } from "./Icon";

const NAV: { href: string; label: string; icon: IconName; match: (p: string) => boolean }[] = [
  { href: "/", label: "Overview", icon: "home", match: (p) => p === "/" },
  { href: "/interviews", label: "Interviews", icon: "layers", match: (p) => p === "/interviews" || p.startsWith("/interviews/") || p.startsWith("/report/") },
  { href: "/analytics", label: "Analytics", icon: "chart", match: (p) => p.startsWith("/analytics") },
];

export function Sidebar({ path, collapsed, open, onToggleCollapse, onClose, onSignOut }: {
  path: string; collapsed: boolean; open: boolean; onToggleCollapse: () => void; onClose: () => void; onSignOut: () => void;
}) {
  const item = (href: string, label: string, icon: IconName, active: boolean) => (
    <Link key={href} href={href} className={`side-link${active ? " active" : ""}`} aria-current={active ? "page" : undefined} title={collapsed ? label : undefined} onClick={onClose}>
      <Icon name={icon} size={20} /><span className="side-label">{label}</span>
    </Link>);
  return (
    <>
      <div className={`side-backdrop${open ? " show" : ""}`} onClick={onClose} aria-hidden="true" />
      <aside className={`sidebar${collapsed ? " collapsed" : ""}${open ? " open" : ""}`} aria-label="Main navigation">
        <div className="side-brand"><span className="side-logo"><Icon name="wave" size={20} /></span><span className="side-label">Voice Interviews</span>
          <button className="side-collapse" onClick={onToggleCollapse} aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"} title={collapsed ? "Expand" : "Collapse"}><Icon name="panel" size={18} /></button>
          <button className="side-close" onClick={onClose} aria-label="Close menu"><Icon name="x" size={20} /></button>
        </div>
        <nav className="side-nav">{NAV.map((n) => item(n.href, n.label, n.icon, n.match(path)))}
          <div className="side-sep" role="separator" />
          {item("/new", "New interview", "plusCircle", path === "/new")}
        </nav>
        <div className="side-bottom">
          <div className="side-profile"><span className="avatar">R</span><span className="side-label"><b>Hiring team</b><small>Recruiter</small></span></div>
          <button className="side-link side-out" onClick={onSignOut} title={collapsed ? "Sign out" : undefined}><Icon name="logOut" size={20} /><span className="side-label">Sign out</span></button>
        </div>
      </aside>
    </>);
}
