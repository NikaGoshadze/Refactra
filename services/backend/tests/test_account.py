from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update

from refactra import repository_routes
from refactra.account import (
    EMPTY_CONTEXT,
    RunInProgress,
    clean_deleted_artifacts,
    cost_retention_months,
    delete_account,
    expire_inactive_runs,
    prune_cost_ledger,
    prune_old_artifacts,
    retention_days,
)
from refactra.analysis_context import save_analysis_context
from refactra.api import create_app
from refactra.auth_sessions import GitHubIdentity, issue_session, resolve_session
from refactra.candidate_patch import CandidatePatch
from refactra.candidate_results import save_validated_candidate
from refactra.config import Settings
from refactra.github_auth import CALLBACK_PATH
from refactra.models import (
    AuthSession,
    ModelReservation,
    Run,
    RunAnalysisContext,
    RunAnalysisResult,
    RunCandidateResult,
    RunCommand,
    RunEvent,
    RunPlan,
    RunPlanApproval,
    UserAccess,
)
from refactra.refactoring_plan import approve_refactoring_plan, save_refactoring_plan
from refactra.repository_access import RepositoryAccessPolicy
from refactra.repository_analysis_worker import (
    APPLY_PLAN_APPROVAL,
    WORKFLOW,
    enqueue_repository_analysis,
)
from refactra.repository_validation import ValidationResult
from refactra.run_history import list_runs
from refactra.usage_limits import month_start, monthly_cost
from refactra.worker import claim_command

from .test_analysis_context import prepare
from .test_candidate_results import passing_patch
from .test_refactoring_plan import analyze_fixture_run
from .test_refactoring_plan import proposal as proposal  # noqa: F401 - pytest fixture
from .test_repository_routes import browser as browser
from .test_repository_routes import submit

OWNER = 123
ORIGIN = "https://refactra.example"


def full_run(session_factory, proposal, task="Refactor the secret cart"):
    """A run with saved records at every stage up to a validated candidate."""
    run, _, context = prepare(session_factory, task_text=task)
    with session_factory.begin() as session:
        save_analysis_context(session, context)
        enqueue_repository_analysis(session, run.id)
    analyze_fixture_run(session_factory)
    with session_factory.begin() as session:
        plan = save_refactoring_plan(session, run.id, proposal, expected_revision=0)
        approve_refactoring_plan(
            session, run.id, plan_id=plan.id, revision=1, sha256=plan.sha256, actor_id=OWNER
        )
        candidate = CandidatePatch(
            base_sha="a" * 40,
            plan_sha256=plan.sha256,
            edits=[
                {"path": "src/cart.py", "action": "MODIFY", "content": "def cart(): return 2\n"}
            ],
        )
        pytest_check = ValidationResult(
            "python.pytest",
            ["tests/test_cart.py"],
            True,
            "PASSED",
            0,
            50,
            "3 passed",
            None,
            "fixture",
        )
        save_validated_candidate(
            session,
            run.id,
            candidate,
            b"--- a/src/cart.py\n",
            [pytest_check, passing_patch("src/cart.py")],
        )
    return run.id


def count(session, table, run_id):
    return session.scalar(select(func.count()).select_from(table).where(table.run_id == run_id))


def test_deleting_an_account_removes_content_but_keeps_anonymous_costs(session_factory, proposal):
    mine = full_run(session_factory, proposal)
    with session_factory.begin() as session:
        session.get(Run, mine).title = "Secret cart"
        token = issue_session(session, GitHubIdentity(OWNER, "owner"))
        session.add(UserAccess(github_user_id=OWNER, github_login="owner", status="invited"))
        month = session.scalar(select(ModelReservation.budget_month).limit(1))
        before = monthly_cost(session, month)
        assert count(session, RunCandidateResult, mine) == 1
    with session_factory.begin() as session:
        assert delete_account(session, OWNER) == 1
    with session_factory() as session:
        run = session.get(Run, mine)
        assert (run.requested_by, run.repository_full_name, run.task_text, run.status) == (
            0,
            None,
            "Deleted by its owner.",
            "FAILED",
        )
        assert run.title is None
        for table in (
            RunCandidateResult,
            RunPlanApproval,
            RunPlan,
            RunAnalysisResult,
            RunEvent,
            RunCommand,
        ):
            assert count(session, table, mine) == 0, table.__name__
        assert session.get(RunAnalysisContext, mine).payload == EMPTY_CONTEXT
        # The overall monthly budget still counts what was spent.
        assert count(session, ModelReservation, mine) > 0
        assert monthly_cost(session, month) == before > Decimal(0)
        assert resolve_session(session, token) is None
        assert session.scalar(select(func.count()).select_from(AuthSession)) == 0
        assert session.get(UserAccess, OWNER) is None
        assert list_runs(session, OWNER).runs == []


@pytest.mark.parametrize("status", ["waitlisted", "removed"])
def test_a_removed_user_stays_removed_after_deleting_the_account(session_factory, status):
    guest = 777
    policy = RepositoryAccessPolicy(frozenset({OWNER}))
    with session_factory.begin() as session:
        session.add(UserAccess(github_user_id=guest, github_login="guest", status=status))
    with session_factory.begin() as session:
        delete_account(session, guest)
    with session_factory.begin() as session:
        kept = session.get(UserAccess, guest)
        if status == "removed":
            # Only the numeric ID and the decision remain; the login is cleared.
            assert (kept.status, kept.github_login) == ("removed", "deleted")
        else:
            assert kept is None
        # Signing in again does not put a removed user back on the waitlist.
        expected = "denied" if status == "removed" else "waitlisted"
        assert policy.join_waitlist(session, GitHubIdentity(guest, "guest")) == expected


def test_other_users_and_in_progress_runs_are_protected(session_factory, proposal):
    mine = full_run(session_factory, proposal)
    assert claim_command(session_factory, "worker", workflow=WORKFLOW, kind=APPLY_PLAN_APPROVAL)
    with session_factory.begin() as session, pytest.raises(RunInProgress):
        delete_account(session, OWNER)
    with session_factory.begin() as session:
        assert delete_account(session, 999) == 0
    with session_factory() as session:
        assert session.get(Run, mine).task_text == "Refactor the secret cart"


def age(session_factory, run_id, days, *, finished=True):
    """Move a run's creation and events into the past; optionally finish its queued work."""
    with session_factory.begin() as session:
        past = func.now() - func.make_interval(0, 0, 0, days)
        session.execute(update(Run).where(Run.id == run_id).values(created_at=past))
        session.execute(update(RunEvent).where(RunEvent.run_id == run_id).values(occurred_at=past))
        if finished:
            session.execute(
                update(RunCommand)
                .where(RunCommand.run_id == run_id, RunCommand.status == "PENDING")
                .values(status="DONE", completed_at=func.now())
            )


def test_runs_without_activity_for_the_retention_period_are_cleared(session_factory, proposal):
    old = full_run(session_factory, proposal, task="Old secret task")
    recent = full_run(session_factory, proposal, task="Recent task")
    queued = full_run(session_factory, proposal, task="Old but still queued")
    age(session_factory, old, 100)
    age(session_factory, queued, 100, finished=False)
    with session_factory.begin() as session:
        for run_id in (old, recent):
            session.get(Run, run_id).title = "Secret title"
    with session_factory() as session:
        month = session.scalar(select(ModelReservation.budget_month).limit(1))
        before = monthly_cost(session, month)
    with session_factory.begin() as session:
        assert expire_inactive_runs(session, 90) == 1
    with session_factory() as session:
        run = session.get(Run, old)
        assert (run.requested_by, run.repository_full_name, run.task_text) == (
            0,
            None,
            "Removed after 90 days without activity.",
        )
        for table in (RunCandidateResult, RunPlanApproval, RunPlan, RunEvent, RunCommand):
            assert count(session, table, old) == 0, table.__name__
        assert session.get(RunAnalysisContext, old).payload == EMPTY_CONTEXT
        # Costs stay, so the budget is unchanged; the run leaves its owner's history.
        assert monthly_cost(session, month) == before
        assert old not in {item.run_id for item in list_runs(session, OWNER).runs}
        assert run.title is None
        # Recent runs and runs with queued work keep everything.
        assert session.get(Run, recent).title == "Secret title"
        assert session.get(Run, recent).task_text == "Recent task"
        assert session.get(Run, queued).task_text == "Old but still queued"
        assert count(session, RunPlan, queued) == 1
    with session_factory.begin() as session:
        session.get(Run, old).title = "Kept by an earlier release"
    with session_factory.begin() as session:
        assert expire_inactive_runs(session, 90) == 0
    with session_factory() as session:
        assert session.get(Run, old).title is None
        assert session.get(Run, recent).title == "Secret title"


def test_the_retention_setting_has_a_safe_minimum(monkeypatch):
    monkeypatch.delenv("REFACTRA_RUN_RETENTION_DAYS", raising=False)
    assert retention_days() == 90
    monkeypatch.setenv("REFACTRA_RUN_RETENTION_DAYS", "45")
    assert retention_days() == 45
    # Below a month, expiry could drop runs the usage limits still count.
    for value in ("31", "0", "-5", "ninety"):
        monkeypatch.setenv("REFACTRA_RUN_RETENTION_DAYS", value)
        with pytest.raises(ValueError):
            retention_days()


def test_the_api_reports_its_retention_period_and_refuses_a_bad_one(monkeypatch):
    unreachable = Settings("postgresql+psycopg://unused:unused@127.0.0.1:1/unused")
    monkeypatch.setenv("REFACTRA_RUN_RETENTION_DAYS", "60")
    with TestClient(create_app(unreachable)) as client:
        assert client.get("/api/v1/capabilities").json()["run_retention_days"] == 60
    monkeypatch.setenv("REFACTRA_RUN_RETENTION_DAYS", "7")
    with pytest.raises(ValueError, match="at least 32"):
        create_app(unreachable)


def test_cost_retention_removes_only_expired_costs_from_cleared_runs(session_factory, proposal):
    expired = full_run(session_factory, proposal, task="Expired costs")
    mixed = full_run(session_factory, proposal, task="Old and recent costs")
    retained = full_run(session_factory, proposal, task="Run still in use")
    empty, _, _ = prepare(session_factory, task_text="Cleared before any model call")
    age(session_factory, expired, 100)
    with session_factory.begin() as session:
        month = month_start(session.scalar(select(func.timezone("UTC", func.now()))))
        previous = (month - timedelta(days=1)).replace(day=1)
        cutoff = (previous - timedelta(days=1)).replace(day=1)
        too_old = (cutoff - timedelta(days=1)).replace(day=1)
        session.get(Run, retained).requested_by = OWNER + 1
        mock = Run(task_text="Mock run without an owner")
        other = Run(workflow_version=WORKFLOW, github_repository_id=42, task_text="Ownerless run")
        session.add_all([mock, other])
        session.flush()
        mock_id, other_id = mock.id, other.id
        session.execute(
            update(ModelReservation)
            .where(ModelReservation.run_id.in_((expired, mixed, retained)))
            .values(budget_month=too_old)
        )
        for budget_month in (cutoff, month):
            session.add(
                ModelReservation(
                    id=uuid4(),
                    run_id=mixed,
                    budget_month=budget_month,
                    request_hash="h" * 64,
                    model="fixture",
                    input_tokens=1,
                    output_tokens=1,
                    maximum_cost_usd=Decimal("0.40"),
                )
            )
        session.flush()
        assert expire_inactive_runs(session, 90) == 1
        assert delete_account(session, OWNER) == 2
        old_reservations = (
            count(session, ModelReservation, expired) + count(session, ModelReservation, mixed) - 2
        )
        current_cost = monthly_cost(session, month)

    with session_factory() as session:
        assert prune_cost_ledger(session, 2) == (old_reservations, 2)
        session.rollback()
    with session_factory.begin() as session:
        assert prune_cost_ledger(session, 2) == (old_reservations, 2)
    with session_factory.begin() as session:
        for run_id in (expired, empty.id):
            assert session.get(Run, run_id) is None
            assert session.get(RunAnalysisContext, run_id) is None
        assert session.get(RunAnalysisContext, mixed).payload == EMPTY_CONTEXT
        assert session.scalars(
            select(ModelReservation.budget_month)
            .where(ModelReservation.run_id == mixed)
            .order_by(ModelReservation.budget_month)
        ).all() == [cutoff, month]
        assert monthly_cost(session, month) == current_cost == Decimal("0.40")
        assert session.get(RunAnalysisResult, retained) is not None
        assert count(session, ModelReservation, retained) > 0
        assert session.get(Run, mock_id) is not None
        assert session.get(Run, other_id) is not None
        assert prune_cost_ledger(session, 2) == (0, 0)


def test_cost_retention_is_validated_before_api_startup(monkeypatch):
    setting = "REFACTRA_COST_RETENTION_MONTHS"
    monkeypatch.delenv(setting, raising=False)
    assert cost_retention_months() == 12
    monkeypatch.setenv(setting, " 2 ")
    assert cost_retention_months() == 2
    unreachable = Settings("postgresql+psycopg://unused:unused@127.0.0.1:1/unused")
    for value, reason in (("1", "at least 2"), ("2.5", "a whole number")):
        monkeypatch.setenv(setting, value)
        with pytest.raises(ValueError, match=f"{setting} must be {reason}"):
            create_app(unreachable)


def test_worker_cleans_cleared_and_orphaned_artifacts(session_factory, tmp_path):
    mine, _, _ = prepare(session_factory)
    other, _, _ = prepare(session_factory)
    with session_factory.begin() as session:
        session.get(Run, other.id).requested_by = OWNER + 1
        assert delete_account(session, OWNER) == 1
    orphaned = uuid4()
    for run_id in (mine.id, other.id, orphaned):
        prepared = tmp_path / f"{run_id}-r1"
        prepared.mkdir()
        (prepared / "receipt.json").write_text("receipt")
        (tmp_path / f"{run_id}.asset").write_bytes(b"asset")
    unrelated = tmp_path / f"{mine.id}-review"
    unrelated.touch()
    for _ in range(2):
        clean_deleted_artifacts(session_factory, tmp_path)
    assert {p.name for p in tmp_path.iterdir()} == {
        unrelated.name,
        f"{other.id}-r1",
        f"{other.id}.asset",
    }
    with session_factory() as session:
        assert session.get(Run, other.id).requested_by == OWNER + 1


def test_deleting_and_signing_in_again_keeps_this_months_usage(session_factory):
    from refactra.models import DeletedUsage
    from refactra.usage_limits import UsageLimits, _now, month_start, monthly_cost, read_usage

    run, _, context = prepare(session_factory)
    with session_factory.begin() as session:
        save_analysis_context(session, context)
        enqueue_repository_analysis(session, run.id)
    analyze_fixture_run(session_factory)  # Settles a real model cost for the run.
    limits = UsageLimits.from_env()
    with session_factory() as session:
        before = read_usage(session, OWNER, limits)
        month = month_start(_now(session))
        spent = monthly_cost(session, month, OWNER)
    assert before.runs_today == 1 and spent > 0
    with session_factory.begin() as session:
        assert delete_account(session, OWNER) == 1
    with session_factory() as session:
        after = read_usage(session, OWNER, limits)
        stranger = read_usage(session, OWNER + 1, limits)
        stored = session.scalars(select(DeletedUsage)).all()
        assert monthly_cost(session, month, OWNER) == spent
        assert monthly_cost(session, month, OWNER + 1) == 0
    # The same GitHub account signing in again still has today's runs and this month's cost.
    assert (after.runs_today, after.month_cost_usd) == (before.runs_today, before.month_cost_usd)
    assert (stranger.runs_today, stranger.month_cost_usd) == (0, "0.00")
    # Only a fingerprint is kept, never the user ID itself.
    assert len(stored) == 1 and str(OWNER) not in stored[0].user_key
    # It is kept until the month ends, and the daily clean-up removes it then.
    with session_factory.begin() as session:
        prune_cost_ledger(session, 12)
        assert session.scalar(select(func.count()).select_from(DeletedUsage)) == 1
        session.scalars(select(DeletedUsage)).one().budget_month = (
            month - timedelta(days=1)
        ).replace(day=1)
    with session_factory.begin() as session:
        prune_cost_ledger(session, 12)
        assert session.scalar(select(func.count()).select_from(DeletedUsage)) == 0


def test_worker_prunes_only_old_artifacts(tmp_path):
    import os
    import time

    old, fresh = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"
    for run_id in (old, fresh):
        (tmp_path / f"{run_id}-r1").mkdir()
        (tmp_path / f"{run_id}.asset").write_bytes(b"asset")
    unrelated = tmp_path / "notes.txt"
    unrelated.write_text("keep")
    month_ago = time.time() - 30 * 86400
    for path in (tmp_path / f"{old}-r1", tmp_path / f"{old}.asset", unrelated):
        os.utime(path, (month_ago, month_ago))
    assert prune_old_artifacts(tmp_path, 14) == 2
    assert {p.name for p in tmp_path.iterdir()} == {f"{fresh}-r1", f"{fresh}.asset", "notes.txt"}


@pytest.fixture
def client(database, monkeypatch):
    monkeypatch.setenv("REFACTRA_GITHUB_CALLBACK_URL", f"{ORIGIN}{CALLBACK_PATH}")
    with TestClient(create_app(Settings("unused"), database), base_url=ORIGIN) as client:
        yield client


def post(client, confirm, *, trusted=True):
    headers = {"Origin": ORIGIN, "X-Refactra-CSRF": "1"} if trusted else {}
    return client.post("/api/v1/account/delete", json={"confirm_login": confirm}, headers=headers)


def test_the_endpoint_needs_a_trusted_origin_a_session_and_the_login(client, session_factory):
    prepare(session_factory)
    assert post(client, "owner", trusted=False).status_code == 403
    assert post(client, "owner").status_code == 401
    with session_factory.begin() as session:
        token = issue_session(session, GitHubIdentity(OWNER, "Owner-Name"))
    client.cookies.set("__Host-refactra_session", token, domain="refactra.example", path="/")
    assert post(client, "someone-else").json()["error"]["code"] == "confirmation_mismatch"
    response = post(client, " owner-name ")
    assert response.status_code == 200 and response.json() == {"deleted": True, "runs_cleared": 1}
    assert "__Host-refactra_session=" in response.headers["set-cookie"]
    with session_factory() as session:
        assert resolve_session(session, token) is None


def test_account_deleted_during_branch_lookup_cannot_create_a_run(
    browser, session_factory, monkeypatch
):
    client, *_ = browser
    pin = repository_routes.resolve_revision

    def delete_while_pinning(*args, **kwargs):
        revision = pin(*args, **kwargs)
        assert post(client, "old-login").status_code == 200
        return revision

    monkeypatch.setattr(repository_routes, "resolve_revision", delete_while_pinning)
    assert submit(client, prepare=False).status_code == 401
    with session_factory() as session:
        assert session.scalar(select(Run.id)) is None
