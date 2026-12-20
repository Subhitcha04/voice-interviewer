"use client";
import { useEffect, useState } from "react";
import { usePathname } from "next/navigation";
import { Sidebar } from "./Sidebar";
import { Icon } from "./Icon";

const KEY = "vi.sidebar.collapsed";
/** App frame for every hiring-team page: sidebar (collapsible on desktop, a drawer on small screens) + content area. */
export function DashboardLayout({ onSignOut, children }: { onSignOut: () => void; children: React.ReactNode }) {
  const path = usePathname();
  const [collapsed, setCollapsed] = useState(false);
  const [open, setOpen] = useState(false);
  useEffect(() => { try { setCollapsed(localStorage.getItem(KEY) === "1"); } catch { /* storage unavailable: stay expanded */ } }, []);
  useEffect(() => { setOpen(false); }, [path]);
  const toggle = () => setCollapsed((c) => { const n = !c; try { localStorage.setItem(KEY, n ? "1" : "0"); } catch { /* ignore */ } return n; });
  return (
    <div className="app">
      <Sidebar path={path} collapsed={collapsed} open={open} onToggleCollapse={toggle} onClose={() => setOpen(false)} onSignOut={onSignOut} />
      <div className="app-main">
        <div className="topbar"><button className="icon-btn" onClick={() => setOpen(true)} aria-label="Open menu"><Icon name="menu" size={22} /></button><b>Voice Interviews</b></div>
        <main className="app-content">{children}</main>
      </div>
    </div>);
}
