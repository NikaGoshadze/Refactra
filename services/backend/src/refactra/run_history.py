"""GET /api/v1/runs: the signed-in user's own runs, newest first, for the history page.

It reads only Refactra's records of runs the user started, so it needs no GitHub call; opening
a run still rechecks repository access. Stages are derived from saved artifacts and events.
"""

import json
from base64 import urlsafe_b64decode, urlsafe_b64encode
from datetime import datetime
from decimal import Decimal
from typing import Literal, cast
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Text, case, func, or_, select, tuple_
from sqlalchemy import cast as sql_cast
from sqlalchemy.orm import Session

from refactra.github_auth import GitHubOAuthConfig
from refactra.models import (
    ModelReservation,
    Run,
    RunCandidateResult,
    RunCommand,
    RunEvent,
    RunPlan,
    RunPlanApproval,
)
from refactra.publication_target import (
    PUBLICATION_APPROVED,
    PUBLICATION_PR_OPENED,
    PUBLISH_CANDIDATE,
)
from refactra.publication_text import clean_title
from refactra.refactoring_plan import GENERATE_PLAN, PLAN_FEEDBACK_REQUESTED, pair_plan_answers
from refactra.repository_access import RepositoryAccessPolicy
from refactra.repository_analysis_worker import WORKFLOW
from refactra.run_stages import (
    ANALYSIS_FAILURE_MESSAGES,
    CANDIDATE_STAGES,
    PUBLICATION_FAILURE_MESSAGES,
)
from refactra.session_routes import is_trusted_mutation

PLAN_FAILURE = "The worker could not generate a plan. Start the run again."

Stage = Literal[
    "analyzing", "plan_ready", "generating", "ready_to_publish", "publishing", "published", "failed"
]
HistoryStatus = Literal["needs_you", "running", "published", "failed"]
STATUS_STAGES: dict[HistoryStatus, tuple[Stage, ...]] = {
    "needs_you": ("plan_ready", "ready_to_publish"),
    "running": ("analyzing", "generating", "publishing"),
    "published": ("published",),
    "failed": ("failed",),
}
MAX_PAGE = 50
TASK_SUMMARY = 200


class PullRequestLink(BaseModel):
    number: int
    url: str


class RunSummary(BaseModel):
    run_id: UUID
    repository_id: int
    repository_full_name: str | None
    base_branch: str
    base_sha: str
    title: str | None = None
    task_summary: str
    stage: Stage
    stop_reason: str | None
    plan_revisions: int
    pull_request: PullRequestLink | None
    cost_usd: str
    created_at: datetime
    last_activity_at: datetime


class RunRename(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    title: str = Field(min_length=1, max_length=200)


class RunHistoryPage(BaseModel):
    runs: list[RunSummary]
    next_cursor: str | None


class RepositoryFacet(BaseModel):
    repository_id: int
    full_name: str | None
    runs: int


class BranchFacet(BaseModel):
    repository_id: int
    branch: str
    runs: int


class RunFacets(BaseModel):
    repositories: list[RepositoryFacet]
    branches: list[BranchFacet]


def run_facets(session: Session, user_id: int) -> RunFacets:
    owned = (Run.requested_by == user_id, Run.workflow_version == WORKFLOW)
    # Aggregate once at the branch level, then roll up the repository totals.
    rows = session.execute(
        select(
            Run.github_repository_id,
            Run.base_branch,
            func.max(Run.repository_full_name),
            func.count(Run.id),
        )
        .where(*owned)
        .group_by(Run.github_repository_id, Run.base_branch)
        .order_by(Run.github_repository_id, Run.base_branch)
    )
    repositories: dict[int, RepositoryFacet] = {}
    branches = []
    for repository_id, branch, full_name, count in rows:
        repo = repositories.setdefault(
            repository_id, RepositoryFacet(repository_id=repository_id, full_name=full_name, runs=0)
        )
        repo.runs += count
        if repo.full_name is None:
            repo.full_name = full_name
        branches.append(BranchFacet(repository_id=repository_id, branch=branch, runs=count))
    return RunFacets(
        repositories=sorted(
            repositories.values(), key=lambda repo: (-repo.runs, repo.repository_id)
        ),
        branches=branches,
    )


def _stage():
    """Use the same evidence and precedence for the filter and the stage shown on a run."""
    published_number = (
        select(RunEvent.payload["pull_request_number"])
        .where(RunEvent.run_id == Run.id, RunEvent.event_type == PUBLICATION_PR_OPENED)
        .order_by(RunEvent.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    plan = select(1).where(RunPlan.run_id == Run.id).exists()
    failed_plan = (
        select(1)
        .where(
            RunCommand.run_id == Run.id,
            RunCommand.kind == GENERATE_PLAN,
            RunCommand.status == "FAILED",
        )
        .exists()
    )
    failed_candidate = (
        select(1)
        .where(
            RunCommand.run_id == Run.id,
            RunCommand.kind.in_(list(CANDIDATE_STAGES)),
            RunCommand.status == "FAILED",
        )
        .exists()
    )
    return case(
        # A JSON string containing digits retains its quotes when cast and fails the match.
        (sql_cast(published_number, Text).op("~")(r"^-?[0-9]+$"), "published"),
        (or_(Run.status == "FAILED", failed_candidate, failed_plan & ~plan), "failed"),
        (
            select(1)
            .where(RunEvent.run_id == Run.id, RunEvent.event_type == PUBLICATION_APPROVED)
            .exists(),
            "publishing",
        ),
        (select(1).where(RunCandidateResult.run_id == Run.id).exists(), "ready_to_publish"),
        (select(1).where(RunPlanApproval.run_id == Run.id).exists(), "generating"),
        (plan, "plan_ready"),
        else_="analyzing",
    )


def _encode_cursor(run: Run) -> str:
    raw = json.dumps([run.created_at.isoformat(), str(run.id)]).encode()
    return urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    try:
        created, run_id = json.loads(urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        return datetime.fromisoformat(created), UUID(run_id)
    except (ValueError, TypeError):
        raise HTTPException(
            400, {"code": "invalid_cursor", "message": "Start the history again."}
        ) from None


def list_runs(
    session: Session,
    user_id: int,
    *,
    limit: int = 20,
    cursor: str | None = None,
    query: str | None = None,
    repository_id: int | None = None,
    branch: str | None = None,
    status: HistoryStatus | None = None,
) -> RunHistoryPage:
    stage = _stage()
    statement = select(Run, stage).where(
        Run.requested_by == user_id, Run.workflow_version == WORKFLOW
    )
    if query:
        pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        statement = statement.where(
            or_(
                Run.task_text.ilike(pattern, escape="\\"),
                Run.repository_full_name.ilike(pattern, escape="\\"),
                Run.title.ilike(pattern, escape="\\"),
            )
        )
    if repository_id is not None:
        statement = statement.where(Run.github_repository_id == repository_id)
    if branch is not None:
        statement = statement.where(Run.base_branch == branch)
    if status is not None:
        statement = statement.where(stage.in_(STATUS_STAGES[status]))
    if cursor:
        created, run_id = _decode_cursor(cursor)
        statement = statement.where(tuple_(Run.created_at, Run.id) < tuple_(created, run_id))
    runs = session.execute(
        statement.order_by(Run.created_at.desc(), Run.id.desc()).limit(limit + 1)
    ).all()
    page, more = runs[:limit], len(runs) > limit
    return RunHistoryPage(
        runs=summarize_runs(session, [(run, cast(Stage, stage)) for run, stage in page]),
        next_cursor=_encode_cursor(page[-1][0]) if more else None,
    )


def summarize_runs(session: Session, page: list[tuple[Run, Stage]]) -> list[RunSummary]:
    """Summaries for already-authorized runs, with a few batched queries per page."""
    ids = [run.id for run, _ in page]
    if not ids:
        return []
    revisions = dict(
        session.execute(
            select(RunPlan.run_id, func.max(RunPlan.revision))
            .where(RunPlan.run_id.in_(ids))
            .group_by(RunPlan.run_id)
        ).all()
    )
    costs = dict(
        session.execute(
            select(
                ModelReservation.run_id,
                func.sum(
                    func.coalesce(
                        ModelReservation.actual_cost_usd, ModelReservation.maximum_cost_usd
                    )
                ),
            )
            .where(ModelReservation.run_id.in_(ids))
            .group_by(ModelReservation.run_id)
        ).all()
    )
    activity = dict(
        session.execute(
            select(RunEvent.run_id, func.max(RunEvent.occurred_at))
            .where(RunEvent.run_id.in_(ids))
            .group_by(RunEvent.run_id)
        ).all()
    )
    events: dict[UUID, dict[str, dict]] = {}
    for run_id, kind, payload in session.execute(
        select(RunEvent.run_id, RunEvent.event_type, RunEvent.payload)
        .where(
            RunEvent.run_id.in_(ids),
            RunEvent.event_type.in_(["RUN_STOPPED", "PUBLICATION_STOPPED", PUBLICATION_PR_OPENED]),
        )
        .order_by(RunEvent.id)
    ):
        events.setdefault(run_id, {})[kind] = payload if isinstance(payload, dict) else {}
    # The most recent failed candidate step per run; later rows overwrite earlier ones.
    failed_commands = dict(
        session.execute(
            select(RunCommand.run_id, RunCommand.kind)
            .where(
                RunCommand.run_id.in_(ids),
                RunCommand.kind.in_(list(CANDIDATE_STAGES)),
                RunCommand.status == "FAILED",
            )
            .order_by(RunCommand.created_at, RunCommand.id)
        ).all()
    )

    summaries = []
    for run, stage in page:
        seen = events.get(run.id, {})
        opened = seen.get(PUBLICATION_PR_OPENED)
        pull_request = None
        stop_reason = None
        if stage == "published" and opened and type(opened.get("pull_request_number")) is int:
            pull_request = PullRequestLink(
                number=opened["pull_request_number"], url=str(opened.get("pull_request_url", ""))
            )
        elif stage == "failed":
            if run.status == "FAILED":
                code = seen.get("RUN_STOPPED", {}).get("code")
                stop_reason = ANALYSIS_FAILURE_MESSAGES.get(
                    code, "Analysis could not be completed."
                )
            elif run.id in failed_commands:
                stop_reason = CANDIDATE_STAGES[failed_commands[run.id]][1]
                code = seen.get("PUBLICATION_STOPPED", {}).get("code")
                if (
                    failed_commands[run.id] == PUBLISH_CANDIDATE
                    and code in PUBLICATION_FAILURE_MESSAGES
                ):
                    stop_reason = PUBLICATION_FAILURE_MESSAGES[code]
            else:
                stop_reason = PLAN_FAILURE
        task = " ".join(run.task_text.split())
        summaries.append(
            RunSummary(
                run_id=run.id,
                title=run.title,
                repository_id=run.github_repository_id,
                repository_full_name=run.repository_full_name,
                base_branch=run.base_branch,
                base_sha=run.base_sha,
                task_summary=task if len(task) <= TASK_SUMMARY else task[: TASK_SUMMARY - 1] + "…",
                stage=stage,
                stop_reason=stop_reason,
                plan_revisions=revisions.get(run.id, 0),
                pull_request=pull_request,
                cost_usd=f"{Decimal(costs.get(run.id) or 0):.4f}",
                created_at=run.created_at,
                last_activity_at=max(run.created_at, activity.get(run.id) or run.created_at),
            )
        )
    return summaries


class TimelineEntry(BaseModel):
    at: datetime
    label: str
    link: str | None = None


class PlanAnswer(BaseModel):
    question: str
    answer: str


class PlanUpdate(BaseModel):
    """Changes the owner asked for, and the plan revision they were looking at."""

    at: datetime
    revision: int
    notes: str
    answers: list[PlanAnswer]


class RunDetail(BaseModel):
    summary: RunSummary
    task_text: str
    timeline: list[TimelineEntry]
    plan_updates: list[PlanUpdate]


def _revision(payload: dict) -> str:
    revision = payload.get("revision")
    return f" {revision}" if type(revision) is int else ""


def _timeline_entry(kind: str, payload: dict, succeeded: bool) -> tuple[str, str | None] | None:
    """A plain-language label for events users care about; internal events return None."""
    if kind == "RUN_STOPPED":
        code = payload.get("code")
        if not succeeded and code in ANALYSIS_FAILURE_MESSAGES:
            return f"Analysis stopped: {ANALYSIS_FAILURE_MESSAGES[code]}", None
        return "Analysis finished", None
    if kind == "PUBLICATION_PR_OPENED":
        number, url = payload.get("pull_request_number"), payload.get("pull_request_url")
        if type(number) is int and isinstance(url, str) and url.startswith("https://github.com/"):
            return f"Draft PR #{number} opened", url
        return "Draft PR opened", None
    labels = {
        "RUN_CREATED": "Run started",
        "ANALYSIS_CONTEXT_SAVED": "Repository snapshot prepared",
        "ANALYSIS_STARTED": "Analysis started",
        "PLAN_SAVED": f"Plan revision{_revision(payload)} saved",
        PLAN_FEEDBACK_REQUESTED: "Plan changes requested",
        "PLAN_GENERATION_FAILED": "Plan generation failed",
        "PLAN_APPROVED": f"Plan revision{_revision(payload)} approved",
        "CANDIDATE_GENERATION_FAILED": "Change generation failed",
        "CANDIDATE_VALIDATION_REPAIR_QUEUED": "A failed check is being repaired",
        "CANDIDATE_RESULT_SAVED": "Change generated and validated",
        "CANDIDATE_REVIEW_READY": "Ready for publication review",
        "PUBLICATION_CHECK_WAIVED": "A required check was waived",
        "PUBLICATION_APPROVED": "Publication approved",
        "PUBLICATION_RETRY_SCHEDULED": "Publication will be retried",
        "PUBLICATION_BRANCH_PUSHED": "Branch pushed to GitHub",
        "COMMAND_FAILED": "A worker step failed",
    }
    label = labels.get(kind)
    return (label, None) if label else None


def _plan_updates(
    session: Session, run_id: UUID, requests: list[tuple[dict, datetime]]
) -> list[PlanUpdate]:
    """What the owner wrote for each requested update, oldest first, without blank answers."""
    if not requests:
        return []
    revisions = {payload["expected_revision"] for payload, _ in requests}
    plans = session.execute(
        select(RunPlan.revision, RunPlan.document).where(
            RunPlan.run_id == run_id, RunPlan.revision.in_(revisions)
        )
    )
    documents = {revision: document for revision, document in plans}
    return [
        PlanUpdate(
            at=at,
            revision=payload["expected_revision"],
            notes=payload["notes"],
            answers=[
                PlanAnswer(question=question, answer=answer)
                for question, answer in pair_plan_answers(
                    documents[payload["expected_revision"]], payload["answers"]
                )
                if answer
            ],
        )
        for payload, at in requests
    ]


def load_run_detail(session: Session, user_id: int, run_id: UUID) -> RunDetail | None:
    """The full record of one of the user's runs; the caller has rechecked access."""
    row = session.execute(
        select(Run, _stage()).where(
            Run.id == run_id, Run.requested_by == user_id, Run.workflow_version == WORKFLOW
        )
    ).one_or_none()
    if row is None:
        return None
    run, stage = row
    timeline = []
    requests = []
    for kind, payload, at in session.execute(
        select(RunEvent.event_type, RunEvent.payload, RunEvent.occurred_at)
        .where(RunEvent.run_id == run_id)
        .order_by(RunEvent.id)
    ):
        entry = _timeline_entry(
            kind, payload if isinstance(payload, dict) else {}, run.status != "FAILED"
        )
        if entry is not None:
            timeline.append(TimelineEntry(at=at, label=entry[0], link=entry[1]))
        if kind == PLAN_FEEDBACK_REQUESTED:
            requests.append((payload, at))
    (summary,) = summarize_runs(session, [(run, cast(Stage, stage))])
    return RunDetail(
        summary=summary,
        task_text=run.task_text,
        timeline=timeline,
        plan_updates=_plan_updates(session, run_id, requests),
    )


def create_run_history_router(session_factory) -> APIRouter:
    router = APIRouter(prefix="/api/v1", tags=["Run history"])
    oauth = GitHubOAuthConfig.from_env()

    @router.get("/runs", response_model=RunHistoryPage)
    def run_history(
        request: Request,
        limit: int = Query(20, ge=1, le=MAX_PAGE),
        cursor: str | None = Query(None, max_length=200),
        q: str | None = Query(None, max_length=100),
        repository: int | None = Query(None, ge=1, le=2**63 - 1),
        branch: str | None = Query(None, max_length=255),
        status: HistoryStatus | None = None,
    ):
        try:
            with session_factory() as session:
                identity = RepositoryAccessPolicy.from_env().require_allowed_user(
                    session, request.cookies.get(oauth.session_cookie_name)
                )
                page = list_runs(
                    session,
                    identity.user_id,
                    limit=limit,
                    cursor=cursor,
                    query=(q or "").strip(),
                    repository_id=repository,
                    branch=(branch or "").strip() or None,
                    status=status,
                )
        except HTTPException as exc:
            return JSONResponse(
                {"error": exc.detail},
                status_code=exc.status_code,
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse(page.model_dump(mode="json"), headers={"Cache-Control": "no-store"})

    @router.get("/history/facets", response_model=RunFacets)
    def history_facets(request: Request):
        try:
            with session_factory() as session:
                identity = RepositoryAccessPolicy.from_env().require_allowed_user(
                    session, request.cookies.get(oauth.session_cookie_name)
                )
                facets = run_facets(session, identity.user_id)
        except HTTPException as exc:
            return JSONResponse(
                {"error": exc.detail},
                status_code=exc.status_code,
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse(facets.model_dump(mode="json"), headers={"Cache-Control": "no-store"})

    @router.patch("/runs/{run_id}")
    def rename_run(run_id: UUID, body: RunRename, request: Request):
        """Rename an owned run. Renaming touches only Refactra's own record."""
        if not is_trusted_mutation(request, oauth):
            return JSONResponse(
                {"error": {"code": "csrf_rejected", "message": "Renaming needs a trusted origin."}},
                status_code=403,
            )
        title = clean_title(body.title)
        if not title:
            return JSONResponse(
                {"error": {"code": "invalid_title", "message": "Give the run a title."}},
                status_code=422,
            )
        try:
            with session_factory.begin() as session:
                identity = RepositoryAccessPolicy.from_env().require_allowed_user(
                    session, request.cookies.get(oauth.session_cookie_name)
                )
                run = session.get(Run, run_id, with_for_update=True)
                if run is None or run.requested_by != identity.user_id:
                    raise HTTPException(404, {"code": "run_not_found", "message": "Run not found."})
                run.title = title
        except HTTPException as exc:
            return JSONResponse(
                {"error": exc.detail},
                status_code=exc.status_code,
                headers={"Cache-Control": "no-store"},
            )
        return JSONResponse({"title": title}, headers={"Cache-Control": "no-store"})

    return router
