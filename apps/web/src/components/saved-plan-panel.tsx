"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { ApiError, isSignedOut, request } from "@/lib/api";
import { MAX_FAILED_POLLS, nextUnchanged, pollDelay } from "@/lib/polling";
import { similarTaskLink } from "@/lib/similar-task";
import { CandidateSections } from "./candidate-result-panel";
import { CommentDiscussionIcon } from "@primer/octicons-react";
import type { Detail, PlanUpdate } from "@/components/run-detail";
import { formatDate } from "@/components/run-history";
import { RunSection, revealSection, useRunMoved, useSection, useTellRuns, type SectionTone } from "@/components/run-section";
import { ActionLabel, FilePath, RichText } from "@/components/rich-text";
import { SignInAgain, useSession } from "@/components/site-shell";
import { IdChip, Spinner, Working } from "@/components/working";

type ApprovalReceipt = { revision: number };
type PlanWrite = "approval" | "feedback";

type SavedPlan = {
  artifact: { id: string; revision: number; sha256: string };
  approval: ApprovalReceipt | null;
  feedback_status?: "pending" | "failed" | "unchanged" | null;
  feedback_error?: string | null;
  readiness: { unsupported_check_ids: string[]; scope_errors: string[];
    outcome?: "ready" | "needs_clarification" | "unsupported" };
  content: {
    summary: string;
    changes: { path: string; action: string; intent: string }[];
    acceptance_criteria: { id: string; description: string }[];
    requested_files?: Record<string, string>;
    validation_checks: { check_id: string; required: boolean; paths: string[]; criteria_ids: string[] }[];
    preserve_behavior: string[];
    assumptions: string[];
    blocking_questions: string[];
  };
};

type PlanState =
  | { status: "idle" | "pending" | "missing" }
  | { status: "loaded"; plan: SavedPlan }
  | { status: "failed"; message: string };

/** What the owner typed under a plan, with the plan it was sent for until a new revision answers it. */
type Draft = { notes: string; answers: Record<string, string>; sentFor?: string };
const EMPTY_DRAFT: Draft = { notes: "", answers: {} };

function PlanNotes({ title, entries }: { title: string; entries: string[] }) {
  return (
    <div className="plan-section">
      <h4>{title}</h4>
      {entries.length ? <ul className="plan-notes">{entries.map((entry, index) => <li key={index}><RichText text={entry} /></li>)}</ul>
        : <p className="plan-muted">None recorded.</p>}
    </div>
  );
}

/** What the owner asked for before each new revision, so it stays in view after the plan changes. */
function PlanUpdates({ updates }: { updates: PlanUpdate[] }) {
  return (
    <div className="asked">
      <h4><CommentDiscussionIcon size={16} aria-hidden="true" />
        {updates.length === 1 ? "The change you asked for" : "Changes you asked for"}</h4>
      <ul>{updates.map((update, index) => <li key={index}>
        <p className="plan-muted">On revision {update.revision} · {formatDate(update.at)}</p>
        {update.notes && <p>{update.notes}</p>}
        {update.answers.map(({ question, answer }) => <div key={question}>
          <p className="plan-muted">{question}</p><p>{answer}</p>
        </div>)}
      </li>)}</ul>
    </div>
  );
}

/** The run in three sections that open on demand: the plan, the result, and the pull request. */
export function SavedPlanPanel({ runId, detail }: { runId: string; detail: Detail | null }) {
  const { ended } = useSession();
  const [state, setState] = useState<PlanState>({ status: "idle" });
  // Checks that failed in a row. Whatever is on screen stays, and the owner hears of it once they keep failing.
  const [failed, setFailed] = useState<{ count: number; message: string } | null>(null);
  const [retrying, setRetrying] = useState(false);
  const [writing, setWriting] = useState<PlanWrite | null>(null);
  const [writeError, setWriteError] = useState<{ message: string; conflict?: boolean } | null>(null);
  const [draft, setDraft] = useState(EMPTY_DRAFT);
  const [heldBack, setHeldBack] = useState(false); // Approving waits for a decision on typed changes.
  const [arrivals, setArrivals] = useState(0); // Plans the owner asked this page for.
  const approveButton = useRef<HTMLButtonElement>(null);
  const pending = useRef<AbortController | null>(null);
  const checking = useRef<AbortController | null>(null);
  useEffect(() => () => { pending.current?.abort(); checking.current?.abort(); }, []);
  const plan = state.status === "loaded" ? state.plan : null;
  const revising = plan?.feedback_status === "pending";
  const blockers = plan ? [
    ...(plan.content.blocking_questions.length ? ["Resolve the blocking questions."] : []),
    ...(!plan.content.changes.length ? ["Approval requires a plan with proposed changes."] : []),
    ...(plan.readiness.scope_errors ?? []),
  ] : [];
  const canApprove = plan?.approval === null && !revising && blockers.length === 0;
  const [approvedHere, setApprovedHere] = useState(false);
  const answers = plan?.content.blocking_questions.map((question) => draft.answers[question]?.trim() ?? "") ?? [];
  const typed = Boolean(draft.notes.trim() || answers.some(Boolean));
  const unsent = typed && (!draft.sentFor || plan?.feedback_status === "failed");
  // A new revision answers what was sent from here, so the form starts over. Text not sent yet stays for the new plan.
  if (plan && draft.sentFor && draft.sentFor !== plan.artifact.id) {
    setDraft(EMPTY_DRAFT);
    setArrivals((count) => count + 1);
  }

  /** Loads the saved plan and says whether the server answered. A `quiet` check is tried again before its failure shows. */
  const loadPlan = useCallback(async (quiet = false) => {
    if (pending.current || (quiet && checking.current)) return false;
    checking.current?.abort();
    const controller = new AbortController();
    checking.current = controller;
    const show = (next: PlanState) => {
      setState(next);
      setFailed(null);
      setWriteError(null);
      return true;
    };
    try {
      const plan = await request<SavedPlan>(`runs/${runId}/plan`, {
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(65000)]),
      });
      return !controller.signal.aborted && show({ status: "loaded", plan });
    } catch (error) {
      if (controller.signal.aborted || isSignedOut(error)) return false;
      const message = error instanceof Error ? error.message : "Could not load the saved plan.";
      const code = error instanceof ApiError ? error.code : undefined;
      if (code === "plan_pending") return show({ status: "pending" });
      if (code === "plan_not_found") return show({ status: "missing" });
      if (code === "plan_generation_failed") return show({ status: "failed", message });
      setFailed((current) => ({ count: quiet ? (current?.count ?? 0) + 1 : MAX_FAILED_POLLS, message }));
      return false;
    } finally {
      if (checking.current === controller) checking.current = null;
    }
  }, [runId]);

  async function tryAgain() {
    setRetrying(true);
    if (await loadPlan()) setArrivals((count) => count + 1);
    setRetrying(false);
  }

  const lastState = useRef<string | null>(null);
  const unchangedPolls = useRef(0);
  useEffect(() => {
    const due = failed ? failed.count < MAX_FAILED_POLLS : state.status === "idle" || state.status === "pending" || revising;
    if (!due || ended || writing) return;
    // Poll every 2.5 s while the plan changes, backing off to 15 s while it stays the same or cannot be checked.
    const signature = JSON.stringify(state);
    unchangedPolls.current = nextUnchanged(lastState.current, signature, unchangedPolls.current);
    lastState.current = signature;
    const first = state.status === "idle";
    const timer = window.setTimeout(() => void loadPlan(!first), first ? 0 : pollDelay(2500, unchangedPolls.current));
    return () => window.clearTimeout(timer);
  }, [loadPlan, revising, state, failed, ended, writing]);

  // An approved plan never changes. Until then the run may move on elsewhere, or save its first plan.
  useRunMoved(detail, () => { if (!plan?.approval) void loadPlan(true); });
  useTellRuns(state.status === "idle" || revising ? null
    : [state.status, plan?.artifact.revision, plan?.feedback_status, Boolean(plan?.approval)].join(" "));
  useEffect(() => { if (approvedHere) revealSection("result"); }, [approvedHere]);
  // The button that asked for this plan is gone or was disabled, which drops the keyboard's place on the page.
  // Someone who went on to another part of the page is left alone.
  useEffect(() => {
    const focused = document.activeElement;
    if (arrivals && (!focused || focused === document.body || focused.closest("#run-plan"))) revealSection("plan");
  }, [arrivals]);

  async function writePlan(kind: PlanWrite, reviewedPlan: SavedPlan, body: object) {
    if (pending.current) return;
    checking.current?.abort(); // A quiet check must not swallow the click, and this answer is newer.
    const controller = new AbortController();
    pending.current = controller;
    setWriting(kind);
    setWriteError(null);
    try {
      const path = `runs/${runId}/plan`;
      const options = {
        method: "POST",
        headers: { "X-Refactra-CSRF": "1" },
        body: JSON.stringify(body),
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(65000)]),
      };
      const saved = kind === "approval"
        ? { ...reviewedPlan, approval: await request<ApprovalReceipt>(`${path}/approve`, options) }
        : await request<SavedPlan>(path, options);
      if (!controller.signal.aborted) {
        setState({ status: "loaded", plan: saved });
        setFailed(null);
        if (kind === "approval") {
          setOpen(false);
          setApprovedHere(true);
        } else setDraft((current) => ({ ...current, sentFor: reviewedPlan.artifact.id }));
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      const message = error instanceof ApiError && error.code === "invalid_request"
        ? "The plan request was invalid. Try again."
        : error instanceof Error ? error.message : "Could not record the plan change.";
      setWriteError({ message, conflict: error instanceof ApiError && error.status === 409 });
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setWriting(null);
    }
  }

  function edit(change: Partial<Draft>) {
    setDraft((current) => ({ ...current, ...change, sentFor: undefined }));
    setHeldBack(false);
  }

  function sendFeedback() {
    if (!plan || plan.approval || revising) return;
    setHeldBack(false);
    if (!typed) {
      setWriteError({ message: "Answer a question or describe a change." });
      return;
    }
    void writePlan("feedback", plan, { expected_revision: plan.artifact.revision, notes: draft.notes.trim(), answers });
  }

  function approvePlan() {
    if (!plan || !canApprove) return;
    if (unsent) { setHeldBack(true); return; }
    const { id, revision, sha256 } = plan.artifact;
    void writePlan("approval", plan, { plan_id: id, revision, sha256 });
  }

  const problem = failed && failed.count >= MAX_FAILED_POLLS ? failed.message : null;
  const loading = !problem && (state.status === "idle" || (state.status === "missing" && (!detail || detail.partial)));
  const preparing = state.status === "pending" || (state.status === "missing" && detail?.summary.stage === "analyzing");
  const updates = detail?.plan_updates ?? [];
  const [tone, status] = ((): [SectionTone, string] => {
    if (problem && (preparing || revising)) return ["warn", "Could not check for progress"];
    if (!plan) return loading ? ["busy", "Loading…"] : preparing ? ["busy", "Writing the plan…"]
      : ["warn", problem ? "Could not load the plan" : state.status === "failed" ? "No plan could be written" : "No plan was saved"];
    const name = `Revision ${plan.artifact.revision}`;
    if (plan.approval) return ["ok", `${name} approved`];
    if (revising) return ["busy", "Updating the plan"];
    if (plan.feedback_status === "failed") return ["warn", `${name} could not be updated`];
    if (plan.content.blocking_questions.length) return ["turn", `${name} needs your answer`];
    if (!plan.content.changes.length) return ["warn", `${name} proposes no changes`];
    return ["turn", blockers.length ? `${name} cannot be approved yet` : `${name} is waiting for your approval`];
  })();
  const yourTurn = plan?.approval === null && !revising;
  const [open, setOpen] = useSection(yourTurn ? `revision ${plan.artifact.revision}` : tone === "warn" ? "problem" : null);
  const retryButton = (label: string) => <button type="button" onClick={tryAgain} disabled={retrying || writing !== null}>
    {retrying ? <><Spinner />Loading…</> : label}</button>;
  const checkProblem = problem && <div className="error-box"><p role="alert">{problem}</p>{retryButton("Retry plan lookup")}</div>;

  return <>
    <RunSection id="plan" title="Plan" tone={tone} yourTurn={yourTurn} open={open} onToggle={() => setOpen(!open)}
      status={plan && updates.length ? `${status} · you asked for ${updates.length === 1 ? "1 change" : `${updates.length} changes`}` : status}>
      {loading && <div className="skeleton-list" aria-hidden="true"><span /><span /></div>}
      {preparing && <Working title="Writing the plan" detail="Turning the analysis into steps, checks and the files to change." />}
      {!plan && checkProblem}
      {state.status === "missing" && !problem && !loading && !preparing && <>
        <p role="status">No plan has been saved for this run yet.</p>
        <button className="repository-check" type="button" onClick={tryAgain} disabled={retrying}>Retry plan lookup</button>
      </>}
      {state.status === "failed" && <>
        <p className="error-box" role="alert">{detail?.summary.stop_reason ?? state.message}</p>
        {detail && !detail.partial && <p className="similar-task">
          <Link className="repository-check" {...similarTaskLink(detail.summary, detail.task_text)}>Start a similar task</Link></p>}
      </>}
      {plan && <>
        {updates.length > 0 && <PlanUpdates updates={updates} />}
        <PlanReview plan={plan} />
        {plan.approval === null && <div className="saved-run">
          <form onSubmit={(event) => { event.preventDefault(); sendFeedback(); }}>
            <fieldset disabled={writing !== null || revising}>
              <legend>Request changes</legend>
              {plan.content.blocking_questions.length > 0 && <h4>Blocking questions</h4>}
              {plan.content.blocking_questions.map((question, i) => <label key={i}>
                {question}<textarea rows={2} maxLength={1000} value={draft.answers[question] ?? ""}
                  onChange={(event) => edit({ answers: { ...draft.answers, [question]: event.target.value } })} />
              </label>)}
              <label>Changes you want<textarea rows={3} maxLength={2000} value={draft.notes}
                onChange={(event) => edit({ notes: event.target.value })} /></label>
              <button className="repository-check" type="submit">{revising && <Spinner />}Update plan</button>
            </fieldset>
          </form>
          {revising && <Working title="Updating the plan" detail="Applying your feedback to a new revision." />}
          {plan.feedback_status === "failed" && <p className="error-box" role="alert">{plan.feedback_error ?? "The worker could not update the plan. Revise your feedback and try again."}</p>}
          {plan.feedback_status === "unchanged" && <p role="status">The worker returned the same plan.</p>}
          {checkProblem}
          {writeError && <div className="error-box">
            <p role="alert">{writeError.message}{ended && <> <SignInAgain /></>}</p>
            {writeError.conflict && retryButton("Load the latest plan")}
          </div>}
          {heldBack && unsent && <div className="error-box">
            <p role="alert">The changes you typed were not sent, and approving would leave them out. Send them to get an
              updated plan, or clear them to approve this one.</p>
            <div className="run-actions">
              <button type="button" onClick={sendFeedback}>Send the changes</button>
              <button type="button" onClick={() => { edit(EMPTY_DRAFT); approveButton.current?.focus(); }}>Clear the changes</button>
            </div>
          </div>}
          {plan.content.changes.length > 0 && <div className="approve-bar">
            <div id="plan-approval-hint">
              {revising ? <p>Wait for the updated plan before approving.</p> : blockers.length > 0
                ? <ul>{blockers.map((reason) => <li key={reason}>{reason}</li>)}</ul>
                : <p>Approval locks this saved revision.</p>}
            </div>
            <button ref={approveButton} className="primary-button generate-button" type="button" onClick={approvePlan}
              aria-describedby="plan-approval-hint" disabled={!canApprove || writing !== null}>
              {writing === "approval" ? <><Spinner />Recording approval…</> : `Approve plan revision ${plan.artifact.revision}`}
            </button>
          </div>}
        </div>}
      </>}
    </RunSection>
    <CandidateSections runId={runId} detail={detail} approvedHere={approvedHere}
      approved={plan ? plan.approval !== null : loading ? null : false} />
  </>;
}

function PlanReview({ plan: { artifact, approval, content, readiness } }: { plan: SavedPlan }) {
  const outcome = { ready: "Ready for review", needs_clarification: "Needs clarification", unsupported: "Unsupported" };
  const tone = { ready: "label-success", needs_clarification: "label-attention", unsupported: "label-danger" };
  // The patch check only shows that the change applies, so it covers no criteria.
  const covers = (check: { check_id: string; criteria_ids: string[] }) => check.check_id === "repository.patch" ? [] : check.criteria_ids;
  const checked = new Set(content.validation_checks.flatMap(covers));
  // Keyed by revision so each new plan revision slides in.
  return (
    <div className="plan-review appear" key={artifact.revision}>
      <div className="plan-meta">
        {!approval && readiness.outcome && (readiness.outcome !== "unsupported" || content.changes.length > 0) &&
          <span className={`label ${tone[readiness.outcome]}`}>{outcome[readiness.outcome]}</span>}
        <span className="plan-revision" aria-live="polite">Revision {artifact.revision}</span>
        <IdChip label="SHA-256" value={artifact.sha256} />
      </div>
      <p className="plan-summary"><RichText text={content.summary} /></p>
      {content.requested_files && Object.keys(content.requested_files).length > 0 &&
        <div className="plan-section"><h4>Files you asked for</h4>
          <ul className="plan-rows">{Object.entries(content.requested_files).map(([path, action]) => (
            <li key={path}><div className="plan-row-head"><ActionLabel action={action} /><FilePath path={path} /></div></li>
          ))}</ul>
        </div>}
      <div className="plan-section">
        <h4>Proposed changes</h4>
        {!content.changes.length && <p className="plan-muted">No changes proposed.</p>}
        <ul className="plan-rows">{content.changes.map((change) => (
          <li key={change.path}>
            <div className="plan-row-head"><ActionLabel action={change.action} /><FilePath path={change.path} /></div>
            <p><RichText text={change.intent} /></p>
          </li>
        ))}</ul>
      </div>
      <PlanNotes title="Behavior to preserve" entries={content.preserve_behavior} />
      <div className="plan-section">
        <h4>Acceptance criteria</h4>
        <ul className="plan-rows plan-criteria">{content.acceptance_criteria.map((criterion) => (
          <li key={criterion.id}>
            <span className="ref-chip">{criterion.id}</span>
            <div>
              <p><RichText text={criterion.description} /></p>
              {!checked.has(criterion.id) && <span className="label coverage label-quiet">No check covers this. Review it yourself</span>}
            </div>
          </li>
        ))}</ul>
      </div>
      <div className="plan-section">
        <h4>Checks Refactra will run</h4>
        {readiness.unsupported_check_ids.length > 0 &&
          <p className="plan-muted">No runner available for {readiness.unsupported_check_ids.join(", ")}</p>}
        <ul className="plan-rows">{content.validation_checks.map((check, index) => (
          <li key={index}>
            <div className="plan-row-head">
              <code className="inline-code">{check.check_id}</code>
              <span className={`label${check.required ? "" : " label-quiet"}`}>{check.required ? "Required" : "Optional"}</span>
              {covers(check).length > 0 && <span className="plan-muted">covers {covers(check).map((id) =>
                <span key={id} className="ref-chip">{id}</span>)}</span>}
            </div>
            {check.paths.length > 0 && <div className="plan-files">{check.paths.map((path) => <FilePath key={path} path={path} />)}</div>}
          </li>
        ))}</ul>
      </div>
      <PlanNotes title="Assumptions" entries={content.assumptions} />
    </div>
  );
}
