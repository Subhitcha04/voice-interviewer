"use client";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { ErrorBox, Loading } from "../../../components/Spinner";
import { useRecruiter } from "../../../components/RecruiterShell";
import { DashboardHeader } from "../../../components/dashboard/DashboardHeader";
import { ago } from "../../../lib/product/format";
import type { InterviewRow } from "../../../lib/product/api";

export default function Interviews() {
  const { api } = useRecruiter();
  const [rows, setRows] = useState<InterviewRow[] | null>(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => { setErr(""); api.interviews().then((a) => setRows(a.interviews)).catch((e: Error) => setErr(e.message)); }, [api]);
  useEffect(load, [load]);
  return (
    <div className="dash">
      <DashboardHeader title="Interviews" subtitle="Every interview you have created, newest first." hello={false} />
      {err && <ErrorBox message={err} onRetry={load} />}
      {!rows && !err && <Loading />}
      {rows && <div className="panel">{rows.length === 0 ? <p className="muted">No interviews yet. <Link href="/new">Create your first one</Link> and share the link with candidates.</p> : (
        <div className="table-scroll"><table>
          <thead><tr><th>Role</th><th>Created</th><th>Started</th><th>Completed</th><th>To decide</th><th>Link</th></tr></thead>
          <tbody>{rows.map((r) => (
            <tr key={r.id}>
              <td><Link href={`/interviews/${r.id}`}><b>{r.title}</b></Link><br /><small>{r.duration_min ?? "?"} min</small></td>
              <td>{ago(r.created_at)}</td><td>{r.started}</td><td>{r.completed}</td>
              <td>{r.undecided > 0 ? <span className="badge warn">{r.undecided}</span> : "–"}</td>
              <td>{r.accepting ? <span className="badge good">Open</span> : <span className="badge">Closed</span>}</td>
            </tr>))}</tbody>
        </table></div>)}</div>}
    </div>);
}
