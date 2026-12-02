import os
from uuid import uuid4

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError

from refactra import database_roles
from refactra.account import delete_account, expire_inactive_runs, prune_cost_ledger
from refactra.analysis_context import save_analysis_context
from refactra.api import create_app
from refactra.auth_sessions import GitHubIdentity, issue_session, purge_expired_sessions
from refactra.candidate_patch import CandidatePatch
from refactra.candidate_results import save_validated_candidate
from refactra.config import Settings
from refactra.db import sessions
from refactra.github_webhooks import first_delivery
from refactra.monitoring import check_database
from refactra.publication_target import approve_publication_target, save_publication_target
from refactra.refactoring_plan import approve_refactoring_plan, save_refactoring_plan
from refactra.repository_analysis_worker import enqueue_repository_analysis
from refactra.repository_validation import ValidationResult
from refactra.worker_health import record_heartbeat

from .conftest import BACKEND_ROOT, migration_config
from .test_analysis_context import prepare
from .test_candidate_results import passing_patch
from .test_refactoring_plan import analyze_fixture_run
from .test_refactoring_plan import proposal as proposal  # noqa: F401 - pytest fixture


@pytest.fixture(params=["fresh", "upgrade"])
def role_database(request, monkeypatch):
    url = os.getenv("REFACTRA_TEST_DATABASE_URL")
    bootstrap = BACKEND_ROOT.parent.parent / "deploy/database-roles.sql"
    if not url or not bootstrap.is_file():
        pytest.skip("Requires a PostgreSQL test server and deploy/database-roles.sql.")
    # Roles are cluster-wide. Use fresh names as well as a disposable database.
    suffix = uuid4().hex
    db_name = f"refactra_roles_{suffix}"
    roles = {
        name: f"{name}_{suffix}"
        for name in ("refactra_migrate", "refactra_api", "refactra_worker", "refactra_monitor")
    }
    setup, grants = bootstrap.read_text(encoding="utf-8"), database_roles.GRANTS
    for name, test_name in roles.items():
        setup = setup.replace(name, test_name)
        grants = grants.replace(name, test_name)
    monkeypatch.setattr(database_roles, "GRANTS", grants)
    monkeypatch.chdir(BACKEND_ROOT)
    admin_url = make_url(url)
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.exec_driver_sql(f'CREATE DATABASE "{db_name}"')
    db_url = admin_url.set(database=db_name)
    bootstrap_admin = create_engine(db_url)
    runtimes = {}
    try:
        with bootstrap_admin.begin() as connection:
            if request.param == "upgrade":
                command.upgrade(migration_config(connection), "0025_webhook_deliveries")
                connection.exec_driver_sql(
                    "INSERT INTO user_access (github_user_id, github_login, status) "
                    "VALUES (777, 'existing', 'invited')"
                )
            connection.exec_driver_sql(setup, execution_options={"no_parameters": True})
            for login in roles.values():
                connection.exec_driver_sql(f"ALTER ROLE {login} PASSWORD 'test-password'")
        for name, login in roles.items():
            runtimes[name] = create_engine(db_url.set(username=login, password="test-password"))
        for _ in range(2):
            with runtimes["refactra_migrate"].begin() as connection:
                database_roles.upgrade_database(connection)
        with runtimes["refactra_api"].connect() as connection:
            assert connection.exec_driver_sql(
                "SELECT github_login FROM user_access WHERE github_user_id = 777"
            ).scalar() == ("existing" if request.param == "upgrade" else None)
        yield runtimes
    finally:
        bootstrap_admin.dispose()
        for engine in runtimes.values():
            engine.dispose()
        with admin.connect() as connection:
            connection.exec_driver_sql(f'DROP DATABASE "{db_name}" WITH (FORCE)')
            connection.exec_driver_sql(f"DROP ROLE IF EXISTS {', '.join(roles.values())}")
        admin.dispose()


def test_production_roles_support_the_workflow_and_reject_unneeded_access(role_database, proposal):
    api = role_database["refactra_api"]
    api_sessions = sessions(api)
    worker = sessions(role_database["refactra_worker"])
    monitor = sessions(role_database["refactra_monitor"])

    with TestClient(create_app(Settings("unused"), api)) as client:
        assert client.get("/health/ready").status_code == 200
    with api_sessions.begin() as session:
        issue_session(session, GitHubIdentity(123, "fixture"))
        assert first_delivery(session, "fixture-delivery")
    run, _, context = prepare(api_sessions)
    record_heartbeat(worker, "fixture", "repository_workflow", started=True)
    assert check_database(monitor) == []
    with worker.begin() as session:
        save_analysis_context(session, context)
        enqueue_repository_analysis(session, run.id)
        assert purge_expired_sessions(session) == 0
        assert expire_inactive_runs(session, 90) == 0
        assert prune_cost_ledger(session, 12) == (0, 0)
    analyze_fixture_run(worker)
    with worker.begin() as session:
        plan = save_refactoring_plan(session, run.id, proposal, expected_revision=0)
    with api_sessions.begin() as session:
        approve_refactoring_plan(
            session, run.id, plan_id=plan.id, revision=1, sha256=plan.sha256, actor_id=123
        )
    with worker.begin() as session:
        candidate = CandidatePatch(
            base_sha=run.base_sha,
            plan_sha256=plan.sha256,
            edits=[
                {"path": "src/cart.py", "action": "MODIFY", "content": "def cart(): return 2\n"}
            ],
        )
        check = ValidationResult(
            "python.pytest", ["tests/test_cart.py"], True, "PASSED", 0, 1, "passed", None, "fixture"
        )
        result = save_validated_candidate(
            session,
            run.id,
            candidate,
            b"--- a/src/cart.py\n",
            [check, passing_patch("src/cart.py")],
        )
        digest = save_publication_target(
            session,
            {
                "run_id": str(run.id),
                "result_id": str(result.id),
                "result_revision": result.revision,
                "result_sha256": result.sha256,
                "commit_sha": "b" * 40,
            },
        )
    with api_sessions.begin() as session:
        approval = approve_publication_target(
            session, run.id, result_id=result.id, target_sha256=digest, actor_id=123
        )
        assert approval.target_sha256 == digest
        assert delete_account(session, 123) == 1

    for role in ("refactra_api", "refactra_worker", "refactra_monitor"):
        for ddl in (
            "CREATE TABLE unexpected (id int)",
            "ALTER TABLE runs ADD COLUMN unexpected int",
        ):
            with pytest.raises(ProgrammingError, match="permission denied|must be owner"):
                with role_database[role].begin() as connection:
                    connection.exec_driver_sql(ddl)
    for role, statement in (
        ("refactra_api", "UPDATE model_reservations SET maximum_cost_usd = 0"),
        ("refactra_worker", "SELECT github_refresh_ciphertext FROM auth_sessions"),
        ("refactra_worker", "SELECT token_hash FROM auth_sessions"),
        ("refactra_monitor", "SELECT task_text FROM runs"),
        ("refactra_monitor", "DELETE FROM worker_heartbeats"),
    ):
        with pytest.raises(ProgrammingError, match="permission denied"):
            with role_database[role].begin() as connection:
                connection.exec_driver_sql(statement)
