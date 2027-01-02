import threading
from datetime import timedelta
from time import monotonic, sleep
from uuid import uuid4

import pytest
from sqlalchemy import exc as sa_exc
from sqlalchemy import func, select

import refactra.worker as worker
import refactra.worker_health as worker_health
from refactra.models import Run, RunCommand, RunEvent, WorkerHeartbeat
from refactra.worker import claim_command
from refactra.worker_health import (
    HEARTBEAT_SLOT,
    MAX_COMMAND_ATTEMPTS,
    clear_heartbeat,
    record_heartbeat,
    runs_ahead,
    worker_status,
)


def mock_run(session_factory, task="Mock task", *, attempts=0, age=timedelta(0)):
    with session_factory.begin() as session:
        run = Run(task_text=task)
        session.add(run)
        session.flush()
        command = RunCommand(
            run_id=run.id,
            kind="START",
            dedupe_key=f"mock:{run.id}",
            attempts=attempts,
            available_at=session.scalar(select(func.now())) - age,
        )
        session.add(command)
        session.flush()
        return run.id, command.id


def test_runs_ahead_counts_running_and_earlier_queued_runs_only(session_factory):
    first, _ = mock_run(session_factory, "first", age=timedelta(minutes=3))
    second, _ = mock_run(session_factory, "second", age=timedelta(minutes=2))
    mine, _ = mock_run(session_factory, "mine", age=timedelta(minutes=1))
    later, _ = mock_run(session_factory, "later")
    with session_factory() as session:
        assert runs_ahead(session, mine) == 2
        assert runs_ahead(session, first) == 0
        assert runs_ahead(session, later) == 3
    claim_command(session_factory, "worker-a")  # "first" is now running: still ahead of everyone.
    with session_factory() as session:
        assert runs_ahead(session, mine) == 2
        assert runs_ahead(session, first) is None  # Nothing of its own is queued.
    with session_factory.begin() as session:
        running = session.scalar(select(RunCommand).where(RunCommand.run_id == first))
        running.lease_until = session.scalar(select(func.now())) - timedelta(seconds=1)
        delayed = session.scalar(select(RunCommand).where(RunCommand.run_id == second))
        delayed.available_at = session.scalar(select(func.now())) + timedelta(minutes=5)
    with session_factory() as session:
        # A job that outlasts its lease still runs; work scheduled for later is not ahead.
        assert runs_ahead(session, mine) == 1


def run_worker_once(monkeypatch, database):
    monkeypatch.setattr(worker, "make_engine", lambda _url: database)
    monkeypatch.setattr(worker, "WORKER_LOCK", uuid4().int >> 65)
    monkeypatch.setattr(worker.signal, "signal", lambda *_: None)
    monkeypatch.setenv("REFACTRA_ENABLE_MOCK", "true")
    monkeypatch.setattr("sys.argv", ["worker", "--once"])
    worker.main()


def stop_codes(session, run_id):
    return session.scalars(
        select(RunEvent.payload["code"].astext).where(
            RunEvent.run_id == run_id, RunEvent.event_type == "RUN_STOPPED"
        )
    ).all()


def test_heartbeat_reports_running_stale_and_missing_workers(session_factory):
    with session_factory() as session:
        assert worker_status(session).status == "missing"
    record_heartbeat(session_factory, "worker-a", "repository_workflow", started=True)
    with session_factory() as session:
        status = worker_status(session)
        assert (status.status, status.mode, status.healthy) == (
            "running",
            "repository_workflow",
            True,
        )
    with session_factory.begin() as session:
        beat = session.get(WorkerHeartbeat, HEARTBEAT_SLOT)
        beat.beat_at = session.scalar(select(func.now())) - timedelta(minutes=2)
    with session_factory() as session:
        assert worker_status(session).status == "stale"
    clear_heartbeat(session_factory, "another-worker")  # Only the slot's owner clears it.
    with session_factory() as session:
        assert worker_status(session).status == "stale"
    clear_heartbeat(session_factory, "worker-a")
    with session_factory() as session:
        assert worker_status(session).status == "missing"


def test_old_claimable_work_is_reported_as_a_stalled_queue(client, session_factory):
    record_heartbeat(session_factory, "worker-a", "mock", started=True)
    healthy = client.get("/health/worker")
    assert healthy.status_code == 200 and healthy.headers["cache-control"] == "no-store"
    assert healthy.json()["pending_commands"] == 0
    mock_run(session_factory, age=timedelta(minutes=10))
    stalled = client.get("/health/worker")
    assert stalled.status_code == 503
    body = stalled.json()
    assert body["status"] == "running" and body["stalled"] is True
    assert body["pending_commands"] == 1 and body["oldest_pending_seconds"] >= 600
    assert "run_id" not in stalled.text


def test_a_job_that_outlasts_its_lease_is_not_a_stalled_queue(session_factory):
    _, command_id = mock_run(session_factory, age=timedelta(minutes=10))
    claim_command(session_factory, "worker-a")
    record_heartbeat(session_factory, "worker-a", "mock", started=True)

    def stalled_after(lease_ended):
        with session_factory.begin() as session:
            session.get(RunCommand, command_id).lease_until = (
                session.scalar(select(func.now())) - lease_ended
            )
        with session_factory() as session:
            return worker_status(session).stalled

    assert not stalled_after(timedelta(seconds=30))
    assert stalled_after(timedelta(minutes=10))  # Nobody works on it or takes it again.


def age_heartbeat(session_factory):
    with session_factory.begin() as session:
        beat = session.get(WorkerHeartbeat, HEARTBEAT_SLOT)
        beat.beat_at = session.scalar(select(func.now())) - timedelta(minutes=2)


def status_within(session_factory, seconds, wanted="running"):
    """The worker's status as soon as it is the wanted one, or after the given time."""
    end = monotonic() + seconds
    while True:
        with session_factory() as session:
            status = worker_status(session).status
        if status == wanted or monotonic() > end:
            return status
        sleep(0.05)


@pytest.mark.parametrize(("max_job", "status"), [(1800, "running"), (0, "stale")])
def test_the_heartbeat_stays_fresh_during_a_job_up_to_the_longest_one(
    monkeypatch, database, session_factory, max_job, status
):
    mock_run(session_factory)
    monkeypatch.setattr(worker_health, "HEARTBEAT_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(worker_health, "MAX_JOB_SECONDS", max_job)
    seen = []

    def long_job(factory, _command_id, _worker_id):
        age_heartbeat(factory)  # As if the job had already run for two minutes.
        seen.append(status_within(factory, 10 if status == "running" else 1))
        return True

    monkeypatch.setattr(worker, "process_command", long_job)
    run_worker_once(monkeypatch, database)
    assert seen == [status]
    assert "heartbeat" not in {thread.name for thread in threading.enumerate()}
    with session_factory() as session:
        assert worker_status(session).status == "missing"  # No late beat after a clean exit.


def test_a_failed_beat_does_not_disturb_the_job(monkeypatch, database, session_factory, caplog):
    _, command_id = mock_run(session_factory)
    monkeypatch.setattr(worker_health, "HEARTBEAT_INTERVAL_SECONDS", 0.05)
    beats = threading.Semaphore(0)

    def unavailable(*_args, **_kwargs):
        beats.release()
        raise sa_exc.OperationalError("SELECT secret_value", {}, Exception("password=hunter2"))

    monkeypatch.setattr(worker_health, "record_heartbeat", unavailable)
    real = worker.process_command

    def job(*args):
        # A second attempt proves that the first failure did not end the beats.
        assert beats.acquire(timeout=10) and beats.acquire(timeout=10)
        return real(*args)

    monkeypatch.setattr(worker, "process_command", job)
    run_worker_once(monkeypatch, database)
    with session_factory() as session:
        assert session.get(RunCommand, command_id).status == "DONE"
    assert "heartbeat_failed" in caplog.text and "hunter2" not in caplog.text


def test_beats_do_not_hide_a_database_failure_of_the_job(monkeypatch, database, session_factory):
    mock_run(session_factory)
    monkeypatch.setattr(worker_health, "HEARTBEAT_INTERVAL_SECONDS", 0.05)

    def job(factory, *_):
        age_heartbeat(factory)
        assert status_within(factory, 10) == "running"
        raise sa_exc.OperationalError("SELECT 1", {}, Exception("connection lost"))

    monkeypatch.setattr(worker, "process_command", job)
    with pytest.raises(SystemExit) as stopped:
        run_worker_once(monkeypatch, database)
    assert stopped.value.code == 1
    assert "heartbeat" not in {thread.name for thread in threading.enumerate()}


def test_a_failing_command_stops_only_its_run_and_the_worker_keeps_serving(
    monkeypatch, database, session_factory
):
    poisoned_run, poisoned = mock_run(session_factory, "Poisoned")
    healthy_run, healthy = mock_run(session_factory, "Healthy")
    real = worker.process_command
    seen = []

    def process(factory, command_id, worker_id):
        with factory() as session:
            seen.append(worker_status(session).status)
        if command_id == poisoned:
            raise ValueError("Unexpected mock state; refusing to advance it.")
        return real(factory, command_id, worker_id)

    monkeypatch.setattr(worker, "process_command", process)
    run_worker_once(monkeypatch, database)  # Processes the poisoned command and returns.
    run_worker_once(monkeypatch, database)  # A later pass still serves the next run.

    assert seen == ["running", "running"]
    with session_factory() as session:
        assert session.get(RunCommand, poisoned).status == "FAILED"
        assert session.get(Run, poisoned_run).status == "FAILED"
        assert stop_codes(session, poisoned_run) == ["worker_command_failed"]
        failure = session.scalar(select(RunEvent).where(RunEvent.event_type == "COMMAND_FAILED"))
        assert failure.payload["error_type"] == "ValueError"
        assert "refusing" not in str(failure.payload)
        assert session.get(RunCommand, healthy).status == "DONE"
        assert session.get(Run, healthy_run).status == "NEEDS_HUMAN_REVIEW"
        assert worker_status(session).status == "missing"  # A clean exit clears the slot.


def test_data_the_database_refuses_fails_only_its_own_command(
    monkeypatch, database, session_factory
):
    run_id, command_id = mock_run(session_factory, "Poisoned")

    def process(factory, _command_id, _worker_id):
        with factory.begin() as session:
            session.add(RunEvent(run_id=run_id, event_type="NOTE", payload={"name": "\0"}))

    monkeypatch.setattr(worker, "process_command", process)
    run_worker_once(monkeypatch, database)  # Ends normally instead of stopping the worker.
    with session_factory() as session:
        assert session.get(RunCommand, command_id).status == "FAILED"
        assert session.get(Run, run_id).status == "FAILED"
        assert stop_codes(session, run_id) == ["worker_command_failed"]


def test_a_job_that_never_ends_is_failed_and_gives_up_the_worker(
    monkeypatch, database, session_factory
):
    run_id, command_id = mock_run(session_factory)
    monkeypatch.setattr(worker_health, "HEARTBEAT_INTERVAL_SECONDS", 0.05)
    monkeypatch.setattr(worker_health, "STUCK_JOB_SECONDS", 0)
    exits, ended = [], threading.Event()

    def leave(code):
        exits.append(code)
        ended.set()

    monkeypatch.setattr(worker.os, "_exit", leave)
    # The real process is gone by now; here the job has to end for the test to go on.
    monkeypatch.setattr(worker, "process_command", lambda *_: ended.wait(10))
    run_worker_once(monkeypatch, database)
    assert exits == [1]
    with session_factory() as session:
        assert session.get(RunCommand, command_id).status == "FAILED"
        assert session.get(Run, run_id).status == "FAILED"


def test_repeatedly_interrupted_commands_are_failed_instead_of_reclaimed(session_factory):
    run_id, command_id = mock_run(session_factory, attempts=MAX_COMMAND_ATTEMPTS)
    assert claim_command(session_factory, "worker") is None
    with session_factory() as session:
        assert session.get(RunCommand, command_id).status == "FAILED"
        assert session.get(Run, run_id).status == "FAILED"
        assert stop_codes(session, run_id) == ["command_attempts_exhausted"]


def test_capabilities_report_which_actions_a_running_worker_can_take(client, session_factory):
    def capabilities():
        body = client.get("/api/v1/capabilities").json()
        return (
            body["approvals_enabled"],
            body["analysis_worker_available"],
            body["publication_worker_available"],
        )

    assert capabilities() == (True, False, False)
    for mode, analysis, publication in [
        ("mock", False, False),
        ("repository_analysis", True, False),
        ("repository_candidate", False, False),
        ("repository_publication", False, True),
        ("repository_workflow", True, True),
    ]:
        record_heartbeat(session_factory, "worker-a", mode, started=True)
        assert capabilities() == (True, analysis, publication), mode
    # The exact text that the smoke test in deploy/deploy.sh looks for.
    assert '"publication_worker_available":true' in client.get("/api/v1/capabilities").text
    with session_factory.begin() as session:
        beat = session.get(WorkerHeartbeat, HEARTBEAT_SLOT)
        beat.beat_at = session.scalar(select(func.now())) - timedelta(minutes=2)
    assert capabilities() == (True, False, False)  # A stale worker can take no action.
    assert client.get("/api/v1/capabilities").json()["worker"] == {
        "status": "stale",
        "mode": "repository_workflow",
    }
