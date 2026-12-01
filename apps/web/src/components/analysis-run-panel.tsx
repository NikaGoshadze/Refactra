"use client";

import { GitBranchIcon, LightBulbIcon, SparkleFillIcon } from "@primer/octicons-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { SavedPlanPanel } from "@/components/saved-plan-panel";
import { IdChip, queueNote, Working } from "@/components/working";
import { request } from "@/lib/api";
import { nextUnchanged, pollDelay } from "@/lib/polling";

type Receipt = { run_id: string; base_branch: string; base_sha: string };
const RUN_ID_PATTERN = "[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}";
type RunStatus = "CREATED" | "ANALYZING" | "NEEDS_HUMAN_REVIEW" | "FAILED";
type AnalysisRun = Receipt & {
  repository_id: number;
  status: RunStatus;
  stop_reason: { message: string } | null;
  // Runs the worker takes before this one while it waits in the queue.
  runs_ahead?: number | null;
};

const statusLabel: Record<RunStatus, string> = {
  CREATED: "Preparing plan…",
  ANALYZING: "Preparing plan…",
  NEEDS_HUMAN_REVIEW: "Preparing plan…",
  FAILED: "Analysis failed",
};
// One click fills the task box; each is a small, behaviour-preserving refactor.
const EXAMPLES = [
  { label: "Extract duplicated logic", task: "Extract the duplicated logic into a shared helper while preserving behavior, and add tests for the helper." },
  { label: "Split a long function", task: "Split the longest function into smaller, well-named functions without changing its behavior." },
  { label: "Add type hints", task: "Add type hints to the public functions in the main module without changing behavior." },
  // Stays inside one file: "unused" across files needs references the model may not see.
  { label: "Remove unused imports", task: "Remove unused imports from the main module without changing behavior, keeping all existing tests passing." },
];
const isActive = (status: RunStatus) => status === "CREATED" || status === "ANALYZING";

function errorMessage(error: unknown, timeoutMessage: string, fallback: string) {
  if (error instanceof DOMException && error.name === "TimeoutError") return timeoutMessage;
  return error instanceof Error ? error.message : fallback;
}

export function AnalysisRunPanel({
  repositoryId, defaultBranch, branches = [], branchesTruncated = false, preferredBranch = null, initialTask = "",
  onRunStarted,
}: {
  repositoryId: number; defaultBranch: string; branches?: string[]; branchesTruncated?: boolean;
  preferredBranch?: string | null; initialTask?: string; onRunStarted?: () => void;
}) {
  // A complete list becomes a dropdown with the default branch first; otherwise type the name.
  const branchOptions = branchesTruncated || branches.length === 0 ? null
    : [defaultBranch, ...branches.filter((name) => name !== defaultBranch)];
  // A similar-task link may name a branch; use it only if the repository still has it.
  const startBranch = preferredBranch && (!branchOptions || branchOptions.includes(preferredBranch))
    ? preferredBranch : defaultBranch;
  const [available, setAvailable] = useState<boolean | null>(null);
  const [workerAvailable, setWorkerAvailable] = useState(true);
  const [capabilityError, setCapabilityError] = useState<string | null>(null);
  const [branch, setBranch] = useState(startBranch);
  const [task, setTask] = useState(initialTask.slice(0, 4000));
  const [busy, setBusy] = useState(false);
  const [submissionError, setSubmissionError] = useState<string | null>(null);
  const [target, setTarget] = useState<(Pick<Receipt, "run_id"> & Partial<Receipt>) | null>(null);
  const [run, setRun] = useState<AnalysisRun | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const pending = useRef<AbortController | null>(null);
  const submission = useRef<{ body: string; key: string } | null>(null);
  const runId = target?.run_id;
  const revision = run ?? target;
  const tracking = Boolean(runId && !statusError && (!run || isActive(run.status)));

  useEffect(() => {
    const controller = new AbortController();
    request<{ repository_analysis_enabled: boolean; analysis_worker_available?: boolean }>("capabilities", {
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(7000)]),
    }).then((capabilities) => {
      if (controller.signal.aborted) return;
      setAvailable(capabilities.repository_analysis_enabled === true);
      setWorkerAvailable(capabilities.analysis_worker_available !== false);
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setCapabilityError(
        errorMessage(error, "Analysis availability check timed out.", "Could not check analysis availability."),
      );
    });
    return () => controller.abort();
  }, []);

  useEffect(() => () => pending.current?.abort(), []);
  useEffect(() => {
    if (!runId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let previous: string | null = null;
    let unchanged = 0;
    async function poll() {
      try {
        const current = await request<AnalysisRun>(`runs/${runId}`, {
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(65000)]),
        });
        if (controller.signal.aborted) return;
        if (current.repository_id !== repositoryId) {
          setStatusError("This run belongs to a different repository.");
          return;
        }
        setRun(current);
        // Poll every 5 s while the status changes, backing off to 15 s while it stays the same.
        const signature = JSON.stringify(current);
        unchanged = nextUnchanged(previous, signature, unchanged);
        previous = signature;
        if (isActive(current.status)) timer = setTimeout(poll, pollDelay(5000, unchanged));
      } catch (error) {
        if (!controller.signal.aborted) setStatusError(
          errorMessage(error, "Run status check timed out.", "Could not check run status."),
        );
      }
    }
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [repositoryId, runId, retry]);

  function track(next: Pick<Receipt, "run_id"> & Partial<Receipt>) {
    setRun(null);
    setStatusError(null);
    setTarget(next);
    setRetry((value) => value + 1);
    onRunStarted?.();
  }

  function openSavedRun(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    const id = new FormData(event.currentTarget).get("run-id");
    if (typeof id === "string" && new RegExp(`^${RUN_ID_PATTERN}$`).test(id)) {
      track({ run_id: id.toLowerCase() });
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!available || pending.current || tracking || !branch.trim() || !task.trim()) return;
    const body = JSON.stringify({ repository_id: repositoryId, base_branch: branch.trim(), task_text: task.trim() });
    if (submission.current?.body !== body) submission.current = { body, key: crypto.randomUUID() };
    const controller = new AbortController();
    pending.current = controller;
    setBusy(true);
    setSubmissionError(null);
    try {
      const accepted = await request<Receipt>("runs", {
        method: "POST",
        body,
        headers: { "X-Refactra-CSRF": "1", "Idempotency-Key": submission.current.key },
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(65000)]),
      });
      if (controller.signal.aborted) return;
      submission.current = null;
      track(accepted);
    } catch (error) {
      if (!controller.signal.aborted) setSubmissionError(
        errorMessage(error, "Submission timed out. Retry the same task to check whether it was accepted.", "Could not start analysis."),
      );
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setBusy(false);
    }
  }

  return (
    <section className="repository-card analysis-card" aria-labelledby="analysis-title">
      <h2 id="analysis-title">Describe the change</h2>
      <p className="repository-subtitle">Refactra reads the repository and proposes a plan. Nothing changes until you approve it.</p>
      {capabilityError ? <p role="alert">{capabilityError}</p>
        : available === null ? <>
          <p className="sr-only" role="status">Checking analysis availability…</p>
          <div className="skeleton-composer" aria-hidden="true"><span /><span /><span /></div>
        </>
        : !available ? <p>Repository analysis is disabled.</p>
        : <form onSubmit={submit}>
          {!workerAvailable && <p role="status">
            No analysis worker is running. Submitted runs wait in the queue until one starts.
          </p>}
          <div className="branch-picker">
            <GitBranchIcon size={16} aria-hidden="true" />
            <label className="sr-only" htmlFor="analysis-branch">Base branch</label>
            {branchOptions
              ? <select id="analysis-branch" value={branch} required disabled={busy || tracking}
                onChange={(event) => setBranch(event.target.value)}>
                {branchOptions.map((name) => <option key={name} value={name}>{name}</option>)}
              </select>
              : <input id="analysis-branch" value={branch} maxLength={255} required disabled={busy || tracking}
                onChange={(event) => setBranch(event.target.value)} />}
          </div>
          <div className="task-box">
            <label htmlFor="analysis-task">What would you like to refactor?</label>
            <textarea id="analysis-task" value={task} maxLength={4000} rows={5} required disabled={busy || tracking}
              placeholder="For example: extract the duplicated price calculation in cart.py into a helper and test it."
              onChange={(event) => setTask(event.target.value)} />
            <div className="task-footer">
              <span><LightBulbIcon size={12} aria-hidden="true" />Name the files or behaviour that matter. Small, focused tasks work best.</span>
              <span className="task-count">{task.length}/4000</span>
            </div>
          </div>
          <div className="examples" aria-label="Example tasks" role="group">
            {EXAMPLES.map((example) => <button key={example.label} type="button" className="example-chip"
              disabled={busy || tracking} onClick={() => setTask(example.task)}>{example.label}</button>)}
          </div>
          <details className="limits">
            <summary>What Refactra can work with</summary>
            <ul>
              <li>Repositories up to 10 MB as GitHub&apos;s zip download, with at most 1,000 files and 2 MB per file.
                Submodules and Git LFS files aren&apos;t part of that download, so tests that need them fail.</li>
              <li>Checks run offline in a sandbox: pytest on Python 3.12 and the TypeScript compiler. For other Python
                packages, commit a <code>requirements.lock</code> with hashes. A check that can&apos;t run there is shown as
                unavailable, and you can waive it with a reason before publishing.</li>
            </ul>
          </details>
          <button className="primary-button generate-button" type="submit" disabled={busy || tracking || !branch.trim() || !task.trim()}>
            <SparkleFillIcon size={16} aria-hidden="true" className={busy ? "spin" : undefined} />
            {busy ? "Starting…" : tracking ? "Generating plan…" : "Generate plan"}
          </button>
        </form>}
      {submissionError && <p className="error-box" role="alert">{submissionError}</p>}
      {runId && <>
        <div className="run-chips">
          <IdChip label="Run" value={runId} length={8} />
          {revision?.base_branch && <span className="id-chip"><GitBranchIcon size={12} aria-hidden="true" /><code>{revision.base_branch}</code></span>}
          {revision?.base_sha && <IdChip label="Commit" value={revision.base_sha} />}
        </div>
        {!statusError && run?.status !== "NEEDS_HUMAN_REVIEW" && (run?.status === "FAILED"
          ? <p role="status">{statusLabel.FAILED}</p>
          : <Working title={queueNote(run?.runs_ahead) ? "Waiting for the worker" : "Preparing your plan"}
            detail={queueNote(run?.runs_ahead)
              ?? "Reading the repository and choosing what to change. This can take a minute or two."} />)}
        {statusError && <div className="error-box">
          <p role="alert">{statusError}</p>
          <button type="button" onClick={() => { setStatusError(null); setRetry((value) => value + 1); }}>
            Retry status
          </button>
        </div>}
        {run?.stop_reason && <p className="error-box" role="alert">{run.stop_reason.message}</p>}
        {run?.status === "NEEDS_HUMAN_REVIEW" && <SavedPlanPanel key={runId} runId={runId} />}
      </>}
      <details className="saved-run">
        <summary>Open a saved run</summary>
        <form onSubmit={openSavedRun}>
          <label htmlFor="saved-run-id">Run ID</label>
          <input id="saved-run-id" name="run-id" pattern={RUN_ID_PATTERN} required disabled={busy}
            title="Enter the run UUID" />
          <button className="repository-check" type="submit" disabled={busy}>Open run</button>
        </form>
      </details>
    </section>
  );
}
