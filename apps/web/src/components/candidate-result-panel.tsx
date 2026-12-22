"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { request } from "@/lib/api";
import { similarTaskHref } from "@/lib/similar-task";
import { nextUnchanged, pollDelay } from "@/lib/polling";
import {
  AlertIcon, ArrowRightIcon, CheckCircleFillIcon, GitBranchIcon, GitPullRequestDraftIcon, LinkExternalIcon, SkipIcon,
} from "@primer/octicons-react";
import { DiffView } from "@/components/diff-view";
import { RiskyLines } from "@/components/risky-lines";
import { ActionLabel, FilePath, RichText, SimpleMarkdown } from "@/components/rich-text";
import { IdChip, queueNote, Spinner, StageList } from "@/components/working";

type PublicationApproval = { result_revision: number };
type PublicationWaiver = { check_index: number; check_id: string; reason: string };
type PublicationTarget = {
  sha256: string;
  commit_sha: string;
  destination: { repository_id: number; base_branch: string; head_branch: string };
  // AI-written text the approval covers; absent for older candidates.
  publication?: { commit_message: string; pull_request_title: string; pull_request_body: string } | null;
};

type CandidateResult = {
  id: string;
  revision: number;
  sha256: string;
  approved_plan: { revision: number };
  diff: string;
  review?: {
    files: { path: string; action: string; diff_line: number | null }[];
    criteria: { id: string; description: string; passing_checks: string[] }[];
    routes_to_review: { path: string; route: string; diff_line: number }[];
  } | null;
  publication_target: PublicationTarget | null;
  publication_approval: PublicationApproval | null;
  publication_waivers?: PublicationWaiver[];
  publication: { status: "branch_pushed" } | { status: "draft_opened"; number: number; url: string } | null;
  validation: {
    check_id: string;
    paths: string[];
    required: boolean;
    status: string;
    exit_code: number | null;
    output: string;
    reason: string | null;
  }[];
};

// The worker's stages, shown as a live list. Generation runs before review; publishing after it.
const GENERATION_STEPS = [
  { key: "queued", label: "Verify the plan approval" },
  { key: "generating", label: "Generate the change" },
  { key: "validating", label: "Run the checks in the sandbox" },
  { key: "preparing", label: "Prepare the commit for review" },
];
// After failed checks the worker makes one repair; it gets its own steps instead of going back.
const REPAIR_STEPS = [
  { key: "queued", label: "Verify the plan approval" },
  { key: "first", label: "Generate the change" },
  { key: "checked", label: "Run the checks: a check failed", warn: true },
  { key: "generating", label: "Fix the failing checks" },
  { key: "validating", label: "Run the checks again" },
  { key: "preparing", label: "Prepare the commit for review" },
];
const PUBLICATION_STEPS = [
  { key: "push", label: "Push the new branch" },
  { key: "open", label: "Open the draft pull request" },
];

const activeMessages = {
  queued: "Waiting for the worker to verify the plan approval.",
  generating: "Generating the candidate patch.",
  validating: "Running validation checks.",
  preparing: "Preparing the commit for review.",
  publishing: "Publishing the draft PR.",
};

type CandidateProgress = {
  status: keyof typeof activeMessages | "idle" | "failed";
  message: string | null;
  // True while the worker repairs a change whose checks failed, with the safe reason.
  repair?: boolean;
  repair_reason?: string | null;
  result: CandidateResult | null;
  // Runs the worker takes before this one while it waits in the queue.
  runs_ahead?: number | null;
  // Why a failed step stopped, when it has its own explanation.
  stop_code?: string | null;
};

// Polling retries this many failed updates in a row before it waits for "Try again".
const MAX_FAILED_POLLS = 5;

type RunTimeline = { summary: { repository_id: number; base_branch: string }; task_text: string };

/** After the base branch moved, the same task has to start again on the current branch. */
function SimilarTaskLink({ runId }: { runId: string }) {
  const [href, setHref] = useState<string | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    request<RunTimeline>(`runs/${runId}/timeline`, {
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(7000)]),
    }).then((detail) => {
      if (!controller.signal.aborted) setHref(similarTaskHref(detail.summary, detail.task_text));
    }).catch(() => {
      if (!controller.signal.aborted) setHref(`/runs/${runId}`); // The run page offers the same link.
    });
    return () => controller.abort();
  }, [runId]);
  return href && <p className="similar-task"><Link className="repository-check" href={href}>Start a similar task</Link></p>;
}

export function FailedChecksNotice() {
  return <p className="repair-reason" role="status">Some checks failed. Review the output and diff before approving publication.</p>;
}

export function CandidateResultPanel({ runId }: { runId: string }) {
  const [progress, setProgress] = useState<CandidateProgress | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [approving, setApproving] = useState(false);
  const [approvalError, setApprovalError] = useState<string | null>(null);
  const [waiverReasons, setWaiverReasons] = useState<Record<number, string>>({});
  const [waiving, setWaiving] = useState<number | null>(null);
  const [publisherAvailable, setPublisherAvailable] = useState(true);
  const pending = useRef<AbortController | null>(null);
  const lastResponse = useRef<string | null>(null);
  const unchanged = useRef(0);
  const failures = useRef(0);
  const loadResult = useCallback(async () => {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    try {
      const saved = await request<CandidateProgress>(`runs/${runId}/result?progress=true`, {
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(65000)]),
      });
      if (!controller.signal.aborted) {
        const signature = JSON.stringify(saved);
        unchanged.current = nextUnchanged(lastResponse.current, signature, unchanged.current);
        lastResponse.current = signature;
        failures.current = 0;
        setProgress(saved);
        setLoadError(null);
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      failures.current += 1;
      unchanged.current += 1; // Wait longer before each retry.
      setLoadError(error instanceof DOMException && error.name === "TimeoutError"
        ? "Loading the result timed out."
        : error instanceof Error ? error.message : "Could not load the saved result.");
    } finally {
      pending.current = null;
    }
  }, [runId]);

  async function tryAgain() {
    setRetrying(true);
    setApprovalError(null);
    failures.current = 0;
    await loadResult();
    setRetrying(false);
  }

  useEffect(() => {
    const initial = window.setTimeout(loadResult, 0);
    return () => {
      window.clearTimeout(initial);
      pending.current?.abort();
    };
  }, [loadResult]);

  useEffect(() => {
    const controller = new AbortController();
    request<{ publication_worker_available?: boolean }>("capabilities", {
      signal: AbortSignal.any([controller.signal, AbortSignal.timeout(7000)]),
    }).then((capabilities) => {
      if (!controller.signal.aborted) setPublisherAvailable(capabilities.publication_worker_available !== false);
    }).catch(() => undefined); // The notice is advisory; approval itself is unaffected.
    return () => controller.abort();
  }, []);

  const status = progress?.status;
  useEffect(() => {
    if (!status || status === "idle" || status === "failed" || approving) return;
    let timer: number;
    let stopped = false;
    // Poll every 4 s while progress changes, backing off to 15 s while it stays the same. A busy
    // queue can take a while, so polling never gives up; a hidden tab skips its requests and
    // checks at once when it is shown again. A failed update is retried a few times.
    const schedule = (delay = pollDelay(4000, unchanged.current)) => {
      if (failures.current >= MAX_FAILED_POLLS) return;
      timer = window.setTimeout(async () => {
        if (!document.hidden && !pending.current) await loadResult();
        if (!stopped) schedule(); // A request still in flight when the effect ended stops here.
      }, delay);
    };
    const shown = () => {
      if (document.hidden) return;
      window.clearTimeout(timer);
      unchanged.current = 0;
      failures.current = 0;
      schedule(0);
    };
    schedule();
    document.addEventListener("visibilitychange", shown);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", shown);
    };
  }, [status, loadError, approving, loadResult]);

  async function approvePublication(result: CandidateResult) {
    if (pending.current || !result.publication_target || result.publication_approval) return;
    const controller = new AbortController();
    pending.current = controller;
    setApproving(true);
    setApprovalError(null);
    try {
      const approval = await request<PublicationApproval>(`runs/${runId}/result/approve`, {
        method: "POST",
        headers: { "X-Refactra-CSRF": "1" },
        body: JSON.stringify({ result_id: result.id, target_sha256: result.publication_target.sha256 }),
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(65000)]),
      });
      if (!controller.signal.aborted) {
        setProgress({ status: "publishing", message: null,
          result: { ...result, publication_approval: approval } });
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        setApprovalError(error instanceof Error ? error.message : "Could not record publication approval.");
      }
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setApproving(false);
    }
  }

  async function waiveCheck(result: CandidateResult, index: number) {
    const reason = (waiverReasons[index] ?? "").trim();
    if (pending.current || !reason) return;
    const controller = new AbortController();
    pending.current = controller;
    setWaiving(index);
    setApprovalError(null);
    try {
      const waiver = await request<PublicationWaiver>(`runs/${runId}/result/waivers`, {
        method: "POST",
        headers: { "X-Refactra-CSRF": "1" },
        body: JSON.stringify({ result_id: result.id, result_sha256: result.sha256, check_index: index, reason }),
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(65000)]),
      });
      if (!controller.signal.aborted) {
        setProgress((current) => current?.result?.id === result.id ? { ...current, result: {
          ...current.result,
          publication_waivers: [...(current.result.publication_waivers ?? []), waiver],
        } } : current);
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        setApprovalError(error instanceof Error ? error.message : "Could not record the waiver.");
      }
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setWaiving(null);
    }
  }

  const result = progress?.result;
  const target = result?.publication_target;
  const publication = result?.publication;
  const waivers = result?.publication_waivers ?? [];
  const waiverFor = (index: number, checkId: string) =>
    waivers.find((waiver) => waiver.check_index === index && waiver.check_id === checkId);
  // Required checks that could not run block publication until the owner waives each one.
  const unwaived = result?.validation.filter((check, index) =>
    check.required && check.status === "UNAVAILABLE" && !waiverFor(index, check.check_id)).length ?? 0;
  const retryLabel = (label: string) => retrying ? <><Spinner />Loading…</> : label;
  const hasFailedChecks = result?.validation.some((check) => check.status === "FAILED");
  const canWaive = status === "idle" && Boolean(target) && !result?.publication_approval && !publication;
  const activity = status && status !== "failed" && status !== "idle" ? activeMessages[status] : null;
  return (
    <section className="saved-run candidate" aria-labelledby="candidate-result-title">
      <h4 id="candidate-result-title" className="candidate-title">Candidate result</h4>
      {!progress && !loadError && <><p className="sr-only" role="status">Loading saved result…</p>
        <div className="skeleton-list" aria-hidden="true"><span /><span /></div></>}
      {status === "idle" && !result && <p className="plan-muted" role="status">No validated candidate has been saved for this run yet.</p>}
      {activity && (status === "publishing"
        ? <StageList steps={PUBLICATION_STEPS} current={publication?.status === "branch_pushed" ? "open" : "push"} />
        : progress?.repair ? <>
          <StageList key="repair" steps={REPAIR_STEPS} current={status ?? "generating"} />
          {progress.repair_reason && <p className="repair-reason"><RichText text={progress.repair_reason} /></p>}
        </> : <StageList steps={GENERATION_STEPS} current={status ?? "queued"} />)}
      {activity && queueNote(progress?.runs_ahead) && <p className="queue-note">{queueNote(progress?.runs_ahead)}</p>}
      {loadError && <div className="error-box">
        <p role="alert">{loadError}</p>
        <button type="button" onClick={tryAgain} disabled={retrying}>{retryLabel("Try again")}</button>
      </div>}
      {status === "failed" && <p className="error-box" role="alert">{progress?.message}</p>}
      {status === "failed" && progress?.stop_code === "publication_base_moved" && <SimilarTaskLink runId={runId} />}
      {result && <div className="appear">
        <div className="plan-meta">
          <span className="plan-revision">Result revision {result.revision} · from plan revision {result.approved_plan.revision}</span>
          <IdChip label="SHA-256" value={result.sha256} />
        </div>

        <div className="plan-section">
          <h4>Checks</h4>
          {hasFailedChecks && <FailedChecksNotice />}
          <ul className="plan-rows">{result.validation.map((check, index) => {
            const waiver = waiverFor(index, check.check_id);
            const reasonId = `waiver-reason-${index}`;
            const passed = check.status === "PASSED";
            return <li key={index}>
              <div className="plan-row-head">
                {passed ? <CheckCircleFillIcon size={16} className="tone-success" aria-hidden="true" />
                  : check.status === "FAILED" ? <AlertIcon size={16} className="tone-attention" aria-hidden="true" />
                  : <SkipIcon size={16} className="tone-attention" aria-hidden="true" />}
                <code className="inline-code">{check.check_id}</code>
                <span className={`label ${passed ? "label-success" : "label-attention"}`}>
                  {check.status.charAt(0) + check.status.slice(1).toLowerCase()}</span>
                <span className="plan-muted">{check.required ? "Required" : "Optional"}
                  {check.exit_code !== null && <> · exit code {check.exit_code}</>}</span>
              </div>
              {check.paths.length > 0 && <div className="plan-files">{check.paths.map((path) => <FilePath key={path} path={path} />)}</div>}
              {check.reason && <p><RichText text={check.reason} /></p>}
              {check.output && <details className="check-output">
                <summary>Show output</summary>
                <pre>{check.output}</pre>
              </details>}
              {waiver && <p className="saved-note" role="status"><CheckCircleFillIcon size={16} aria-hidden="true" />Waived by the owner: {waiver.reason}</p>}
              {!waiver && check.required && check.status === "UNAVAILABLE" && canWaive && <div className="waiver-form">
                <label htmlFor={reasonId}>Reason to publish without check {index + 1}</label>
                <textarea id={reasonId} maxLength={500} rows={2} value={waiverReasons[index] ?? ""}
                  onChange={(event) => setWaiverReasons((reasons) => ({ ...reasons, [index]: event.target.value }))} />
                <button className="repository-check" type="button" onClick={() => waiveCheck(result, index)}
                  disabled={!(waiverReasons[index] ?? "").trim() || waiving !== null || approving}>
                  {waiving === index ? <><Spinner />Recording waiver…</> : `Waive check ${index + 1}`}
                </button>
              </div>}
            </li>;
          })}</ul>
        </div>

        {result.review && <>
          <div className="plan-section">
            <h4>Files in the change</h4>
            <ul className="plan-rows">{result.review.files.map((file) => <li key={file.path}>
              <div className="plan-row-head">
                <ActionLabel action={file.action} /><FilePath path={file.path} />
                <span className={file.diff_line === null ? "label label-attention" : "plan-muted"}>
                  {file.diff_line === null ? "No change in diff" : `diff line ${file.diff_line}`}</span>
              </div>
            </li>)}</ul>
          </div>
          <div className="plan-section">
            <h4>Acceptance criteria</h4>
            <ul className="plan-rows plan-criteria">{result.review.criteria.map((criterion) => <li key={criterion.id}>
              <span className="ref-chip">{criterion.id}</span>
              <div>
                <p><RichText text={criterion.description} /></p>
                <span className={`label coverage ${criterion.passing_checks.length ? "label-success" : "label-quiet"}`}>
                  {criterion.passing_checks.length ? `Verified by ${criterion.passing_checks.join(", ")}` : "Not verified by a check"}</span>
              </div>
            </li>)}</ul>
          </div>
          {result.review.routes_to_review.length > 0 && <div className="plan-section">
            <h4>New routes to review</h4>
            <ul className="plan-rows">{result.review.routes_to_review.map((route) => <li key={`${route.path}:${route.diff_line}`}>
              <div className="plan-row-head"><code className="inline-code">{route.route}</code><FilePath path={route.path} />
                <span className="plan-muted">diff line {route.diff_line}</span></div>
            </li>)}</ul>
          </div>}
        </>}

        <RiskyLines diff={result.diff} />
        <div className="plan-section">
          <h4>The change</h4>
          <DiffView diff={result.diff} />
        </div>
      </div>}

      {result && <div className="publish-block">
        {target && <>
          <div className="plan-section">
            <h4>Pull request</h4>
            <div className="pr-preview">
              {target.publication && <p className="pr-title"><GitPullRequestDraftIcon size={16} aria-hidden="true" />
                <RichText text={target.publication.pull_request_title} /></p>}
              <div className="pr-branches">
                <span className="id-chip"><GitBranchIcon size={12} aria-hidden="true" /><code>{target.destination.head_branch}</code></span>
                <ArrowRightIcon size={12} aria-hidden="true" className="tone-muted" />
                <span className="id-chip"><GitBranchIcon size={12} aria-hidden="true" /><code>{target.destination.base_branch}</code></span>
                <IdChip label="Commit" value={target.commit_sha} />
              </div>
              {target.publication && <>
                <div className="pr-body"><SimpleMarkdown text={target.publication.pull_request_body} /></div>
                <details className="check-output">
                  <summary>Commit message</summary>
                  <div className="commit-message">
                    <p className="commit-subject">{target.publication.commit_message.split("\n")[0]}</p>
                    {target.publication.commit_message.split("\n").slice(1).join("\n").trim() &&
                      <p className="commit-body">{target.publication.commit_message.split("\n").slice(1).join("\n").trim()}</p>}
                  </div>
                </details>
              </>}
            </div>
          </div>
        </>}
        {publication?.status === "branch_pushed" && status !== "publishing" && <p role="status">Branch pushed.</p>}
        {publication?.status === "draft_opened" && <div className="success-card appear">
          <span className="success-icon pop" aria-hidden="true"><CheckCircleFillIcon size={24} /></span>
          <div>
            <p role="status"><strong>Draft PR opened.</strong></p>
            <p className="success-detail"><GitPullRequestDraftIcon size={16} aria-hidden="true" />
              Review and merge it on GitHub whenever you are ready.</p>
          </div>
          <a className="primary-link" href={publication.url} target="_blank" rel="noopener noreferrer">
            View draft PR #{publication.number} on GitHub<LinkExternalIcon size={16} aria-hidden="true" />
          </a>
        </div>}
        {status === "idle" && !publication && (result.publication_approval ? (
          <p className="saved-note appear" role="status"><CheckCircleFillIcon size={16} aria-hidden="true" className="pop" />
            Publication approved for result revision {result.publication_approval.result_revision}.</p>
        ) : target ? <div className="approve-bar">
          <div>
            <p role="status"><strong>Candidate ready for review.</strong></p>
            <p className="plan-muted">Approving pushes the new branch and opens a draft pull request. Nothing is merged.
              Your repository&apos;s CI then runs this change with the repository&apos;s secrets, so approve only code you have read.</p>
            {unwaived > 0 && <p className="plan-muted">Waive each required check that could not run before approving publication.</p>}
            {!publisherAvailable && <p className="plan-muted">No publication worker is running. An approval waits in the queue until one starts.</p>}
          </div>
          <button className="primary-button generate-button" type="button" onClick={() => approvePublication(result)}
            disabled={approving || waiving !== null || unwaived > 0 || Boolean(loadError)}>
            {approving ? <><Spinner />Recording approval…</> : "Approve publication"}
          </button>
        </div> : <p className="plan-muted">Publication target has not been prepared.</p>)}
        {approvalError && <div className="error-box">
          <p role="alert">{approvalError}</p>
          <button type="button" onClick={tryAgain} disabled={retrying}>{retryLabel("Load the latest result")}</button>
        </div>}
      </div>}
    </section>
  );
}
