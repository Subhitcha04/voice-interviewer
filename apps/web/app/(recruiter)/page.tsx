"use client";
import { useCallback, useEffect, useMemo, useState } from "react";
import { ErrorBox, Loading } from "../../components/Spinner";
import { useRecruiter } from "../../components/RecruiterShell";
import { DashboardHeader } from "../../components/dashboard/DashboardHeader";
import { MetricCard } from "../../components/dashboard/MetricCard";
import { AttentionSection } from "../../components/dashboard/AttentionSection";
import { InterviewPipeline } from "../../components/dashboard/InterviewPipeline";
import { ActivityTimeline } from "../../components/dashboard/ActivityTimeline";
import { ConversationQualityCard } from "../../components/dashboard/ConversationQualityCard";
import { activity, kpis, pending } from "../../lib/product/dashboard";
import type { InterviewDetail, InterviewRow, QualityOverview } from "../../lib/product/api";

const DETAIL_LIMIT = 12;      // newest interviews whose candidate lists feed the activity feed (one request each)

export default function Overview() {
  const { api } = useRecruiter();
  const [rows, setRows] = useState<InterviewRow[] | null>(null);
  const [q, setQ] = useState<QualityOverview | null>(null);
  const [qErr, setQErr] = useState(false);
  const [details, setDetails] = useState<Map<string, InterviewDetail>>(new Map());
  const [err, setErr] = useState("");
  const load = useCallback(() => {
    setErr(""); setQErr(false);
    api.interviews().then(async (a) => {
      setRows(a.interviews);
      const newest = [...a.interviews].sort((x, y) => +new Date(y.created_at) - +new Date(x.created_at)).slice(0, DETAIL_LIMIT);
      const got = await Promise.allSettled(newest.map((r) => api.interview(r.id)));
      setDetails(new Map(got.flatMap((g) => (g.status === "fulfilled" ? [[g.value.id, g.value] as [string, InterviewDetail]] : []))));
    }).catch((e: Error) => setErr(e.message));
    api.quality(7).then(setQ).catch(() => setQErr(true));
  }, [api]);
  useEffect(load, [load]);

  const k = useMemo(() => (rows ? kpis(rows, details) : null), [rows, details]);
  const pend = useMemo(() => (rows ? pending(rows, details) : []), [rows, details]);
  const feed = useMemo(() => (rows ? activity(rows, details, 6) : []), [rows, details]);
  const startedTotal = rows?.reduce((n, r) => n + r.started, 0) ?? 0;

  return (
    <div className="dash">
      <DashboardHeader />
      {err && <ErrorBox message={err} onRetry={load} />}
      {!rows && !err && <Loading />}
      {rows && k && (
        <>
          <div className="kpis">
            <MetricCard icon="layers" tone="teal" value={k.total} label="Total interviews" />
            <MetricCard icon="checkCircle" tone="green" value={k.completed} label="Completed" chip={q?.completion_rate != null ? `${Math.round(q.completion_rate * 100)}% finished` : undefined} />
            <MetricCard icon="clock" tone="amber" value={k.awaiting} label="Awaiting decision" />
            <MetricCard icon="wave" tone="indigo" value={k.inProgress} label="In progress" />
          </div>
          <div className="two a">
            <AttentionSection items={pend} />
            <InterviewPipeline stages={[
              { icon: "file", tone: "teal", count: k.total, label: "Created" },
              { icon: "play", tone: "blue", count: startedTotal, label: "Started" },
              { icon: "checkCircle", tone: "green", count: k.completed, label: "Completed" },
              { icon: "hourglass", tone: "amber", count: k.awaiting, label: "To decide" },
            ]} />
          </div>
          <div className="two b">
            <ActivityTimeline items={feed} />
            {q ? <ConversationQualityCard q={q} /> : qErr ? <ErrorBox message="Conversation quality is unavailable right now." onRetry={load} /> : <Loading />}
          </div>
        </>)}
    </div>);
}
