"use client";
import { useCallback, useEffect, useState } from "react";
import { ErrorBox, Loading } from "../../../components/Spinner";
import { useRecruiter } from "../../../components/RecruiterShell";
import { DashboardHeader } from "../../../components/dashboard/DashboardHeader";
import { ConversationQualityCard } from "../../../components/dashboard/ConversationQualityCard";
import { MetricCard } from "../../../components/dashboard/MetricCard";
import type { QualityOverview } from "../../../lib/product/api";

export default function Analytics() {
  const { api } = useRecruiter();
  const [days, setDays] = useState(7);
  const [q, setQ] = useState<QualityOverview | null>(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => { setErr(""); setQ(null); api.quality(days).then(setQ).catch((e: Error) => setErr(e.message)); }, [api, days]);
  useEffect(load, [load]);
  return (
    <div className="dash">
      <DashboardHeader title="Analytics" subtitle="How the interviews themselves are going." hello={false} />
      <div className="row" role="group" aria-label="Time window">{[7, 30, 90].map((d) => <button key={d} className={`btn small${d === days ? " primary" : ""}`} onClick={() => setDays(d)}>Last {d} days</button>)}</div>
      {err && <ErrorBox message={err} onRetry={load} />}
      {!q && !err && <Loading />}
      {q && (<>
        <ConversationQualityCard q={q} />
        <div className="kpis">
          <MetricCard icon="wave" tone="indigo" value={q.interruptions} label="Times a candidate talked over the interviewer" />
          <MetricCard icon="star" tone="amber" value={q.candidate_rating.avg == null ? "–" : `${q.candidate_rating.avg} / 5`} label={`Candidate rating (${q.candidate_rating.n})`} />
          <MetricCard icon="alert" tone="red" value={q.llm_failures} label="Evaluations that failed" />
        </div></>)}
    </div>);
}
