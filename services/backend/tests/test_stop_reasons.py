"""A stopped run says why, in the same words in the history and on its page."""

import json

import pytest
from fastapi import Response
from sqlalchemy import select

import refactra.repository_plan_worker as planner
from refactra.analysis_context import save_analysis_context
from refactra.models import RunCommand, RunEvent
from refactra.openai_analysis import PRICING, AnalysisResult
from refactra.publication_target import PUBLISH_CANDIDATE
from refactra.refactoring_plan import (
    GENERATE_PLAN,
    PlanFeedback,
    load_refactoring_plan,
    queue_plan_feedback,
)
from refactra.repository_analysis_worker import (
    GENERATE_CANDIDATE,
    WORKFLOW,
    enqueue_repository_analysis,
)
from refactra.repository_candidate import VALIDATE_CANDIDATE, VALIDATION_REPAIR_EVENT
from refactra.repository_routes import _candidate_progress, _plan_response
from refactra.run_history import list_runs
from refactra.run_stages import (
    LIMIT_MESSAGES,
    RUN_LIMIT,
    STOP_EVENTS,
    analysis_failure,
    candidate_failure,
    latest_events,
    plan_failure,
)
from refactra.worker import claim_command

from .test_analysis_context import prepare
from .test_refactoring_plan import analyze_fixture_run
from .test_refactoring_plan import proposal as proposal


class Provider:
    """Answers every planning request with the next proposal."""

    pricing = PRICING

    def __init__(self, proposal):
        self.proposal, self.calls = proposal, 0

    def count_input_tokens(self, _request):
        return 9_500

    def _generate(self, _request):
        self.calls += 1
        text = json.dumps({**self.proposal, "summary": f"Plan {self.calls}.", "title": "Cart"})
        return AnalysisResult(f"response-{self.calls}", text, (9_500, 1_000))


def work(session_factory, provider):
    job = claim_command(session_factory, "worker", workflow=WORKFLOW, kind=GENERATE_PLAN)
    assert planner.process_initial_plan(session_factory, job, "worker", provider)


@pytest.fixture
def planned(session_factory, proposal, monkeypatch):
    monkeypatch.setattr(planner, "authorize_plan", lambda _run: None)
    run, _, context = prepare(session_factory)
    with session_factory.begin() as session:
        save_analysis_context(session, context)
        enqueue_repository_analysis(session, run.id)
    analyze_fixture_run(session_factory, queue_plan=True)
    return run, Provider(proposal)


def ask(session_factory, run, notes):
    with session_factory.begin() as session:
        plan = load_refactoring_plan(session, run.id)
        feedback = PlanFeedback(expected_revision=plan.revision, notes=notes, answers=[])
        queue_plan_feedback(session, run.id, feedback)


def read(session_factory, run):
    with session_factory() as session:
        plan = load_refactoring_plan(session, run.id)
        [summary] = list_runs(session, 123).runs
        return _plan_response(session, plan, Response(), latest=True), summary


def test_a_plan_without_room_for_updates_says_what_to_do(session_factory, planned):
    run, provider = planned
    work(session_factory, provider)
    for update in range(8):
        ask(session_factory, run, f"Change {update}")
        assert read(session_factory, run)[1].stage == "analyzing"  # It waits for the worker.
        work(session_factory, provider)
        plan, summary = read(session_factory, run)
        assert summary.stage == "plan_ready"
        if plan.feedback_status == "failed":
            break
    assert "Approve this plan, or start a similar task" in plan.feedback_error


@pytest.mark.parametrize("limit", ["user_monthly_cost", "monthly_cost"])
def test_a_used_up_allowance_is_named_wherever_it_stops_a_run(
    session_factory, planned, monkeypatch, limit
):
    run, provider = planned
    name = "REFACTRA_USER_MONTHLY_USD" if limit == "user_monthly_cost" else "REFACTRA_MONTHLY_USD"
    monkeypatch.setenv("REFACTRA_OWNER_RESERVE_USD", "0")
    monkeypatch.setenv(name, "0.0001")
    work(session_factory, provider)
    with session_factory() as session:
        [summary] = list_runs(session, 123).runs
        stop = session.scalar(
            select(RunEvent.payload).where(RunEvent.event_type == "PLAN_GENERATION_FAILED")
        )
    assert provider.calls == 0 and stop["limit"] == limit
    assert summary.stage == "failed" and summary.stop_reason == LIMIT_MESSAGES[limit]


@pytest.mark.parametrize(
    "kind,events,message",
    [
        (
            GENERATE_CANDIDATE,
            {"CANDIDATE_GENERATION_FAILED": {"code": "candidate_budget_exceeded"}},
            RUN_LIMIT,
        ),
        (
            GENERATE_CANDIDATE,
            {
                "CANDIDATE_GENERATION_FAILED": {
                    "code": "candidate_generation_failed",
                    "rejection": "A file was changed outside the plan.",
                }
            },
            "The model's change was rejected twice: A file was changed outside the plan.",
        ),
        (
            VALIDATE_CANDIDATE,
            {
                VALIDATION_REPAIR_EVENT: {"detail": "VC1 exited with code 1."},
                "CANDIDATE_VALIDATION_STOPPED": {"detail": "VC2 exited with code 1."},
            },
            "The change failed its checks after one automatic repair: VC2 exited with code 1.",
        ),
        (VALIDATE_CANDIDATE, {}, "Candidate validation failed."),
    ],
)
def test_the_history_and_the_run_page_give_the_same_reason(session_factory, kind, events, message):
    run, _, _ = prepare(session_factory, task_text="stopped")
    with session_factory.begin() as session:
        session.add(RunCommand(run_id=run.id, kind=kind, status="FAILED", dedupe_key="stopped"))
        for name, payload in events.items():
            session.add(RunEvent(run_id=run.id, event_type=name, payload=payload))
            session.flush()
    with session_factory() as session:
        [summary] = list_runs(session, 123).runs
        saved = latest_events(session, [run.id], STOP_EVENTS).get(run.id, {})
    assert summary.stop_reason == message
    assert _candidate_progress((kind, "FAILED"), None, saved).message == message


def test_unknown_or_old_stops_keep_a_general_reason():
    assert analysis_failure({}) == ("analysis_failed", "Analysis could not be completed.")
    assert analysis_failure({"code": "analysis_budget_exceeded"})[1] == RUN_LIMIT
    assert plan_failure({"code": "plan_budget_exceeded"}) == RUN_LIMIT
    assert plan_failure({}) == "The worker could not generate a plan. Start the run again."
    assert candidate_failure(
        PUBLISH_CANDIDATE, {"PUBLICATION_STOPPED": {"code": "unknown"}}
    ).startswith("The worker could not finish")
