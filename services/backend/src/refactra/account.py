"""POST /api/v1/account/delete: remove a user's Refactra data.

Deleted: tasks, saved source excerpts, analyses, plans, generated changes, validation results,
publication targets, run events and queued commands, every session (with its encrypted GitHub
token) and the user's invite row. The worker removes the user's prepared artifacts.

The shared budget keeps run IDs and model cost records with the account and repository
fields cleared until cost retention removes them. Published branches and draft pull requests
belong to the GitHub repository.
"""

import os
import re
import shutil
import stat
from datetime import date
from pathlib import Path
from time import time
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from refactra.auth_sessions import resolve_session
from refactra.diagnostics import workflow_log
from refactra.github_auth import GitHubOAuthConfig
from refactra.models import (
    AuthSession,
    DeletedUsage,
    ModelReservation,
    Run,
    RunAnalysisContext,
    RunAnalysisResult,
    RunCandidateResult,
    RunCommand,
    RunEvent,
    RunGeneratedCandidate,
    RunPlan,
    RunPlanApproval,
    RunPublicationTarget,
    UserAccess,
)
from refactra.repository_analysis_worker import WORKFLOW
from refactra.session_routes import is_trusted_mutation
from refactra.usage_limits import month_start

EMPTY_CONTEXT = {"schema_version": "analysis-context-v1"}
ACCOUNT_LOCK = 72341003  # Shared with run submission.


class AccountDeletion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Typing the login confirms the user means it.
    confirm_login: str = Field(min_length=1, max_length=255)


class RunInProgress(Exception):
    """A worker holds one of the user's commands right now."""


def lock_account(session: Session, user_id: int) -> None:
    session.execute(select(func.pg_advisory_xact_lock(ACCOUNT_LOCK, user_id % 2**31)))


def _clear_runs(session: Session, run_ids, note: str) -> None:
    """Remove the runs' content and owner, keeping their IDs and model costs for the budget."""
    if not run_ids:
        return
    results = select(RunCandidateResult.id).where(RunCandidateResult.run_id.in_(run_ids))
    # Children before parents: the foreign keys do not cascade.
    session.execute(delete(RunPublicationTarget).where(RunPublicationTarget.result_id.in_(results)))
    for table in (
        RunCandidateResult,
        RunGeneratedCandidate,
        RunPlanApproval,
        RunPlan,
        RunAnalysisResult,
        RunEvent,
        RunCommand,
    ):
        session.execute(delete(table).where(table.run_id.in_(run_ids)))
    # The context and its model cost entries stay so the monthly budget remains accurate,
    # but the saved source excerpts are removed.
    session.execute(
        update(RunAnalysisContext)
        .where(RunAnalysisContext.run_id.in_(run_ids))
        .values(payload=EMPTY_CONTEXT)
    )
    session.execute(
        update(Run)
        .where(Run.id.in_(run_ids))
        .values(
            requested_by=0,
            github_installation_id=0,
            github_repository_id=0,
            repository_full_name=None,
            base_branch="deleted",
            base_sha="0" * 40,
            title=None,
            task_text=note,
            status="FAILED",
            limits={},
            usage={},
        )
    )


def delete_account(session: Session, user_id: int) -> int:
    """Delete the user's data in the caller's transaction; return how many runs were cleared."""
    try:
        with session.begin_nested():
            run_ids = session.scalars(
                select(Run.id)
                .where(Run.requested_by == user_id, Run.workflow_version == WORKFLOW)
                .with_for_update(nowait=True)
            ).all()
            # A pending command must stay unclaimable until the deletion commits.
            states = session.scalars(
                select(RunCommand.status)
                .where(
                    RunCommand.run_id.in_(run_ids), RunCommand.status.in_(("PENDING", "CLAIMED"))
                )
                .with_for_update(nowait=True)
            ).all()
            if "CLAIMED" in states:
                raise RunInProgress()
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) == "55P03":  # lock_not_available
            raise RunInProgress() from exc
        raise
    # Usage must survive deletion, or deleting and signing in again would reset the limits.
    from refactra.usage_limits import carry_over_usage

    carry_over_usage(session, user_id)
    _clear_runs(session, run_ids, "Deleted by its owner.")
    session.execute(delete(AuthSession).where(AuthSession.github_user_id == user_id))
    # Removed users stay removed: keep only their numeric ID and status, so deleting the account
    # and signing in again cannot put them back on the waitlist.
    session.execute(
        delete(UserAccess).where(
            UserAccess.github_user_id == user_id, UserAccess.status != "removed"
        )
    )
    session.execute(
        update(UserAccess)
        .where(UserAccess.github_user_id == user_id)
        .values(github_login="deleted", invitation_email=None)
    )
    return len(run_ids)


RETENTION_ENV = "REFACTRA_RUN_RETENTION_DAYS"
DEFAULT_RETENTION_DAYS = 90
# Past the day and month the usage limits count, so expiry never changes a user's limits.
MIN_RETENTION_DAYS = 32


def retention_days() -> int:
    raw = os.getenv(RETENTION_ENV, "").strip()
    try:
        days = int(raw) if raw else DEFAULT_RETENTION_DAYS
    except ValueError:
        raise ValueError(f"{RETENTION_ENV} must be a whole number of days.") from None
    if days < MIN_RETENTION_DAYS:
        raise ValueError(f"{RETENTION_ENV} must be at least {MIN_RETENTION_DAYS} days.")
    return days


def expire_inactive_runs(session: Session, days: int) -> int:
    """Clear runs with no activity for `days`, as account deletion does; return how many.

    Activity is the run's latest event, or its creation. Runs with queued or running work are
    skipped, and rows another transaction holds are left for the next pass. Model costs stay,
    so budgets are unaffected; the runs leave their owner's history. The caller commits.
    """
    last_activity = (
        select(func.coalesce(func.max(RunEvent.occurred_at), Run.created_at))
        .where(RunEvent.run_id == Run.id)
        .correlate(Run)
        .scalar_subquery()
    )
    busy = select(RunCommand.run_id).where(RunCommand.status.in_(("PENDING", "CLAIMED")))
    run_ids = session.scalars(
        select(Run.id)
        .where(
            Run.workflow_version == WORKFLOW,
            Run.requested_by > 0,
            func.coalesce(last_activity, Run.created_at)
            < func.now() - func.make_interval(0, 0, 0, days),
            Run.id.not_in(busy),
        )
        .with_for_update(skip_locked=True)
    ).all()
    _clear_runs(session, run_ids, f"Removed after {days} days without activity.")
    # Runs cleared by earlier releases kept their title.
    session.execute(
        update(Run)
        .where(
            Run.workflow_version == WORKFLOW,
            Run.requested_by == 0,
            Run.base_branch == "deleted",
            Run.title.is_not(None),
        )
        .values(title=None)
    )
    return len(run_ids)


COST_RETENTION_ENV = "REFACTRA_COST_RETENTION_MONTHS"
MIN_COST_RETENTION_MONTHS = 2


def cost_retention_months() -> int:
    raw = os.getenv(COST_RETENTION_ENV, "").strip()
    try:
        months = int(raw) if raw else 12
    except ValueError:
        raise ValueError(f"{COST_RETENTION_ENV} must be a whole number of months.") from None
    if months < MIN_COST_RETENTION_MONTHS:
        raise ValueError(
            f"{COST_RETENTION_ENV} must be at least {MIN_COST_RETENTION_MONTHS} months."
        )
    return months


def prune_cost_ledger(session: Session, months: int) -> tuple[int, int]:
    """Remove expired reservations, empty run stubs and ended months' usage of deleted accounts.

    The caller commits.
    """
    month = month_start(session.scalar(select(func.timezone("UTC", func.now()))))
    session.execute(delete(DeletedUsage).where(DeletedUsage.budget_month < month))
    months_since_year_one = (month.year - 1) * 12 + month.month - 1
    cutoff_index = max(0, months_since_year_one - max(0, months))
    year, month_index = divmod(cutoff_index, 12)
    cutoff = date(year + 1, month_index + 1, 1)

    # Owned runs still need their reservations for per-run limits, replay protection and
    # saved results. Owner zero alone also matches mock and benchmark runs.
    cleared = select(Run.id).where(
        Run.workflow_version == WORKFLOW,
        Run.requested_by == 0,
        Run.github_repository_id == 0,
        Run.base_branch == "deleted",
        Run.status == "FAILED",
    )
    reservations = session.execute(
        delete(ModelReservation).where(
            ModelReservation.budget_month < cutoff,
            ModelReservation.run_id.in_(cleared),
        )
    ).rowcount
    has_costs = select(ModelReservation.id).where(ModelReservation.run_id == Run.id).exists()
    empty_stubs = session.scalars(cleared.where(~has_costs).with_for_update(skip_locked=True)).all()
    if empty_stubs:
        # Clearing a run already deleted its other children. Delete the context before the run.
        session.execute(
            delete(RunAnalysisContext).where(RunAnalysisContext.run_id.in_(empty_stubs))
        )
        session.execute(delete(Run).where(Run.id.in_(empty_stubs)))
    return reservations, len(empty_stubs)


ARTIFACT_NAME = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:-r[1-9][0-9]*|\.asset)"
)


def _remove_artifact(root: Path, item: Path, run_id: str) -> None:
    def retry_readonly(operation, name, error):
        path = Path(name)
        if not isinstance(error, PermissionError) or not path.resolve().is_relative_to(root):
            raise error
        path.chmod(stat.S_IWRITE | stat.S_IREAD)
        operation(name)

    try:
        if item.is_symlink():
            item.unlink()
        elif item.is_junction():
            item.rmdir()
        elif item.resolve().parent == root:
            if item.is_dir():
                shutil.rmtree(item, onexc=retry_readonly)
            else:
                item.unlink(missing_ok=True)
    except OSError as exc:
        workflow_log(
            "account_artifact_cleanup_failed",
            warning=True,
            run_id=run_id,
            error_type=type(exc).__name__,
        )


def _artifacts(root: Path) -> list[tuple[Path, str]]:
    return [
        (item, match[1]) for item in root.iterdir() if (match := ARTIFACT_NAME.fullmatch(item.name))
    ]


def clean_deleted_artifacts(session_factory, directory: Path) -> None:
    """Remove artifacts for cleared runs, including stubs already removed by cost retention.

    Only the runs that still have artifacts are looked up, so the cost follows the size of the
    artifact directory rather than every run ever deleted.
    """
    root = directory.resolve(strict=True)
    present = _artifacts(root)
    if not present:
        return
    with session_factory() as session:
        keep = set(
            map(
                str,
                session.scalars(
                    select(Run.id).where(
                        Run.id.in_({UUID(run_id) for _, run_id in present}),
                        or_(Run.workflow_version != WORKFLOW, Run.requested_by != 0),
                    )
                ),
            )
        )
    for item, run_id in present:
        if run_id not in keep:
            _remove_artifact(root, item, run_id)


def prune_old_artifacts(directory: Path, max_age_days: int) -> int:
    """Remove prepared commits and staged assets not touched for `max_age_days` days.

    Publishing rebuilds a missing prepared commit from the saved diff and verifies its SHA, so
    pruning only frees disk space; it never loses an approval.
    """
    root = directory.resolve(strict=True)
    cutoff = time() - max_age_days * 86400
    removed = 0
    for item, run_id in _artifacts(root):
        try:
            modified = item.lstat().st_mtime
        except OSError:
            continue
        if modified < cutoff:
            _remove_artifact(root, item, run_id)
            removed += 1
    return removed


def create_account_router(session_factory) -> APIRouter:
    router = APIRouter(prefix="/api/v1/account", tags=["Account"])
    oauth = GitHubOAuthConfig.from_env()

    def error(status: int, code: str, message: str) -> JSONResponse:
        return JSONResponse(
            {"error": {"code": code, "message": message}},
            status_code=status,
            headers={"Cache-Control": "no-store"},
        )

    @router.post("/delete")
    def delete_my_account(body: AccountDeletion, request: Request):
        if not is_trusted_mutation(request, oauth):
            return error(403, "csrf_rejected", "Account deletion requires a trusted origin.")
        with session_factory.begin() as session:
            token = request.cookies.get(oauth.session_cookie_name)
            identity = resolve_session(session, token)
            if identity is not None:
                lock_account(session, identity.user_id)
                identity = resolve_session(session, token)
            if identity is None:
                return error(401, "authentication_required", "Sign in to delete your account.")
            if body.confirm_login.strip().lower() != identity.login.lower():
                return error(422, "confirmation_mismatch", "Type your GitHub login to confirm.")
            try:
                cleared = delete_account(session, identity.user_id)
            except RunInProgress:
                return error(
                    409,
                    "run_in_progress",
                    "A worker is processing one of your runs. Try again in a minute.",
                )
        response = JSONResponse(
            {"deleted": True, "runs_cleared": cleared}, headers={"Cache-Control": "no-store"}
        )
        response.delete_cookie(
            oauth.session_cookie_name,
            path="/",
            secure=oauth.secure_cookie,
            httponly=True,
            samesite="lax",
        )
        return response

    return router
