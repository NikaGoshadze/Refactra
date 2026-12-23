"use client";

import { ArrowRightIcon, HistoryIcon } from "@primer/octicons-react";
import Link from "next/link";
import { useState } from "react";
import { RichText } from "@/components/rich-text";
import { MOVING, STAGE_LABELS, STAGE_TONE, ago, rememberRuns, type RunSummary } from "@/components/run-history";
import { request } from "@/lib/api";
import { cached, remember } from "@/lib/cache";
import { useLiveRuns } from "@/lib/live-runs";

type Usage = {
  runs_today: number; daily_run_limit: number; month_cost_usd: string; monthly_limit_usd: string;
  day_resets_at?: string; month_resets_at?: string;
};

/** When the limits reset, in the viewer's own time: the daily limit follows UTC midnight, which is
 * not midnight for most people. */
function resetNote(usage: Usage) {
  if (!usage.day_resets_at || !usage.month_resets_at) return null;
  const time = new Date(usage.day_resets_at).toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  const date = new Date(usage.month_resets_at).toLocaleDateString(undefined, { day: "numeric", month: "short" });
  return `Runs reset daily at ${time} your time. The monthly allowance renews on ${date}.`;
}

function Meter({ label, used, limit, text }: { label: string; used: number; limit: number; text: string }) {
  const share = limit > 0 ? Math.min(1, used / limit) : 0;
  return <div className="meter">
    <div className="meter-row"><span>{label}</span><span className="meter-value">{text}</span></div>
    <div className={`meter-track${share >= 0.8 ? " meter-high" : ""}`} role="meter" aria-label={label}
      aria-valuemin={0} aria-valuemax={limit} aria-valuenow={used}>
      <span style={{ width: `${share * 100}%` }} />
    </div>
  </div>;
}

export function WorkspaceAllowance({ usage }: { usage: Usage }) {
  const reset = resetNote(usage);

  return <section className="side-card appear" aria-labelledby="usage-title">
    <h2 id="usage-title">Your allowance</h2>
    <Meter label="Runs today" used={usage.runs_today} limit={usage.daily_run_limit}
      text={`${usage.runs_today} of ${usage.daily_run_limit}`} />
    <Meter label="Spent this month" used={Number(usage.month_cost_usd)} limit={Number(usage.monthly_limit_usd)}
      text={`$${usage.month_cost_usd} of $${usage.monthly_limit_usd}`} />
    <p className="meter-note">
      <span>Failed runs count toward the daily limit.</span>{reset && <> {reset}</>}
    </p>
  </section>;
}

/** Recent runs and the remaining allowance, beside the workspace. Both are informational and stay current. */
export function WorkspaceSidebar({ userId }: { userId: number }) {
  const [runs, setRuns] = useState<RunSummary[] | null>(() => cached<RunSummary[]>(`recent:${userId}`) ?? null);
  const [usage, setUsage] = useState<Usage | null>(() => cached<Usage>(`usage:${userId}`) ?? null);
  const [usageFailed, setUsageFailed] = useState(false);
  const [loaded, setLoaded] = useState(false); // A remembered list shows at once but is still due a fresh copy.

  useLiveRuns(!loaded ? "due" : runs?.some((run) => MOVING.includes(run.stage)) ? "moving" : "still", async (signal) => {
    const either = AbortSignal.any([signal, AbortSignal.timeout(15000)]);
    const spent = request<Usage>("usage", { signal: either })
      .then((value) => { if (!signal.aborted) setUsage(remember(`usage:${userId}`, value)); })
      .catch(() => { if (!signal.aborted) setUsageFailed(true); }); // Submissions still enforce the limits.
    // Wait for both: new runs can restart the checks, which cancels a request still on its way.
    const [page] = await Promise.all([request<{ runs: RunSummary[] }>("runs?limit=3", { signal: either }), spent]);
    if (signal.aborted) return;
    setRuns(remember(`recent:${userId}`, rememberRuns(userId, page.runs)));
    setLoaded(true);
  });

  return (
    <aside className="workspace-sidebar">
      <section className="side-card" aria-labelledby="recent-title">
        <div className="side-heading">
          <h2 id="recent-title"><HistoryIcon size={16} aria-hidden="true" />Recent runs</h2>
          <Link href="/history">View all<ArrowRightIcon size={12} aria-hidden="true" /></Link>
        </div>
        {runs === null ? <div className="skeleton-list" aria-hidden="true"><span /><span /><span /></div>
          : runs.length === 0 ? <p className="side-empty">No runs yet. Your first one will appear here.</p>
          : <ul className="recent-runs">
            {runs.map((run) => <li key={run.run_id}>
              <Link href={`/runs/${run.run_id}`}>
                <span className="recent-task">{run.title ?? <RichText text={run.task_summary} />}</span>
                <span className="recent-meta">
                  <span className={`label ${STAGE_TONE[run.stage] ?? ""}`}>{STAGE_LABELS[run.stage]}</span>
                  <span>{run.repository_full_name?.split("/")[1] ?? "Repository"} · {ago(run.last_activity_at)}</span>
                </span>
              </Link>
            </li>)}
          </ul>}
      </section>
      {!usage && !usageFailed && <div className="side-card" aria-hidden="true">
        <div className="skeleton-list skeleton-meters"><span /><span /><span /></div>
      </div>}
      {usage && <WorkspaceAllowance usage={usage} />}
    </aside>
  );
}
