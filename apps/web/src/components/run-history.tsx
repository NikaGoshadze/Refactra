"use client";

import { useEffect, useState, type FormEvent } from "react";
import Link from "next/link";
import { AuthControls } from "@/components/auth-controls";
import {
  CheckCircleFillIcon, ClockIcon, DotFillIcon, GitBranchIcon, GitPullRequestDraftIcon, RepoIcon, XCircleFillIcon,
} from "@primer/octicons-react";
import { RichText } from "@/components/rich-text";
import { IdChip, Spinner } from "@/components/working";
import { accessNotice, request, type SessionStatus } from "@/lib/api";
import { cached } from "@/lib/cache";

export type Stage = "analyzing" | "plan_ready" | "generating" | "ready_to_publish" | "publishing" | "published" | "failed";
export type RunSummary = {
  run_id: string; repository_id: number; repository_full_name: string | null; base_branch: string; base_sha: string;
  task_summary: string; stage: Stage; stop_reason: string | null; plan_revisions: number;
  pull_request: { number: number; url: string } | null; cost_usd: string; created_at: string; last_activity_at: string;
};
type Page = { runs: RunSummary[]; next_cursor: string | null };

export const STAGE_LABELS: Record<Stage, string> = {
  analyzing: "Analyzing",
  plan_ready: "Plan ready for review",
  generating: "Generating and validating",
  ready_to_publish: "Ready to publish",
  publishing: "Publishing",
  published: "Published",
  failed: "Failed",
};
export const formatDate = (value: string) => new Date(value).toLocaleString();

/** Calm colour per stage: green when done, amber when it needs you, red when it failed. */
export const STAGE_TONE: Partial<Record<Stage, string>> = {
  published: "label-success", failed: "label-danger", plan_ready: "label-attention", ready_to_publish: "label-attention",
};

export function ago(value: string) {
  const minutes = Math.max(0, Math.round((Date.now() - new Date(value).getTime()) / 60000));
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  return `${Math.round(hours / 24)} d ago`;
}

function StageIcon({ stage }: { stage: Stage }) {
  if (stage === "published") return <CheckCircleFillIcon size={16} className="tone-success" aria-hidden="true" />;
  if (stage === "failed") return <XCircleFillIcon size={16} className="tone-danger" aria-hidden="true" />;
  if (stage === "plan_ready" || stage === "ready_to_publish") return <DotFillIcon size={16} className="tone-attention" aria-hidden="true" />;
  return <ClockIcon size={16} className="tone-muted" aria-hidden="true" />;
}

function HistoryList() {
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [more, setMore] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const params = new URLSearchParams({ limit: "20" });
    if (search) params.set("q", search);
    if (more && cursor) params.set("cursor", cursor);
    request<Page>(`runs?${params}`, { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]) })
      .then((page) => {
        if (controller.signal.aborted) return;
        setRuns((current) => (more ? [...current, ...page.runs] : page.runs));
        setCursor(page.next_cursor);
        setLoading(false);
      })
      .catch((reason: unknown) => {
        if (controller.signal.aborted) return;
        setError(reason instanceof Error ? reason.message : "Could not load your runs.");
        setLoading(false);
      });
    return () => controller.abort();
    // `cursor` is read only when loading more; a new search starts from the first page.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [search, more]);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setLoading(true);
    setError(null);
    setMore(0);
    setSearch(query.trim());
  }

  function loadMore() {
    setLoading(true);
    setError(null);
    setMore((value) => value + 1);
  }

  return (
    <section className="repository-card" aria-labelledby="history-title">
      <h2 id="history-title">Your runs</h2>
      <form className="history-search" role="search" onSubmit={submit}>
        <label htmlFor="history-query">Search tasks and repositories</label>
        <input id="history-query" type="search" value={query} maxLength={100}
          onChange={(event) => setQuery(event.target.value)} />
        <button className="repository-check" type="submit" disabled={loading}>
          {loading && runs.length > 0 && !more ? <><Spinner />Searching…</> : "Search"}
        </button>
      </form>
      {error && <p className="account-error" role="alert">{error}</p>}
      {loading && runs.length === 0 && <>
        <p className="sr-only" role="status">Loading your runs…</p>
        <div className="skeleton-list history-skeleton" aria-hidden="true"><span /><span /><span /></div>
      </>}
      {!loading && !error && runs.length === 0 && <p role="status">
        {search ? "No runs match this search." : <>No runs yet. <Link href="/">Start one in the workspace.</Link></>}
      </p>}
      {runs.length > 0 && <ol className="history-list">
        {runs.map((run) => <li key={run.run_id} className="appear">
          <article className="history-row" aria-label={`Run ${run.run_id}`}>
            <span className="history-icon"><StageIcon stage={run.stage} /></span>
            <div className="history-body">
              <div className="history-head">
                <Link className="history-title" href={`/runs/${run.run_id}`}><RichText text={run.task_summary} /></Link>
                <span className={`label ${STAGE_TONE[run.stage] ?? ""}`}>{STAGE_LABELS[run.stage]}</span>
              </div>
              {run.stop_reason && <p className="history-stop"><RichText text={run.stop_reason} /></p>}
              <div className="history-meta">
                <span><RepoIcon size={12} aria-hidden="true" />{run.repository_full_name ?? `Repository ${run.repository_id}`}</span>
                <span className="id-chip"><GitBranchIcon size={12} aria-hidden="true" /><code>{run.base_branch}</code>
                  <span className="id-label">@</span><code title={run.base_sha}>{run.base_sha.slice(0, 7)}</code></span>
                <time dateTime={run.created_at} title={`Started ${formatDate(run.created_at)}`}>{ago(run.last_activity_at)}</time>
                <span>${run.cost_usd}</span>
                <span>{run.plan_revisions} plan {run.plan_revisions === 1 ? "revision" : "revisions"}</span>
                <IdChip label="Run" value={run.run_id} length={8} />
                {run.pull_request && <a className="history-pr" href={run.pull_request.url} target="_blank" rel="noopener noreferrer">
                  <GitPullRequestDraftIcon size={12} aria-hidden="true" />Draft PR #{run.pull_request.number}</a>}
              </div>
            </div>
          </article>
        </li>)}
      </ol>}
      {cursor && <button className="repository-check" type="button" disabled={loading} onClick={loadMore}>
        {loading ? <><Spinner />Loading…</> : "Load more"}
      </button>}
    </section>
  );
}

export function RunHistory() {
  const [session, setSession] = useState<SessionStatus | null>(() => cached<SessionStatus>("session") ?? null);
  const notice = accessNotice(session);
  return <>
    <AuthControls session={session} onSessionChange={setSession} gate />
    {notice ? <p className="repository-state" role="status">{notice}</p>
      : session?.authenticated ? <HistoryList key={session.user.user_id} />
      : session ? <p className="repository-state" role="status">Sign in with GitHub to see your runs.</p> : null}
  </>;
}
