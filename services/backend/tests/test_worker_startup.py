import json
import logging
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import exc as sa_exc
from sqlalchemy import func, select, text

import refactra.repository_validation as validation
import refactra.worker as worker
from refactra.auth_sessions import GitHubIdentity, issue_session
from refactra.models import AuthSession, Run, RunCommand
from refactra.publication_target import PUBLISH_CANDIDATE
from refactra.refactoring_plan import APPLY_PLAN_APPROVAL, GENERATE_PLAN
from refactra.repository_analysis_worker import GENERATE_CANDIDATE, WORKFLOW
from refactra.repository_candidate import VALIDATE_CANDIDATE
from refactra.snapshot_preparation import PREPARE_SNAPSHOT
from refactra.worker import claim_command
from refactra.worker_health import record_heartbeat, runs_ahead


def run_main(monkeypatch, engine, *args, lock=None):
    # Without an engine, any database connection attempt fails the test.
    monkeypatch.setattr(
        worker, "make_engine", (lambda _url: engine) if engine is not None else no_database
    )
    monkeypatch.setattr(worker, "WORKER_LOCK", lock or uuid4().int >> 65)
    monkeypatch.setattr(worker.signal, "signal", lambda *_: None)
    monkeypatch.setattr("sys.argv", ["worker", *args])
    worker.main()


def no_database(_url):
    pytest.fail("Startup errors must be reported before connecting to the database.")


@pytest.fixture
def directories(tmp_path):
    source, artifacts = tmp_path / "clone", tmp_path / "artifacts"
    source.mkdir()
    artifacts.mkdir()
    return ["--candidate-source", str(source), "--candidate-artifacts", str(artifacts)]


@pytest.fixture
def recorded(monkeypatch):
    """Record what the loop claims and how it reports its mode, without real processing."""
    calls = {"claims": [], "modes": [], "reconciled": 0}

    def claim(_session_factory, _worker_id, *, workflow, kind):
        calls["claims"].append((workflow, kind))

    def reconcile(_session_factory):
        calls["reconciled"] += 1
        return 0

    monkeypatch.setattr(worker, "claim_command", claim)
    monkeypatch.setattr(
        worker, "record_heartbeat", lambda _f, _w, mode, **_: calls["modes"].append(mode)
    )
    monkeypatch.setattr(worker, "clear_heartbeat", lambda *_: None)
    monkeypatch.setattr(worker, "reconcile_validation_containers", reconcile)
    monkeypatch.setattr(worker, "OpenAIAnalysisProvider", lambda key: ("provider", key))
    monkeypatch.setenv("REFACTRA_OPENAI_API_KEY", "fixture-key")
    monkeypatch.setenv("REFACTRA_ENABLE_MOCK", "true")
    return calls


@pytest.mark.parametrize(
    "args",
    [
        ["--repository-workflow"],
        ["--repository-analysis", "--candidate-source", "."],
        ["--repository-candidate", "--candidate-source", "missing", "--candidate-artifacts", "x"],
        ["--repository-analysis", "--repository-approval"],
    ],
)
def test_invalid_mode_and_directory_flags_exit_before_connecting(monkeypatch, args):
    with pytest.raises(SystemExit) as stopped:
        run_main(monkeypatch, None, *args)
    assert stopped.value.code == 2


@pytest.mark.parametrize(
    ("runtime", "docker", "code"),
    [
        ("runsc", None, 1),  # No answer, such as from a Docker that still starts at boot.
        ("runsc", '{"runc": {}}', 2),
        ("not a name", '{"runsc": {}}', 2),
    ],
)
def test_only_a_docker_that_does_not_answer_is_worth_a_restart(
    monkeypatch, tmp_path, runtime, docker, code
):
    def answer(*_args, **_kwargs):
        if docker is None:
            raise validation.RepositoryValidationError("Docker info failed.")
        return docker

    monkeypatch.setattr(validation, "_docker", answer)
    monkeypatch.setenv(validation.RUNTIME_ENV, runtime)
    flags = ["--repository-workflow", "--candidate-artifacts", str(tmp_path)]
    with pytest.raises(SystemExit) as stopped:
        run_main(monkeypatch, None, *flags)
    assert stopped.value.code == code


def test_an_invalid_bot_identity_stops_the_worker_before_it_connects(monkeypatch):
    monkeypatch.setenv("REFACTRA_GITHUB_APP_SLUG", "refactra-app")
    monkeypatch.setenv("REFACTRA_GITHUB_BOT_USER_ID", "not-a-number")
    monkeypatch.setenv("REFACTRA_ENABLE_MOCK", "true")
    with pytest.raises(SystemExit) as stopped:
        run_main(monkeypatch, None)
    assert "REFACTRA_GITHUB_BOT_USER_ID" in str(stopped.value.code)


def test_invalid_cost_retention_stops_the_worker_before_it_connects(monkeypatch, capsys):
    monkeypatch.setenv("REFACTRA_COST_RETENTION_MONTHS", "1")
    with pytest.raises(SystemExit) as stopped:
        run_main(monkeypatch, None, "--once")
    assert stopped.value.code == 2
    assert "REFACTRA_COST_RETENTION_MONTHS must be at least 2 months" in capsys.readouterr().err


def test_a_model_without_prices_stops_the_worker_before_it_connects(monkeypatch, capsys):
    monkeypatch.setenv("REFACTRA_OPENAI_API_KEY", "fixture-key")
    monkeypatch.setenv("REFACTRA_OPENAI_MODEL", "gpt-6-mini")
    with pytest.raises(SystemExit) as stopped:
        run_main(monkeypatch, None, "--repository-analysis")
    assert stopped.value.code == 2
    assert "REFACTRA_OPENAI_INPUT_USD_PER_MILLION" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("args", "env", "message"),
    [
        (["--repository-analysis"], {}, "Repository model work requires REFACTRA_OPENAI_API_KEY."),
        ([], {"REFACTRA_ENABLE_MOCK": "false"}, "Mock mode is disabled."),
    ],
)
def test_missing_key_or_disabled_mock_mode_stop_with_a_clear_message(
    monkeypatch, args, env, message
):
    monkeypatch.delenv("REFACTRA_OPENAI_API_KEY", raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit) as stopped:
        run_main(monkeypatch, None, *args)
    assert stopped.value.code == message


def test_health_flag_reports_the_heartbeat(monkeypatch, database, session_factory):
    with pytest.raises(SystemExit) as missing:
        run_main(monkeypatch, database, "--health")
    assert missing.value.code == 1
    record_heartbeat(session_factory, "worker-a", "mock", started=True)
    with pytest.raises(SystemExit) as running:
        run_main(monkeypatch, database, "--health")
    assert running.value.code == 0


@pytest.mark.parametrize(
    ("flags", "with_directories", "mode", "kinds"),
    [
        ([], False, "mock", ["START"]),
        (["--repository-analysis"], False, "repository_analysis", [PREPARE_SNAPSHOT, "START"]),
        (["--repository-approval"], False, "repository_approval", [APPLY_PLAN_APPROVAL]),
        (
            ["--repository-candidate"],
            False,
            "repository_candidate",
            [GENERATE_CANDIDATE, APPLY_PLAN_APPROVAL],
        ),
        (
            ["--repository-candidate"],
            True,
            "repository_publication",
            [GENERATE_CANDIDATE, VALIDATE_CANDIDATE, PUBLISH_CANDIDATE, APPLY_PLAN_APPROVAL],
        ),
        (
            ["--repository-workflow"],
            True,
            "repository_workflow",
            [
                GENERATE_CANDIDATE,
                VALIDATE_CANDIDATE,
                PUBLISH_CANDIDATE,
                APPLY_PLAN_APPROVAL,
                GENERATE_PLAN,
                PREPARE_SNAPSHOT,
                "START",
            ],
        ),
    ],
)
def test_each_mode_claims_all_its_stages_together(
    monkeypatch, database, recorded, directories, flags, with_directories, mode, kinds
):
    run_main(monkeypatch, database, "--once", *flags, *(directories if with_directories else []))
    workflow = "mock-v0.1" if mode == "mock" else WORKFLOW
    assert recorded["claims"] == [(workflow, kinds)]
    assert recorded["modes"] == [mode]
    # Only workers with an artifact directory run validation, so only they reconcile runners.
    assert recorded["reconciled"] == (1 if with_directories else 0)


def queue_command(session_factory, kind, age=timedelta(0), *, workflow=WORKFLOW):
    with session_factory.begin() as session:
        run = Run(workflow_version=workflow, task_text=kind)
        session.add(run)
        session.flush()
        available_at = session.scalar(select(func.now())) - age
        command = RunCommand(
            run_id=run.id, kind=kind, dedupe_key=f"queued:{run.id}", available_at=available_at
        )
        session.add(command)
        session.flush()
        return run.id, command.id


def test_the_worker_takes_runs_in_the_order_users_are_told(
    monkeypatch, database, session_factory, recorded, directories
):
    """A new run that waited longest goes before later steps of other runs."""
    waiting = ["START", VALIDATE_CANDIDATE, GENERATE_CANDIDATE, PREPARE_SNAPSHOT]
    runs = [
        queue_command(session_factory, kind, timedelta(minutes=9 - 2 * place))[0]
        for place, kind in enumerate(waiting)
    ]
    with session_factory() as session:
        assert [runs_ahead(session, run_id) for run_id in runs] == [0, 1, 2, 3]
    monkeypatch.setattr(worker, "claim_command", claim_command)
    taken = []
    for name, kind in [
        ("process_repository_analysis", "START"),
        ("process_candidate_validation", VALIDATE_CANDIDATE),
        ("process_repository_candidate", GENERATE_CANDIDATE),
        ("process_snapshot_preparation", PREPARE_SNAPSHOT),
    ]:
        monkeypatch.setattr(worker, name, lambda *_, _kind=kind, **__: taken.append(_kind) or True)
    for _ in waiting:
        run_main(monkeypatch, database, "--once", "--repository-workflow", *directories)
    assert taken == waiting


def test_the_worker_loop_deletes_long_expired_sessions(
    monkeypatch, database, session_factory, recorded
):
    with session_factory.begin() as session:
        old = issue_session(session, GitHubIdentity(user_id=1, login="old"))
        active = issue_session(session, GitHubIdentity(user_id=2, login="active"))
        now = session.scalar(select(func.now()))
        stored = session.scalar(select(AuthSession).where(AuthSession.github_user_id == 1))
        stored.created_at, stored.expires_at = now - timedelta(hours=10), now - timedelta(hours=2)
    assert old and active
    run_main(monkeypatch, database, "--once")
    with session_factory() as session:
        assert list(session.scalars(select(AuthSession.github_login))) == ["active"]


def test_the_worker_loop_removes_empty_cleared_runs(
    monkeypatch, database, session_factory, recorded
):
    with session_factory.begin() as session:
        cleared = Run(
            workflow_version=WORKFLOW,
            base_branch="deleted",
            status="FAILED",
            task_text="Cleared run",
        )
        session.add(cleared)
        session.flush()
        run_id = cleared.id
    run_main(monkeypatch, database, "--once")
    with session_factory() as session:
        assert session.get(Run, run_id) is None


def test_the_workflow_worker_runs_without_a_local_clone(monkeypatch, database, recorded, tmp_path):
    """On a server the worker reads each run's pinned commit from GitHub, so no clone is needed."""
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    run_main(
        monkeypatch,
        database,
        "--once",
        "--repository-workflow",
        "--candidate-artifacts",
        str(artifacts),
    )
    assert recorded["modes"] == ["repository_workflow"]
    assert recorded["reconciled"] == 1


@pytest.mark.parametrize(
    ("flags", "kind", "processor"),
    [
        ([], "START", "process_command"),
        (["--repository-analysis"], "START", "process_repository_analysis"),
        (["--repository-workflow"], "START", "process_repository_analysis"),
        (["--repository-workflow"], PREPARE_SNAPSHOT, "process_snapshot_preparation"),
        (["--repository-workflow"], GENERATE_PLAN, "process_initial_plan"),
        (["--repository-workflow"], APPLY_PLAN_APPROVAL, "process_repository_plan_approval"),
        (["--repository-workflow"], GENERATE_CANDIDATE, "process_repository_candidate"),
        (["--repository-workflow"], VALIDATE_CANDIDATE, "process_candidate_validation"),
        (["--repository-workflow"], PUBLISH_CANDIDATE, "process_approved_publication"),
    ],
)
def test_each_claimed_stage_reaches_its_processor(
    monkeypatch, database, session_factory, recorded, directories, caplog, flags, kind, processor
):
    caplog.set_level(logging.INFO, logger="refactra.worker")
    workflow = WORKFLOW if flags else "mock-v0.1"
    _, command_id = queue_command(session_factory, kind, workflow=workflow)
    routed = []
    names = [
        "process_command",
        "process_repository_analysis",
        "process_snapshot_preparation",
        "process_initial_plan",
        "process_repository_plan_approval",
        "process_repository_candidate",
        "process_candidate_validation",
        "process_approved_publication",
    ]
    for name in names:

        def record(*args, _name=name, **kwargs):
            routed.append((_name, args, kwargs))
            return False  # Report a lost claim to exercise that log path too.

        monkeypatch.setattr(worker, name, record)

    monkeypatch.setattr(worker, "claim_command", claim_command)
    extra = directories if "--repository-workflow" in flags else []
    run_main(monkeypatch, database, "--once", *flags, *extra)

    ((name, args, kwargs),) = routed
    assert name == processor and args[1] == command_id
    if processor in {"process_repository_candidate", "process_initial_plan"}:
        assert args[3] == ("provider", "fixture-key")
    if processor == "process_repository_analysis":
        assert kwargs["queue_plan"] == ("--repository-workflow" in flags)
    if processor in {"process_candidate_validation", "process_approved_publication"}:
        assert kwargs["artifacts"] is not None and kwargs["source"] is not None
    if processor == "process_candidate_validation":
        assert recorded["reconciled"] == 2  # At startup, and again before validating.
    events = [json.loads(r.getMessage()) for r in caplog.records if r.getMessage().startswith("{")]
    assert {"event": "command_claim_lost", "stage": kind}.items() <= events[-1].items()


def test_a_held_execution_slot_stops_a_second_worker(monkeypatch, database, recorded):
    lock = uuid4().int >> 65
    with database.connect().execution_options(isolation_level="AUTOCOMMIT") as other:
        assert other.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": lock})
        with pytest.raises(SystemExit) as stopped:
            run_main(monkeypatch, database, "--once", lock=lock)
        other.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": lock})
    assert stopped.value.code == "Another Refactra worker holds the local execution slot."
    assert recorded["claims"] == []


def test_a_database_failure_stops_the_worker_with_safe_details(
    monkeypatch, database, recorded, caplog
):
    def unavailable(*_args, **_kwargs):
        raise sa_exc.OperationalError("SELECT secret_value", {}, Exception("password=hunter2"))

    monkeypatch.setattr(worker, "claim_command", unavailable)
    with pytest.raises(SystemExit) as stopped:
        run_main(monkeypatch, database, "--once")
    assert stopped.value.code == 1
    (stop,) = [
        json.loads(r.getMessage()) for r in caplog.records if "worker_stopped" in r.getMessage()
    ]
    assert (stop["reason"], stop["category"], stop["error_type"]) == (
        "database_error",
        "connectivity",
        "OperationalError",
    )
    assert "hunter2" not in caplog.text and "secret_value" not in caplog.text
