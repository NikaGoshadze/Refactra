"use client";

import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError, request } from "@/lib/api";
import { nextUnchanged, pollDelay } from "@/lib/polling";
import { CandidateResultPanel } from "./candidate-result-panel";
import { CheckCircleFillIcon } from "@primer/octicons-react";
import { ActionLabel, FilePath, RichText } from "@/components/rich-text";
import { IdChip, Spinner, Working } from "@/components/working";

type ApprovalReceipt = { revision: number };
type PlanWrite = "approval" | "feedback";

type SavedPlan = {
  artifact: { id: string; revision: number; sha256: string };
  approval: ApprovalReceipt | null;
  feedback_status?: "pending" | "failed" | "unchanged" | null;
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
  | { status: "idle" | "loading" | "pending" | "missing" }
  | { status: "loaded"; plan: SavedPlan }
  | { status: "error"; message: string };

function PlanNotes({ title, entries }: { title: string; entries: string[] }) {
  return (
    <div className="plan-section">
      <h4>{title}</h4>
      {entries.length ? <ul className="plan-notes">{entries.map((entry, index) => <li key={index}><RichText text={entry} /></li>)}</ul>
        : <p className="plan-muted">None recorded.</p>}
    </div>
  );
}

export function SavedPlanPanel({ runId }: { runId: string }) {
  const [state, setState] = useState<PlanState>({ status: "idle" });
  const [writing, setWriting] = useState<PlanWrite | null>(null);
  const [writeError, setWriteError] = useState<{ kind: PlanWrite; message: string } | null>(null);
  const pending = useRef<AbortController | null>(null);
  useEffect(() => () => pending.current?.abort(), []);
  const plan = state.status === "loaded" ? state.plan : null;
  const revising = plan?.feedback_status === "pending";
  const blockers = plan ? [
    ...(plan.content.blocking_questions.length ? ["Resolve the blocking questions."] : []),
    ...(!plan.content.changes.length ? ["Approval requires a plan with proposed changes."] : []),
    ...(plan.readiness.scope_errors ?? []),
  ] : [];
  const canApprove = plan?.approval === null && !revising && blockers.length === 0;

  const loadPlan = useCallback(async (background = false) => {
    if (pending.current) return;
    const controller = new AbortController();
    pending.current = controller;
    if (!background) setState({ status: "loading" });
    setWriteError(null);
    try {
      const plan = await request<SavedPlan>(`runs/${runId}/plan`, {
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(65000)]),
      });
      if (!controller.signal.aborted) setState({ status: "loaded", plan });
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error instanceof ApiError && error.code === "plan_pending") {
        setState({ status: "pending" });
      } else if (error instanceof ApiError && error.code === "plan_not_found") {
        setState({ status: "missing" });
      } else {
        const message = error instanceof DOMException && error.name === "TimeoutError"
          ? "Plan lookup timed out. Try again."
          : error instanceof Error ? error.message : "Could not load the saved plan.";
        setState({ status: "error", message });
      }
    } finally {
      pending.current = null;
    }
  }, [runId]);

  const lastState = useRef<string | null>(null);
  const unchangedPolls = useRef(0);
  useEffect(() => {
    if (state.status !== "idle" && state.status !== "pending" && !revising) return;
    // Poll every 2.5 s while the plan changes, backing off to 15 s while it stays the same.
    const signature = JSON.stringify(state);
    unchangedPolls.current = nextUnchanged(lastState.current, signature, unchangedPolls.current);
    lastState.current = signature;
    const delay = state.status === "idle" ? 0 : pollDelay(2500, unchangedPolls.current);
    const timer = window.setTimeout(() => void loadPlan(revising), delay);
    return () => window.clearTimeout(timer);
  }, [loadPlan, revising, state]);

  async function writePlan(kind: PlanWrite, reviewedPlan: SavedPlan, body: object) {
    if (pending.current) return;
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
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      const message = error instanceof ApiError && error.code === "invalid_request"
        ? "The plan request was invalid. Try again."
        : error instanceof Error ? error.message : "Could not record the plan change.";
      setWriteError({ kind, message });
    } finally {
      pending.current = null;
      if (!controller.signal.aborted) setWriting(null);
    }
  }

  function sendFeedback(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!plan || plan.approval || pending.current || revising) return;
    const fields = new FormData(event.currentTarget);
    const notes = String(fields.get("notes") ?? "").trim();
    const answers = plan.content.blocking_questions.map((_, i) => String(fields.get(`answer-${i}`) ?? "").trim());
    if (!notes && !answers.some(Boolean)) {
      setWriteError({ kind: "feedback", message: "Answer a question or describe a change." });
      return;
    }
    void writePlan("feedback", plan, { expected_revision: plan.artifact.revision, notes, answers });
  }

  function approvePlan() {
    if (!plan || !canApprove) return;
    const { id, revision, sha256 } = plan.artifact;
    void writePlan("approval", plan, { plan_id: id, revision, sha256 });
  }

  return (
    <section className="saved-plan" aria-labelledby="saved-plan-title">
      <h3 id="saved-plan-title">Refactoring plan</h3>
      {(state.status === "missing" || state.status === "error") &&
        <button className="repository-check" type="button" onClick={() => void loadPlan()}>Retry plan lookup</button>}
      {(state.status === "idle" || state.status === "loading" || state.status === "pending") &&
        <Working title="Writing the plan" detail="Turning the analysis into steps, checks and the files to change." />}
      {state.status === "missing" && <p role="status">No plan has been saved for this run yet.</p>}
      {state.status === "error" && <p className="error-box" role="alert">{state.message}</p>}
      {plan && <>
        <PlanReview plan={plan} />
        {plan.approval &&
          <p className="saved-note appear" role="status"><CheckCircleFillIcon size={16} aria-hidden="true" className="pop" />
            Approval recorded for revision {plan.approval.revision}.</p>
        }
        {plan.approval === null && <div className="saved-run">
          <form key={plan.artifact.id} onSubmit={sendFeedback}>
            <fieldset disabled={writing !== null || revising}>
              <legend>Request changes</legend>
              {plan.content.blocking_questions.length > 0 && <h4>Blocking questions</h4>}
              {plan.content.blocking_questions.map((question, i) => <label key={i}>
                {question}<textarea name={`answer-${i}`} rows={2} maxLength={1000} />
              </label>)}
              <label>Changes you want<textarea name="notes" rows={3} maxLength={2000} /></label>
              <button className="repository-check" type="submit">{revising && <Spinner />}Update plan</button>
            </fieldset>
          </form>
          {revising && <Working title="Updating the plan" detail="Applying your feedback to a new revision." />}
          {plan.feedback_status === "failed" && <p role="alert">The worker could not update the plan. Revise your feedback and try again.</p>}
          {plan.feedback_status === "unchanged" && <p role="status">The worker returned the same plan.</p>}
          {writeError?.kind === "feedback" && <p role="alert">{writeError.message}</p>}
          {plan.content.changes.length > 0 && <>
            <div id="plan-approval-hint">
              {revising ? <p>Wait for the updated plan before approving.</p> : blockers.length > 0
                ? <ul>{blockers.map((reason) => <li key={reason}>{reason}</li>)}</ul>
                : <p>Approval locks this saved revision.</p>}
            </div>
            {writeError?.kind === "approval" && <p className="error-box" role="alert">{writeError.message}</p>}
            <button className="repository-check" type="button" onClick={approvePlan}
              aria-describedby="plan-approval-hint" disabled={!canApprove || writing !== null}>
              {writing === "approval" ? <><Spinner />Recording approval…</> : `Approve plan revision ${plan.artifact.revision}`}
            </button>
          </>}
        </div>}
        {plan.approval && <CandidateResultPanel runId={runId} />}
      </>}
    </section>
  );
}

function PlanReview({ plan: { artifact, content, readiness } }: { plan: SavedPlan }) {
  const outcome = { ready: "Ready for review", needs_clarification: "Needs clarification", unsupported: "Unsupported" };
  const tone = { ready: "label-success", needs_clarification: "label-attention", unsupported: "label-danger" };
  // Keyed by revision so each new plan revision slides in.
  return (
    <div className="plan-review appear" key={artifact.revision}>
      <div className="plan-meta">
        {readiness.outcome && (readiness.outcome !== "unsupported" || content.changes.length > 0) &&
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
          <li key={criterion.id}><span className="ref-chip">{criterion.id}</span><p><RichText text={criterion.description} /></p></li>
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
              {check.criteria_ids.length > 0 && <span className="plan-muted">covers {check.criteria_ids.map((id) =>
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
