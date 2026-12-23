"use client";

import { useEffect, useState, type FormEvent } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import {
  CheckCircleFillIcon, ClockIcon, DotFillIcon, GitBranchIcon, GitPullRequestDraftIcon, RepoIcon, XCircleFillIcon,
} from "@primer/octicons-react";
import { RichText } from "@/components/rich-text";
import { useSession } from "@/components/site-shell";
import { IdChip, Spinner } from "@/components/working";
import { accessNotice, request } from "@/lib/api";
import { cached, remember } from "@/lib/cache";
import { useLiveRuns } from "@/lib/live-runs";

export type Stage = "analyzing" | "plan_ready" | "generating" | "ready_to_publish" | "publishing" | "published" | "failed";
export type RunSummary = {
  run_id: string; repository_id: number; repository_full_name: string | null; base_branch: string; base_sha: string;
  title?: string | null; task_summary: string; stage: Stage; stop_reason: string | null; plan_revisions: number;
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
/** Stages where the worker is still busy; pages keep checking for progress. */
export const MOVING: Stage[] = ["analyzing", "generating", "publishing"];
export const formatDate = (value: string) => new Date(value).toLocaleString();

/** Calm colour per stage: green when done, amber when it needs you, red when it failed. */
export const STAGE_TONE: Partial<Record<Stage, string>> = {
  published: "label-success", failed: "label-danger", plan_ready: "label-attention", ready_to_publish: "label-attention",
};

const runKey = (userId: number, runId: string) => `run:${userId}:${runId}`;
/** A run from a list this tab loaded, so its page can show the summary while the rest loads. */
export const knownRun = (userId: number, runId: string) => cached<RunSummary>(runKey(userId, runId));
export function rememberRuns(userId: number, runs: RunSummary[]) {
  for (const run of runs) remember(runKey(userId, run.run_id), run);
  return runs;
}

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

const STATUSES = [
  ["", "All"], ["needs_you", "Needs you"], ["running", "Running"],
  ["published", "Published"], ["failed", "Failed"],
] as const;
type Filters = { q: string; repository: string; branch: string; status: typeof STATUSES[number][0] };
type Facets = {
  repositories: { repository_id: number; full_name: string | null; runs: number }[];
  branches: { repository_id: number; branch: string; runs: number }[];
};
const EMPTY_FILTERS: Filters = { q: "", repository: "", branch: "", status: "" };

function readFilters(params: { get(name: string): string | null }): Filters {
  const repository = params.get("repository") ?? "";
  return {
    q: (params.get("q") ?? "").trim().slice(0, 100),
    repository: /^[1-9]\d*$/.test(repository) && Number.isSafeInteger(Number(repository)) ? repository : "",
    branch: (params.get("branch") ?? "").trim().slice(0, 255),
    status: STATUSES.find(([value]) => value === params.get("status"))?.[0] ?? "",
  };
}

function HistoryFilters({ filters, facets, loading, query, onQuery, onChange }: {
  filters: Filters; facets: Facets | null; loading: boolean; query: string;
  onQuery: (query: string) => void; onChange: (next: Filters) => void;
}) {
  const branches = new Map<string, number>();
  for (const item of facets?.branches ?? []) {
    if (!filters.repository || String(item.repository_id) === filters.repository) {
      branches.set(item.branch, (branches.get(item.branch) ?? 0) + item.runs);
    }
  }
  const missingRepository = filters.repository &&
    !facets?.repositories.some((item) => String(item.repository_id) === filters.repository);
  const hasFilters = Object.values(filters).some(Boolean);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onChange({ ...filters, q: query.trim() });
  }

  return <>
    <form className="history-search" role="search" onSubmit={submit}>
      <label htmlFor="history-query" className="sr-only">Search tasks and repositories</label>
      <input id="history-query" type="search" value={query} maxLength={100}
        placeholder="Search tasks and repositories…" onChange={(event) => onQuery(event.target.value)} />
      <button className="repository-check" type="submit" disabled={loading}>Search</button>
    </form>
    <div className="history-filters">
      <label>
        <span className="sr-only">Repository</span>
        <select value={filters.repository} disabled={!facets?.repositories.length && !filters.repository}
          onChange={(event) => onChange({ ...filters, repository: event.target.value, branch: "" })}>
          <option value="">All repositories</option>
          {missingRepository && <option value={filters.repository}>Repository {filters.repository}</option>}
          {facets?.repositories.map((item) => <option key={item.repository_id} value={item.repository_id}>
            {item.full_name ?? `Repository ${item.repository_id}`} ({item.runs})
          </option>)}
        </select>
      </label>
      <label>
        <span className="sr-only">Branch</span>
        <select value={filters.branch} disabled={!branches.size && !filters.branch}
          onChange={(event) => onChange({ ...filters, branch: event.target.value })}>
          <option value="">All branches</option>
          {filters.branch && !branches.has(filters.branch) && <option value={filters.branch}>{filters.branch}</option>}
          {[...branches].sort(([a], [b]) => a.localeCompare(b)).map(([name, count]) =>
            <option key={name} value={name}>{name} ({count})</option>)}
        </select>
      </label>
      <div className="history-status-filter" role="group" aria-label="Filter by status">
        {STATUSES.map(([value, label]) => <button key={value} type="button" aria-pressed={filters.status === value}
          onClick={() => onChange({ ...filters, status: value })}>{label}</button>)}
      </div>
      <button className="history-clear" type="button" disabled={!hasFilters}
        onClick={() => { onQuery(""); onChange(EMPTY_FILTERS); }}>Clear filters</button>
    </div>
  </>;
}

export function HistoryFiltersPreview() {
  const [filters, setFilters] = useState<Filters>({ ...EMPTY_FILTERS, repository: "42", status: "failed" });
  const [query, setQuery] = useState("");
  return <HistoryFilters filters={filters} query={query} loading={false} onQuery={setQuery} onChange={setFilters}
    facets={{
      repositories: [{ repository_id: 42, full_name: "example/book-search", runs: 3 }],
      branches: [{ repository_id: 42, branch: "main", runs: 2 }, { repository_id: 42, branch: "feature/search", runs: 1 }],
    }} />;
}

/** Runs grouped by the local day they started, newest first, like a commit history. */
function groupByDay(runs: RunSummary[]) {
  const days: { key: string; label: string; runs: RunSummary[] }[] = [];
  const today = new Date();
  const yesterday = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 1);
  for (const run of runs) {
    const started = new Date(run.created_at);
    const key = started.toDateString();
    if (days.at(-1)?.key !== key) {
      const label = key === today.toDateString() ? "Today"
        : key === yesterday.toDateString() ? "Yesterday"
        : `Runs on ${started.toLocaleDateString([], { day: "numeric", month: "short", year: "numeric" })}`;
      days.push({ key, label, runs: [] });
    }
    days.at(-1)!.runs.push(run);
  }
  return days;
}

function RunRow({ run }: { run: RunSummary }) {
  return <article className="history-row" aria-label={`Run ${run.run_id}`}>
            <span className="history-icon"><StageIcon stage={run.stage} /></span>
            <div className="history-body">
              <div className="history-head">
                <Link className="history-title" href={`/runs/${run.run_id}`}>
                  {run.title ?? <RichText text={run.task_summary} />}
                </Link>
                <span className={`label ${STAGE_TONE[run.stage] ?? ""}`}>{STAGE_LABELS[run.stage]}</span>
              </div>
              {run.title && <p className="history-task-line"><RichText text={run.task_summary} /></p>}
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
          </article>;
}

function LoadingRuns() {
  return <>
    <p className="sr-only" role="status">Loading your runs…</p>
    <div className="skeleton-list history-skeleton" aria-hidden="true"><span /><span /></div>
  </>;
}

/** The page before the account is known, so the list arrives in a frame that is already in place. */
function HistoryFrame() {
  const filters = readFilters(useSearchParams());
  return <section className="repository-card" aria-labelledby="history-title">
    <div className="history-heading"><h2 id="history-title">Your runs</h2></div>
    <div inert>
      <HistoryFilters filters={filters} facets={null} loading query={filters.q} onQuery={() => undefined} onChange={() => undefined} />
    </div>
    <LoadingRuns />
  </section>;
}

const PAGE_SIZE = 20;
const MAX_PAGE_SIZE = 50; // The API's limit for one request.
const pageParams = (filters: Filters, limit: number) =>
  new URLSearchParams([["limit", String(limit)], ...Object.entries(filters).filter(([, value]) => value)]);
const listKey = (userId: number, filters: Filters) => `history:${userId}:${JSON.stringify(filters)}`;

function HistoryList({ userId }: { userId: number }) {
  const params = useSearchParams();
  const [filters, setFilters] = useState<Filters>(() => readFilters(params));
  // A list loaded earlier in this tab shows at once; a fresh copy replaces it quietly.
  const [shown] = useState(() => cached<Page>(listKey(userId, filters)));
  const [shownKey] = useState(() => (shown ? JSON.stringify(filters) : null));
  const facetsKey = `history-facets:${userId}`;
  const [runs, setRuns] = useState<RunSummary[]>(shown?.runs ?? []);
  const [cursor, setCursor] = useState<string | null>(shown?.next_cursor ?? null);
  const [loadedFilters, setLoadedFilters] = useState<Filters | null>(shown ? filters : null);
  const [query, setQuery] = useState(filters.q);
  const [facets, setFacets] = useState<Facets | null>(() => cached<Facets>(facetsKey) ?? null);
  const [facetError, setFacetError] = useState(false);
  const [loading, setLoading] = useState(!shown);
  const [error, setError] = useState<string | null>(null);
  const [pagination, setPagination] = useState<{ cursor: string } | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    request<Facets>("history/facets", { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]) })
      .then((value) => { if (!controller.signal.aborted) setFacets(remember(facetsKey, value)); })
      .catch(() => { if (!controller.signal.aborted) setFacetError(true); });
    return () => controller.abort();
  }, [facetsKey]);

  useEffect(() => {
    const controller = new AbortController();
    const params = pageParams(filters, PAGE_SIZE);
    const address = new URL(window.location.href);
    for (const [key, value] of Object.entries(filters)) {
      if (value) address.searchParams.set(key, value);
      else address.searchParams.delete(key);
    }
    if (address.href !== window.location.href) window.history.replaceState(null, "", address);
    if (pagination) params.set("cursor", pagination.cursor);
    request<Page>(`runs?${params}`, { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]) })
      .then((page) => {
        if (controller.signal.aborted) return;
        if (!pagination) remember(listKey(userId, filters), page);
        rememberRuns(userId, page.runs);
        setRuns((current) => (pagination ? [...current, ...page.runs] : page.runs));
        setCursor(page.next_cursor);
        setLoadedFilters(filters);
        setLoading(false);
      })
      .catch((reason: unknown) => {
        if (controller.signal.aborted) return;
        setError(reason instanceof Error ? reason.message : "Could not load your runs.");
        setLoading(false);
      });
    return () => controller.abort();
  }, [userId, filters, pagination]);

  // Replaces everything on screen in one request, so a list too long for that stays as it is.
  const live = loading || runs.length > MAX_PAGE_SIZE ? "off"
    : runs.some((run) => MOVING.includes(run.stage)) ? "moving" : "still";
  useLiveRuns(live, async (signal) => {
    const limit = Math.max(PAGE_SIZE, runs.length);
    const page = await request<Page>(`runs?${pageParams(filters, limit)}`, {
      signal: AbortSignal.any([signal, AbortSignal.timeout(15000)]),
    });
    if (signal.aborted) return;
    if (limit === PAGE_SIZE) remember(listKey(userId, filters), page);
    setRuns(rememberRuns(userId, page.runs));
    setCursor(page.next_cursor);
    setLoadedFilters(filters);
    setError(null);
  });

  function updateFilters(next: Filters) {
    setLoading(true);
    setError(null);
    setPagination(null);
    setFilters({ ...next });
  }

  function loadMore() {
    if (!cursor || loading || loadedFilters !== filters) return;
    setLoading(true);
    setError(null);
    setPagination({ cursor });
  }

  const refreshing = loading && loadedFilters !== null && pagination === null;
  const resultsKey = JSON.stringify(loadedFilters);
  // A remembered list fades in with its page; only results that arrive later fade in on their own.
  const resultsClass = `history-results${resultsKey === shownKey ? "" : " appear"}`;
  return (
    <section className="repository-card" aria-labelledby="history-title">
      <div className="history-heading">
        <h2 id="history-title">Your runs</h2>
        <span className="history-refresh" role="status">{refreshing ? "Updating results…" : ""}</span>
      </div>
      <HistoryFilters filters={filters} facets={facets} loading={loading} query={query}
        onQuery={setQuery} onChange={updateFilters} />
      {facetError && <p className="repository-note" role="status">Repository and branch options could not be loaded.</p>}
      {error && <p className="account-error" role="alert">
        {error}{loadedFilters && loadedFilters !== filters ? " Showing results from your previous filters."
          : shown && loadedFilters && !pagination ? " Showing the runs loaded earlier." : ""}
      </p>}
      {loading && !loadedFilters && <LoadingRuns />}
      {loadedFilters && runs.length === 0 && <p key={`empty-${resultsKey}`} className={resultsClass} role="status" aria-busy={refreshing}>
        {Object.values(loadedFilters).some(Boolean)
          ? "No runs match these filters."
          : "No runs yet."}
      </p>}
      {runs.length > 0 && <div key={`runs-${resultsKey}`} className={`history-timeline ${resultsClass}`} aria-busy={loading}>
        {groupByDay(runs).map((day) => <section key={day.key} className="history-day" aria-label={day.label}>
          <h3 className="history-day-title">
            <span className="day-node" aria-hidden="true" />{day.label}
            <span className="day-count">{day.runs.length} {day.runs.length === 1 ? "run" : "runs"}</span>
          </h3>
          <ol className="history-list">
            {day.runs.map((run) => <li key={run.run_id}><RunRow run={run} /></li>)}
          </ol>
        </section>)}
      </div>}
      {cursor && <button className="repository-check" type="button" disabled={loading || loadedFilters !== filters} onClick={loadMore}>
        {loading && pagination ? <><Spinner />Loading…</> : "Load more"}
      </button>}
    </section>
  );
}

export function RunHistory() {
  const { session } = useSession();
  const notice = accessNotice(session);
  return <>
    {notice ? <p className="repository-state" role="status">{notice}</p>
      : session?.authenticated ? <HistoryList key={session.user.user_id} userId={session.user.user_id} />
      : session ? <p className="repository-state" role="status">Sign in with GitHub to see your runs.</p> : <HistoryFrame />}
  </>;
}
