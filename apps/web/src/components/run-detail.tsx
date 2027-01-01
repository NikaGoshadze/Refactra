"use client";

import { useEffect, useEffectEvent, useState } from "react";
import Link from "next/link";
import { RichText } from "@/components/rich-text";
import { RunTitle } from "@/components/run-title";
import { IdChip } from "@/components/working";
import { MOVING, STAGE_LABELS, STAGE_TONE, formatDate, knownRun, type RunSummary, type Stage } from "@/components/run-history";
import { SavedPlanPanel } from "@/components/saved-plan-panel";
import { useSession } from "@/components/site-shell";
import { ApiError, accessNotice, isSignedOut, request } from "@/lib/api";
import { useLiveRuns } from "@/lib/live-runs";
import { similarTaskLink } from "@/lib/similar-task";

export type PlanUpdate = { at: string; revision: number; notes: string; answers: { question: string; answer: string }[] };
export type Detail = {
  summary: RunSummary; task_text: string; plan_updates?: PlanUpdate[];
  // Taken from a list this tab already loaded, to show while the run itself loads.
  partial?: boolean;
};

/** A run's summary, task and requested plan updates, kept current while the run moves and after each change here. */
function useRunDetail(runId: string, { known, keepTrying = false }: { known?: RunSummary; keepTrying?: boolean }) {
  const [detail, setDetail] = useState<Detail | null>(
    known ? { summary: known, task_text: known.task_summary, partial: true } : null);
  const [error, setError] = useState<string | null>(null);
  const loaded = detail && !detail.partial;
  useLiveRuns(error ? "off" : !loaded ? "due" : MOVING.includes(detail.summary.stage) ? "moving" : "still", async (signal) => {
    try {
      // Rechecks repository access, so allow for the proxy's 60-second limit.
      const value = await request<Detail>(`runs/${runId}/timeline`, { signal: AbortSignal.any([signal, AbortSignal.timeout(65000)]) });
      if (!signal.aborted) setDetail(value);
    } catch (reason) {
      // The run is gone or this account may no longer see it, unlike a check that merely failed.
      const closed = reason instanceof ApiError && reason.code === "not_found";
      // Once the run is on screen, a failed check is simply tried again, and so is any after signing in again.
      if (!signal.aborted && !keepTrying && !isSignedOut(reason) && (closed || !loaded)) {
        setError(reason instanceof Error ? reason.message : "Could not load this run.");
      }
      throw reason;
    }
  });
  return { detail, setDetail, error, retry: () => setError(null) };
}

/** The plan, result and pull request of a run started on this page, which hears about each stage it reaches. */
export function StartedRun({ runId, onStage }: { runId: string; onStage?: (stage: Stage) => void }) {
  const { detail } = useRunDetail(runId, { keepTrying: true });
  const stage = detail?.summary.stage;
  const report = useEffectEvent((reached: Stage) => onStage?.(reached));
  useEffect(() => { if (stage) report(stage); }, [stage]);
  return <SavedPlanPanel runId={runId} detail={detail} />;
}

function RunDetailBody({ runId, userId }: { runId: string; userId: number }) {
  const { detail, setDetail, error, retry } = useRunDetail(runId, { known: knownRun(userId, runId) });

  if (error) return <div className="error-box">
    <p role="alert">{error}</p>
    <button type="button" onClick={retry}>Retry</button>
  </div>;
  // The sections load alongside the summary. A run that stopped before it had a plan has nothing to show in them.
  const stopped = detail?.summary.stage === "failed" && detail.summary.plan_revisions === 0;
  return <>
    {detail ? <RunSummaryCard detail={detail}
      onRenamed={(title) => setDetail((current) => current && { ...current, summary: { ...current.summary, title } })} />
      : <section className="repository-card">
        <p className="sr-only" role="status">Loading this run…</p>
        <div className="skeleton-list run-skeleton" aria-hidden="true"><span /><span /><span /><span /></div>
      </section>}
    {!stopped && <SavedPlanPanel runId={runId} detail={detail} />}
  </>;
}

function RunSummaryCard({ detail, onRenamed }: { detail: Detail; onRenamed: (title: string) => void }) {
  const { summary } = detail;
  return (
    <section className="repository-card appear" aria-labelledby="run-title">
      <p className="history-repository">{summary.repository_full_name ?? `Repository ${summary.repository_id}`}</p>
      <RunTitle runId={summary.run_id} title={summary.title ?? null} fallback={detail.task_text} onRenamed={onRenamed} />
      {summary.title && <p className="run-task"><span className="run-task-label">Task</span><RichText text={detail.task_text} /></p>}
      <p className="run-stage"><span className={`label ${STAGE_TONE[summary.stage] ?? ""}`}>{STAGE_LABELS[summary.stage]}</span>
        {summary.stop_reason && <span className="history-stop"><RichText text={summary.stop_reason} /></span>}
        {summary.pull_request && <> — <a href={summary.pull_request.url} target="_blank" rel="noopener noreferrer">Draft PR #{summary.pull_request.number}</a></>}</p>
      <dl className="repository-details">
        <div><dt>Branch</dt><dd>{summary.base_branch} @ <code>{summary.base_sha.slice(0, 7)}</code></dd></div>
        <div><dt>Plan revisions</dt><dd>{summary.plan_revisions}</dd></div>
        <div><dt>Model cost</dt><dd>${summary.cost_usd}</dd></div>
        <div><dt>Started</dt><dd>{formatDate(summary.created_at)}</dd></div>
        <div><dt>Last activity</dt><dd>{formatDate(summary.last_activity_at)}</dd></div>
        <div><dt>Run ID</dt><dd><IdChip label="Run" value={summary.run_id} length={8} /></dd></div>
      </dl>
      <p className="run-actions">
        <Link {...similarTaskLink(summary, detail.task_text)} inert={detail.partial}>Start a similar task</Link>
        <Link href="/history">Back to history</Link>
      </p>
    </section>
  );
}

export function RunDetail({ runId }: { runId: string }) {
  const { session } = useSession();
  const notice = accessNotice(session);
  return <>
    {notice ? <p className="repository-state" role="status">{notice}</p>
      : session?.authenticated ? <RunDetailBody key={`${session.user.user_id} ${runId}`}
        runId={runId} userId={session.user.user_id} />
      : session ? <p className="repository-state" role="status">Sign in with GitHub to see this run.</p> : null}
  </>;
}
