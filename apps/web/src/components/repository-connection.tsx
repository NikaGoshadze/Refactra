"use client";

import {
  CheckCircleFillIcon, GitBranchIcon, LockIcon, MarkGithubIcon, PlusIcon, RepoIcon, SearchIcon, SyncIcon,
} from "@primer/octicons-react";
import { useSearchParams } from "next/navigation";
import { useEffect, useEffectEvent, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactNode } from "react";
import { AnalysisRunPanel } from "@/components/analysis-run-panel";
import { useSession } from "@/components/site-shell";
import { WorkspaceSidebar } from "@/components/workspace-sidebar";
import { RUN_STEP, WorkspaceSteps } from "@/components/workspace-steps";
import { accessNotice, isRefusal, request } from "@/lib/api";
import { cached, forget, remember } from "@/lib/cache";
import { similarTask } from "@/lib/similar-task";

type UserRepository = {
  id: number; full_name: string; private: boolean; default_branch: string; installation_id: number; writable: boolean;
};
type Installation = { id: number; account: string; settings_url: string };
type Listing = {
  install_url: string | null; installations: Installation[]; repositories: UserRepository[]; truncated: boolean;
};
type Repository = {
  repository_id: number; full_name: string; default_branch: string; branches: string[]; branches_truncated: boolean;
};
type Preset = { repositoryId: number; branch: string | null; task: string };
type Load<T> = { status: "idle" | "loading" } | { status: "ready"; value: T } | { status: "error"; message: string };

const TIMEOUT_MS = 65000; // The proxy allows 60 seconds for repository reads.
// Access can be revoked on GitHub at any time; an older result is checked again before it shows.
const ACCESS_MAX_AGE_MS = 5 * 60_000;

function failure(error: unknown, timeout: string, fallback: string) {
  if (error instanceof DOMException && error.name === "TimeoutError") return timeout;
  return error instanceof Error ? error.message : fallback;
}

function RepositoryPanel({ userId, restarted }: { userId: number; restarted: boolean }) {
  const cacheKey = `repositories:${userId}`;
  // A list loaded earlier in this tab shows at once; a fresh copy replaces it quietly.
  const [listing, setListing] = useState<Load<Listing>>(() => {
    const value = cached<Listing>(cacheKey);
    return value ? { status: "ready", value } : { status: "loading" };
  });
  const [revalidating, setRevalidating] = useState(false);
  // The step of the run started here, if any.
  const [runStep, setRunStep] = useState<number | null>(null);
  const [filter, setFilter] = useState("");
  const [selected, setSelected] = useState("");
  const [repository, setRepository] = useState<Load<Repository>>({ status: "idle" });
  const [reload, setReload] = useState(0);
  const [preset, setPreset] = useState<Preset | null>(null);
  const verifying = useRef<AbortController | null>(null);
  const presetRead = useRef(false);

  // "Start a similar task" links carry ?repository=&branch=&run=, and older ones the task itself; apply
  // them once, after the list shows the repository is still available.
  const applyPreset = useEffectEvent(async (value: Listing) => {
    if (presetRead.current) return;
    presetRead.current = true;
    const params = new URLSearchParams(window.location.search);
    const id = params.get("repository");
    const match = value.repositories.find((item) => String(item.id) === id && item.writable);
    if (!match) return;
    const run = params.get("run");
    const task = params.get("task") ?? (run ? await similarTask(run).catch(() => "") : "");
    if (verifying.current) return; // Another repository was chosen meanwhile.
    setPreset({ repositoryId: match.id, branch: params.get("branch"), task });
    void choose(String(match.id));
  });

  useEffect(() => {
    const controller = new AbortController();
    const shown = cached<Listing>(cacheKey);
    const quiet = setTimeout(() => {
      setRevalidating(Boolean(shown));
      if (shown) void applyPreset(shown);
    }, 0);
    request<Listing>("user/repositories", { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(TIMEOUT_MS)]) })
      .then((value) => {
        if (controller.signal.aborted) return;
        setListing({ status: "ready", value: remember(cacheKey, value) });
        void applyPreset(value);
      })
      .catch((error: unknown) => {
        // A failed background refresh keeps the list already on screen.
        if (!controller.signal.aborted && !cached<Listing>(cacheKey)) setListing({
          status: "error", message: failure(error, "Loading your repositories timed out. Try again.", "Could not load your repositories."),
        });
      })
      .finally(() => { if (!controller.signal.aborted) setRevalidating(false); });
    return () => { controller.abort(); clearTimeout(quiet); };
  }, [reload, cacheKey]);
  useEffect(() => () => verifying.current?.abort(), []);

  async function choose(id: string) {
    verifying.current?.abort();
    setSelected(id);
    setRunStep(null);
    if (!id) { setRepository({ status: "idle" }); return; }
    // A repository verified in this tab in the last few minutes opens at once. The server checks
    // access again on every submission, so this only saves the wait; branches still refresh quietly.
    const key = `repository:${userId}:${id}`;
    const known = cached<Repository>(key, ACCESS_MAX_AGE_MS);
    setRepository(known ? { status: "ready", value: known } : { status: "loading" });
    const controller = new AbortController();
    verifying.current = controller;
    try {
      // Rechecks the App installation and the user's write access, and lists branches.
      const value = await request<Repository>(`repositories/${id}`, {
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(TIMEOUT_MS)]),
      });
      if (!controller.signal.aborted) setRepository({ status: "ready", value: remember(key, value) });
    } catch (error) {
      if (controller.signal.aborted) return;
      // Only a refusal (access revoked, App removed) replaces the remembered result. Any other failure of a
      // quiet refresh keeps it, with the task being typed: the server checks access again on submission.
      if (isRefusal(error)) forget(key);
      else if (known) return;
      setRepository({
        status: "error", message: failure(error, "The access check timed out. Try again.", "Could not check repository access."),
      });
    }
  }


  const repositories = listing.status === "ready" ? listing.value.repositories : [];
  const term = filter.trim().toLowerCase();
  const shown = repositories.filter((item) => item.full_name.toLowerCase().includes(term));
  const usable = repositories.some((item) => item.writable);
  const chosen = repositories.find((item) => String(item.id) === selected);
  const search = useRef<HTMLInputElement>(null);

  // "/" focuses the search box, as on GitHub.
  useEffect(() => {
    function focusSearch(event: KeyboardEvent) {
      const target = event.target as HTMLElement;
      if (event.key !== "/" || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName) || target.isContentEditable) return;
      if (!search.current) return;
      event.preventDefault();
      search.current.focus();
    }
    document.addEventListener("keydown", focusSearch);
    return () => document.removeEventListener("keydown", focusSearch);
  }, []);

  // Arrow keys move between repository rows.
  function moveFocus(event: ReactKeyboardEvent<HTMLUListElement>) {
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    const rows = [...event.currentTarget.querySelectorAll<HTMLButtonElement>("button:not(:disabled)")];
    const index = rows.indexOf(document.activeElement as HTMLButtonElement);
    const next = rows[Math.min(rows.length - 1, Math.max(0, index + (event.key === "ArrowDown" ? 1 : -1)))];
    if (next) { event.preventDefault(); next.focus(); }
  }

  function refresh() {
    void choose("");
    if (listing.status !== "ready") setListing({ status: "loading" });
    setReload((value) => value + 1);
  }

  const step = runStep ?? (repository.status === "ready" ? 1 : 0);
  const installUrl = listing.status === "ready" ? listing.value.install_url : null;

  return (
    <div className={`workspace-main${restarted ? " appear" : ""}`}>
      <WorkspaceSteps current={step} />
      <section className={`repository-card${repository.status === "loading" ? " glimmer" : ""}`} aria-labelledby="repository-title">
        {selected && (chosen || repository.status === "ready") ? <div className="chosen-repository">
          <span className="repo-icon">{chosen?.private === false ? <RepoIcon size={16} aria-hidden="true" />
            : <LockIcon size={16} aria-hidden="true" />}</span>
          <div className="chosen-text">
            <h2 id="repository-title">{repository.status === "ready" ? repository.value.full_name : chosen?.full_name}</h2>
            <p className="repository-target">
              {repository.status === "loading" ? <span role="status">Checking your access<span className="working-dots" aria-hidden="true" /></span>
                : repository.status === "ready" ? <span role="status">
                  <CheckCircleFillIcon size={12} aria-hidden="true" className="access-ok" />Write access verified · default branch {repository.value.default_branch}
                </span> : null}
            </p>
          </div>
          <button className="button-secondary" type="button" onClick={() => void choose("")}>Change</button>
        </div> : <>
          <div className="repository-heading">
            <div>
              <h2 id="repository-title">Choose a repository</h2>
              <p className="repository-subtitle">Refactra works on one repository at a time. You can switch later.</p>
            </div>
            <button className="icon-button" type="button" aria-label="Refresh list" title="Refresh list"
              disabled={listing.status === "loading" || revalidating} onClick={refresh}>
              <SyncIcon size={16} aria-hidden="true" className={listing.status === "loading" || revalidating ? "spin" : undefined} />
            </button>
          </div>
          {listing.status === "loading" || listing.status === "idle" ? <>
            <p className="sr-only" role="status">Loading your repositories…</p>
            <div className="skeleton-list repo-skeleton" aria-hidden="true"><span /><span /><span /></div>
          </> : listing.status === "error" ? <div className="error-box">
            <p role="alert">{listing.message}</p>
            <button type="button" onClick={refresh}>Try again</button>
          </div> : !usable ? <div className="install-card">
            <MarkGithubIcon size={32} aria-hidden="true" />
            <h3>Install Refactra on a repository</h3>
            <p role="status">Refactra only sees the repositories you choose on GitHub. Pick at least one you can write to, then come back here.</p>
            {installUrl && <a className="primary-link" href={installUrl} target="_blank" rel="noopener noreferrer">Install on GitHub</a>}
          </div> : <>
            <div className="repo-search">
              <SearchIcon size={16} aria-hidden="true" />
              <input ref={search} id="repository-filter" type="search" aria-label="Filter repositories"
                placeholder="Find a repository…" value={filter} onChange={(event) => setFilter(event.target.value)} />
              <kbd aria-hidden="true">/</kbd>
            </div>
            {shown.length === 0 ? <p className="side-empty">No repository matches “{filter}”.</p>
              : <ul className="repo-list" aria-label="Your repositories" onKeyDown={moveFocus}>
                {shown.map((item) => {
                  const [owner, name] = item.full_name.split("/");
                  return <li key={item.id}>
                    <button type="button" disabled={!item.writable || repository.status === "loading"}
                      onClick={() => void choose(String(item.id))}>
                      <span className="repo-icon">{item.private ? <LockIcon size={16} aria-hidden="true" />
                        : <RepoIcon size={16} aria-hidden="true" />}</span>
                      <span className="repo-name"><span className="repo-owner">{owner}/</span>{name}</span>
                      <span className="label">{item.private ? "Private" : "Public"}</span>
                      {item.writable
                        ? <span className="repo-branch"><GitBranchIcon size={12} aria-hidden="true" />{item.default_branch}</span>
                        : <span className="repo-branch">Read-only</span>}
                    </button>
                  </li>;
                })}
              </ul>}
            {listing.status === "ready" && listing.value.truncated && <p className="repository-note">Only some of your repositories are listed.</p>}
          </>}
          {listing.status === "ready" && (usable || listing.value.installations.length > 0) && <div className="repository-links">
            {installUrl && <a className="button-secondary" href={installUrl} target="_blank" rel="noopener noreferrer">
              <PlusIcon size={16} aria-hidden="true" />Install on more repositories
            </a>}
            {listing.value.installations.map((item) => <a key={item.id} className="text-link" href={item.settings_url} target="_blank" rel="noopener noreferrer">
              Manage which {item.account} repositories Refactra can access
            </a>)}
          </div>}
        </>}
        {repository.status === "error" && <div className="error-box"><p role="alert">{repository.message}</p></div>}
      </section>
      {repository.status === "ready" && (
        <AnalysisRunPanel key={repository.value.repository_id} repositoryId={repository.value.repository_id}
          defaultBranch={repository.value.default_branch} branches={repository.value.branches}
          branchesTruncated={repository.value.branches_truncated} onRunStage={(stage) => setRunStep((current) => RUN_STEP[stage] ?? current)}
          {...(preset?.repositoryId === repository.value.repository_id
            ? { preferredBranch: preset.branch, initialTask: preset.task } : {})} />
      )}
    </div>
  );
}

export function RepositoryConnection({ children }: { children: ReactNode }) {
  const { session, restarts } = useSession();
  // The logo or the Workspace link, followed while already here, starts over with no repository chosen.
  const visit = `${restarts}:${useSearchParams()}`;
  const [firstVisit] = useState(visit);
  // On first load the panels fade in once the account is known. After that the page's own fade is enough.
  const [arrived] = useState(session !== null);
  // Users without access are sent to the waitlist page by the account controls.
  const notice = accessNotice(session);
  const allowed = session?.authenticated === true && !notice;
  return <>
    {children}
    {allowed && <div className={`workspace-grid${arrived ? "" : " appear"}`}>
      <RepositoryPanel key={`${session.user.user_id}:${visit}`} userId={session.user.user_id} restarted={visit !== firstVisit} />
      <WorkspaceSidebar key={session.user.user_id} userId={session.user.user_id} />
    </div>}
  </>;
}
