"""A base branch that moved before publication stops with its own explanation."""

from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import select

import refactra.publication_pr as draft
from refactra.models import RunCommand, RunEvent
from refactra.publication_target import PUBLISH_CANDIDATE, BaseBranchMoved
from refactra.repository_analysis_worker import WORKFLOW
from refactra.repository_routes import _candidate_progress, publication_stop_code
from refactra.run_history import list_runs
from refactra.run_stages import PUBLICATION_FAILURE_MESSAGES
from refactra.worker import claim_command

from .test_analysis_context import prepare

MOVED = PUBLICATION_FAILURE_MESSAGES["publication_base_moved"]


def stopped_publication(session_factory, code):
    run, _, _ = prepare(session_factory, task_text="moved")
    with session_factory.begin() as session:
        command = RunCommand(
            run_id=run.id, kind=PUBLISH_CANDIDATE, status="FAILED", dedupe_key=str(uuid4())
        )
        session.add(command)
        session.flush()
        session.add(
            RunEvent(
                run_id=run.id,
                event_type="PUBLICATION_STOPPED",
                payload={"command_id": str(command.id), "code": code},
            )
        )
    return run


def test_the_worker_stops_a_moved_base_without_retrying(session_factory, monkeypatch, tmp_path):
    run, _, _ = prepare(session_factory, task_text="moved")
    with session_factory.begin() as session:
        session.add(RunCommand(run_id=run.id, kind=PUBLISH_CANDIDATE, dedupe_key="publish:fixture"))
    approval = SimpleNamespace(target_sha256="t" * 64, result_revision=1)
    monkeypatch.setattr(draft, "load_publication_approval", lambda *_: approval)
    monkeypatch.setattr(draft, "publication_command_key", lambda *_: "publish:fixture")

    def moved(*_, **__):
        raise BaseBranchMoved("The GitHub base branch moved after the run was pinned.")

    monkeypatch.setattr(draft, "push_approved_branch", moved)
    job = claim_command(session_factory, "worker", workflow=WORKFLOW, kind=PUBLISH_CANDIDATE)
    assert draft.process_approved_publication(session_factory, job, "worker", artifacts=tmp_path)
    with session_factory() as session:
        assert session.get(RunCommand, job).status == "FAILED"  # Retrying cannot help.
        payload = session.scalar(
            select(RunEvent.payload).where(RunEvent.event_type == "PUBLICATION_STOPPED")
        )
        assert payload["code"] == "publication_base_moved"


def test_history_and_progress_explain_a_moved_base(session_factory):
    run = stopped_publication(session_factory, "publication_base_moved")
    with session_factory() as session:
        [summary] = list_runs(session, 123).runs
        assert summary.stage == "failed" and summary.stop_reason == MOVED
        code = publication_stop_code(session, run.id)
    assert code == "publication_base_moved"
    progress = _candidate_progress((PUBLISH_CANDIDATE, "FAILED"), None, MOVED, None, None, code)
    assert progress.status == "failed" and progress.message == MOVED
    assert progress.stop_code == "publication_base_moved"
    assert "Start a similar task" in MOVED


def test_other_publication_stops_keep_the_general_message(session_factory):
    run = stopped_publication(session_factory, "publication_push_failed")
    with session_factory() as session:
        [summary] = list_runs(session, 123).runs
        assert summary.stop_reason == "The worker could not finish publishing the draft PR."
        assert publication_stop_code(session, run.id) is None
