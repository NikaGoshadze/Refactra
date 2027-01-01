"""Process read-only repository workflow commands."""

from datetime import timedelta
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from refactra.analysis_context import load_analysis_context
from refactra.analysis_request import BudgetExceeded
from refactra.github_app import GitHubAppError
from refactra.models import ModelReservation, Run, RunAnalysisResult, RunCommand, RunEvent
from refactra.openai_analysis import (
    AnalysisProviderError,
    AnalysisResult,
    execute_read_only_analysis,
)
from refactra.refactoring_plan import (
    APPLY_PLAN_APPROVAL,
    GENERATE_PLAN,
    VALIDATE_CANDIDATE,
    PlanContent,
    PlanRevisionConflict,
    approval_command_key,
    approved_file_operation,
    load_approved_plan,
    validation_command_key,
)
from refactra.run_access import RunAccessDenied, authorize_run_repository

WORKFLOW = "repository-v0.1"
GENERATE_CANDIDATE = "GENERATE_CANDIDATE"
ACCESS_RETRY_ATTEMPTS = 3
ACCESS_RETRY_DELAY = timedelta(seconds=15)
ANALYSIS_ACCESS_RETRY = "ANALYSIS_ACCESS_RETRY"
COMMAND_RETRY = "COMMAND_RETRY"  # Steps after the analysis; the payload's code names the step.


def initial_plan_command_key(run_id: UUID) -> str:
    return f"repository:initial-plan:{run_id}"


def candidate_command_key(run_id: UUID, revision: int) -> str:
    return f"repository:candidate-generation:{run_id}:{revision}"


def enqueue_repository_analysis(session: Session, run_id: UUID) -> UUID:
    """Trusted caller must authorize model use for this repository before queuing."""
    run = session.get(Run, run_id, with_for_update=True)
    if run is None or run.workflow_version != WORKFLOW:
        raise ValueError("A repository run is required.")
    key = f"repository:analysis:{run_id}"
    existing = session.scalar(select(RunCommand.id).where(RunCommand.dedupe_key == key))
    if existing is not None:
        return existing
    if run.status != "CREATED" or load_analysis_context(session, run_id) is None:
        raise ValueError("Only a new repository run with saved analysis context can be queued.")
    command = RunCommand(run_id=run_id, dedupe_key=key)
    session.add(command)
    session.flush()
    return command.id


def _claimed_command(session, command_id, worker_id):
    command = session.get(RunCommand, command_id, with_for_update=True)
    if command is None or command.status != "CLAIMED" or command.claimed_by != worker_id:
        return None
    return command


def _retry_later(session, command, code: str, event_type: str = COMMAND_RETRY) -> bool:
    """Queue a claimed command again after a temporary failure; False once its tries are used.

    The caller makes sure that running the step again cannot repeat a model call."""
    if command.attempts >= ACCESS_RETRY_ATTEMPTS:
        return False
    now = session.scalar(select(func.now()))
    command.status = "PENDING"
    command.claimed_by = None
    command.lease_until = None
    command.available_at = now + ACCESS_RETRY_DELAY
    session.add(
        RunEvent(
            run_id=command.run_id,
            event_type=event_type,
            payload={"code": code, "attempt": command.attempts},
        )
    )
    return True


def _finish(
    session,
    command,
    run,
    now,
    *,
    code,
    limit=None,
    result: AnalysisResult | None = None,
    queue_plan=False,
):
    if result is not None:
        session.add(
            RunAnalysisResult(
                run_id=run.id,
                reservation_id=command.id,
                response_id=result.response_id,
                analysis_text=result.text,
            )
        )
    success = result is not None or code == "analysis_ready"
    command.status = "DONE" if success else "FAILED"
    command.completed_at = now
    command.lease_until = None
    if run.status == "FAILED":
        # The run was stopped while the worker was busy, for example because the GitHub App was
        # removed. Keep that reason and start nothing new; a paid result is still saved above.
        return
    if success and queue_plan:
        key = initial_plan_command_key(run.id)
        if session.scalar(select(RunCommand.id).where(RunCommand.dedupe_key == key)) is None:
            session.add(RunCommand(run_id=run.id, kind=GENERATE_PLAN, dedupe_key=key))
    run.status = "NEEDS_HUMAN_REVIEW" if success else "FAILED"
    run.version += 1
    run.updated_at = now
    payload = {"code": code, **({"limit": limit} if limit else {})}
    session.add(RunEvent(run_id=run.id, event_type="RUN_STOPPED", payload=payload))


def _access_outcome(authorize, run: Run) -> str | None:
    """Return None while the run owner keeps access, otherwise a source-free stop code."""
    try:
        authorize(run)
    except (RunAccessDenied, HTTPException):
        return "analysis_access_revoked"
    except GitHubAppError:
        return "analysis_access_unavailable"
    except (KeyError, OSError, ValueError):
        return "analysis_access_unconfigured"
    return None


def _stop_for_access(session_factory, command_id, worker_id, attempt, run_id, code) -> bool:
    with session_factory.begin() as session:
        command = _claimed_command(session, command_id, worker_id)
        if command is None or command.attempts != attempt:
            return False
        # GitHub may recover; no provider request has been made for this command.
        if code == "analysis_access_unavailable" and _retry_later(
            session, command, code, ANALYSIS_ACCESS_RETRY
        ):
            return True
        now = session.scalar(select(func.now()))
        _finish(session, command, session.get(Run, run_id, with_for_update=True), now, code=code)
        return True


def process_repository_analysis(
    session_factory,
    command_id: UUID,
    worker_id: str,
    provider,
    *,
    queue_plan: bool = False,
    authorize=None,
) -> bool:
    with session_factory.begin() as session:
        command = _claimed_command(session, command_id, worker_id)
        now = session.scalar(select(func.now()))
        if command is None or command.lease_until <= now:
            return False
        run = session.get(Run, command.run_id, with_for_update=True)
        run_id = run.id
        if (
            run.workflow_version != WORKFLOW
            or command.kind != "START"
            or command.dedupe_key != f"repository:analysis:{run_id}"
        ):
            raise ValueError("Expected a queued repository analysis command.")
        if session.get(RunAnalysisResult, run_id) is not None:
            # A saved result is authoritative; advance from it without another request.
            _finish(session, command, run, now, code="analysis_ready", queue_plan=queue_plan)
            return True
        receipt = session.get(ModelReservation, command_id)
        if receipt is not None:
            code = (
                "analysis_outcome_unknown"
                if receipt.settled_at is None
                else "analysis_result_missing"
            )
            _finish(session, command, run, now, code=code)
            return True
        if run.status not in {"CREATED", "ANALYZING"}:
            raise ValueError("Unexpected repository analysis state.")
        if run.status == "CREATED":
            run.status = "ANALYZING"
            run.version += 1
            run.updated_at = now
            session.add(RunEvent(run_id=run_id, event_type="ANALYSIS_STARTED", payload={}))
        attempt = command.attempts

    # Access may have changed since submission. Recheck before any provider call,
    # including remote token counting.
    access = _access_outcome(authorize or authorize_run_repository, run)
    if access is not None:
        return _stop_for_access(session_factory, command_id, worker_id, attempt, run_id, access)

    def check_admission(session):
        command = _claimed_command(session, command_id, worker_id)
        if command is None or command.attempts != attempt:
            raise ValueError("Repository analysis claim was lost before admission.")

    finished = False

    def save_response(session, result):
        # Runs in the usage settlement transaction, so a paid result cannot be lost.
        nonlocal finished
        command = _claimed_command(session, command_id, worker_id)
        if command is None or command.attempts != attempt:
            return  # A newer claim owns the run; usage is still settled.
        run = session.get(Run, run_id, with_for_update=True)
        _finish(
            session,
            command,
            run,
            session.scalar(select(func.now())),
            code="analysis_ready",
            result=result,
            queue_plan=queue_plan,
        )
        finished = True

    limit = None
    try:
        execute_read_only_analysis(
            session_factory,
            run_id,
            command_id,
            provider,
            check_admission=check_admission,
            save_response=save_response,
        )
        if finished:
            return True
        # The claim changed before settlement; never report readiness without a saved result.
        code = "analysis_result_missing"
    except BudgetExceeded as error:
        code, limit = "analysis_budget_exceeded", error.code
    except AnalysisProviderError:
        code = "analysis_provider_failed"
    except ValueError:
        code = "analysis_input_invalid"

    with session_factory.begin() as session:
        command = _claimed_command(session, command_id, worker_id)
        # A slow call may outlast the lease. Only the same, unreclaimed claim can finish.
        if command is None or command.attempts != attempt:
            return False
        if code == "analysis_provider_failed":
            receipt = session.get(ModelReservation, command_id)
            if receipt is not None and receipt.settled_at is None:
                code = "analysis_outcome_unknown"
        run = session.get(Run, run_id, with_for_update=True)
        now = session.scalar(select(func.now()))
        _finish(session, command, run, now, code=code, limit=limit)
        return True


def process_repository_plan_approval(session_factory, command_id: UUID, worker_id: str) -> bool:
    """Verify the durable handoff without executing repository changes."""
    with session_factory.begin() as session:
        command = _claimed_command(session, command_id, worker_id)
        now = session.scalar(select(func.now()))
        if command is None or command.kind != APPLY_PLAN_APPROVAL or command.lease_until <= now:
            return False
        run = session.get(Run, command.run_id, with_for_update=True)
        try:
            plan = load_approved_plan(session, run)
            if command.dedupe_key != approval_command_key(run.id, plan.revision):
                raise PlanRevisionConflict("Approval command targets a different revision.")
        except PlanRevisionConflict:
            command.status = "FAILED"
            event_type = "PLAN_APPROVAL_REJECTED"
            payload = {"code": "approval_mismatch"}
        else:
            command.status = "DONE"
            event_type = "PLAN_APPROVAL_VERIFIED"
            payload = {"plan_id": str(plan.id), "revision": plan.revision, "sha256": plan.sha256}
            content = PlanContent.model_validate_json(plan.document)
            operation = approved_file_operation(content.changes, content.validation_checks)
            session.add(
                RunCommand(
                    run_id=run.id,
                    kind=VALIDATE_CANDIDATE if operation else GENERATE_CANDIDATE,
                    dedupe_key=validation_command_key(run.id, plan.revision)
                    if operation
                    else candidate_command_key(run.id, plan.revision),
                )
            )
        command.completed_at = now
        command.lease_until = None
        session.add(
            RunEvent(
                run_id=run.id,
                event_type=event_type,
                payload={**payload, "command_id": str(command.id)},
            )
        )
        return True
