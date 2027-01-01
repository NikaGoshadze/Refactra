"use client";

import { GitBranchIcon, LightBulbIcon, SparkleFillIcon } from "@primer/octicons-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { StartedRun } from "@/components/run-detail";
import type { Stage } from "@/components/run-history";
import { SignInAgain, useSession } from "@/components/site-shell";
import { IdChip, queueNote, Working } from "@/components/working";
import { isRefusal, isSignedOut, request } from "@/lib/api";
import { MAX_FAILED_POLLS, nextUnchanged, pollDelay } from "@/lib/polling";

type Receipt = { run_id: string; base_branch: string; base_sha: string };
type RunStatus = "CREATED" | "ANALYZING" | "NEEDS_HUMAN_REVIEW" | "FAILED";
type AnalysisRun = Receipt & {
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
const isActive = (status: RunStatus) => status === "CREATED" || status === "ANALYZING";

function errorMessage(error: unknown, timeoutMessage: string, fallback: string) {
  if (error instanceof DOMException && error.name === "TimeoutError") return timeoutMessage;
  return error instanceof Error ? error.message : fallback;
}

export function AnalysisRunPanel({
  repositoryId, defaultBranch, branches = [], branchesTruncated = false, preferredBranch = null, initialTask = "",
  onRunStage,
}: {
  repositoryId: number; defaultBranch: string; branches?: string[]; branchesTruncated?: boolean;
  preferredBranch?: string | null; initialTask?: string; onRunStage?: (stage: Stage) => void;
}) {
  // A complete list becomes a dropdown with the default branch first; otherwise type the name.
  const branchOptions = branchesTruncated || branches.length === 0 ? null
    : [defaultBranch, ...branches.filter((name) => name !== defaultBranch)];
  // A similar-task link may name a branch; use it only if the repository still has it.
  const startBranch = preferredBranch && (!branchOptions || branchOptions.includes(preferredBranch))
    ? preferredBranch : defaultBranch;
  const { ended } = useSession();
  const [available, setAvailable] = useState<boolean | null>(null);
  const [workerAvailable, setWorkerAvailable] = useState(true);
  const [capabilityError, setCapabilityError] = useState<string | null>(null);
  const [capabilityRetry, setCapabilityRetry] = useState(0);
  const [branch, setBranch] = useState(startBranch);
  const [task, setTask] = useState(initialTask.slice(0, 4000));
  const [busy, setBusy] = useState(false);
  const [submissionError, setSubmissionError] = useState<string | null>(null);
  const [target, setTarget] = useState<Receipt | null>(null);
  const [run, setRun] = useState<AnalysisRun | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const pending = useRef<AbortController | null>(null);
  const submission = useRef<{ body: string; key: string } | null>(null);
  const runId = target?.run_id;
  const revision = run ?? target;
  // Also while its state is unknown: starting again could pay for the same plan twice.
  const tracking = Boolean(runId && (!run || isActive(run.status)));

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
  }, [capabilityRetry]);

  useEffect(() => () => pending.current?.abort(), []);
  useEffect(() => {
    if (!runId || ended) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    let previous: string | null = null;
    let unchanged = 0;
    let failures = 0;
    async function poll() {
      try {
        const current = await request<AnalysisRun>(`runs/${runId}`, {
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(65000)]),
        });
        if (controller.signal.aborted) return;
        setRun(current);
        failures = 0;
        // Poll every 5 s while the status changes, backing off to 15 s while it stays the same.
        const signature = JSON.stringify(current);
        unchanged = nextUnchanged(previous, signature, unchanged);
        previous = signature;
        if (isActive(current.status)) timer = setTimeout(poll, pollDelay(5000, unchanged));
      } catch (error) {
        if (controller.signal.aborted || isSignedOut(error)) return;
        failures += 1;
        unchanged += 1; // Wait longer before each retry.
        if (failures < MAX_FAILED_POLLS && !isRefusal(error)) timer = setTimeout(poll, pollDelay(5000, unchanged));
        else setStatusError(errorMessage(error, "Run status check timed out.", "Could not check run status."));
      }
    }
    void poll();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [runId, retry, ended]);

  function track(next: Receipt) {
    setRun(null);
    setStatusError(null);
    setTarget(next);
    setRetry((value) => value + 1);
    onRunStage?.("analyzing");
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
        // Not cancelled when the user leaves: the run starts anyway and then shows in their recent runs.
        signal: AbortSignal.timeout(65000),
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
      {capabilityError ? <div className="error-box">
          <p role="alert">{capabilityError}</p>
          <button type="button" onClick={() => { setCapabilityError(null); setCapabilityRetry((value) => value + 1); }}>Retry</button>
        </div>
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
            {busy ? "Starting…" : tracking && !statusError ? "Generating plan…" : "Generate plan"}
          </button>
        </form>}
      {submissionError && <p className="error-box" role="alert">{submissionError}{ended && <> <SignInAgain /></>}</p>}
      {runId && <>
        <div className="run-chips">
          <IdChip label="Run" value={runId} length={8} />
          {revision && <>
            <span className="id-chip"><GitBranchIcon size={12} aria-hidden="true" /><code>{revision.base_branch}</code></span>
            <IdChip label="Commit" value={revision.base_sha} />
          </>}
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
        {run?.status === "NEEDS_HUMAN_REVIEW" && <StartedRun key={runId} runId={runId} onStage={onRunStage} />}
      </>}
    </section>
  );
}
