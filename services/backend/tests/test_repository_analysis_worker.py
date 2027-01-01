from datetime import timedelta

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from sqlalchemy import func, select

from refactra import repository_analysis_worker as analysis_worker
from refactra.analysis_context import save_analysis_context
from refactra.github_app import GitHubAppError
from refactra.github_webhooks import STOP_CODE, stop_runs
from refactra.models import ModelReservation, Run, RunAnalysisResult, RunCommand, RunEvent
from refactra.openai_analysis import (
    AnalysisProviderError,
    OpenAIAnalysisProvider,
    execute_read_only_analysis,
)
from refactra.repository_analysis_worker import (
    ACCESS_RETRY_ATTEMPTS,
    ANALYSIS_ACCESS_RETRY,
    GENERATE_PLAN,
    WORKFLOW,
    enqueue_repository_analysis,
    process_repository_analysis,
)
from refactra.run_access import RepositoryAuthorizer, RunAccessDenied, authorize_run_repository
from refactra.worker import claim_command

from .test_analysis_context import prepare
from .test_openai_analysis import response


@pytest.fixture
def queued(session_factory):
    run, _, context = prepare(session_factory)
    with session_factory.begin() as session:
        with pytest.raises(ValueError, match="saved analysis context"):
            enqueue_repository_analysis(session, run.id)
        save_analysis_context(session, context)
        command_id = enqueue_repository_analysis(session, run.id)
        assert enqueue_repository_analysis(session, run.id) == command_id
    return run.id, command_id


@pytest.mark.parametrize(
    ("outcome", "code"),
    [
        ("complete", "analysis_ready"),
        ("incomplete", "analysis_provider_failed"),
        ("timeout", "analysis_outcome_unknown"),
    ],
)
def test_worker_persists_analysis_or_safe_failure(session_factory, queued, outcome, code):
    run_id, command_id = queued
    calls = []

    def handle(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 100}
            )
        with session_factory() as session:
            assert session.get(ModelReservation, command_id).settled_at is None
            assert session.get(Run, run_id).status == "ANALYZING"
        if outcome == "timeout":
            raise httpx.ReadTimeout("private upstream error", request=request)
        payload = response()
        if outcome == "incomplete":
            payload["status"] = "incomplete"
        return httpx.Response(200, json=payload)

    provider = OpenAIAnalysisProvider("test-key", httpx.MockTransport(handle))
    assert claim_command(session_factory, "mock") is None
    assert claim_command(session_factory, "worker", workflow=WORKFLOW) == command_id
    assert process_repository_analysis(
        session_factory, command_id, "worker", provider, authorize=lambda _run: None
    )
    assert claim_command(session_factory, "worker", workflow=WORKFLOW) is None
    assert calls == ["/v1/responses/input_tokens", "/v1/responses"]
    with session_factory() as session:
        result = session.get(RunAnalysisResult, run_id)
        assert (session.get(ModelReservation, command_id).settled_at is None) == (
            outcome == "timeout"
        )
        run = session.get(Run, run_id)
        command = session.get(RunCommand, command_id)
        if outcome == "complete":
            assert (run.status, command.status) == ("NEEDS_HUMAN_REVIEW", "DONE")
            assert result.analysis_text == "src/cart.py:1 needs review"
            assert result.reservation_id == command_id
        else:
            assert (run.status, command.status) == ("FAILED", "FAILED")
            assert result is None
        event = session.scalar(select(RunEvent).where(RunEvent.event_type == "RUN_STOPPED"))
        assert event.payload == {"code": code}


OWNER = {"requested_by": 123, "github_repository_id": 42, "github_installation_id": 77}


def test_an_uninvited_owner_is_denied_locally_without_credentials(monkeypatch):
    monkeypatch.setenv("REFACTRA_ALLOWED_GITHUB_USER_IDS", "123")
    monkeypatch.delenv("REFACTRA_GITHUB_PRIVATE_KEY_PATH", raising=False)
    with pytest.raises(RunAccessDenied):
        authorize_run_repository(Run(**(OWNER | {"requested_by": 7})))


@pytest.mark.parametrize("github_says", [404, 78])
def test_a_removed_or_moved_installation_is_denied_before_any_token(
    monkeypatch, tmp_path, github_says
):
    key = tmp_path / "app.pem"
    key.write_bytes(
        rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    for name, value in {
        "REFACTRA_ALLOWED_GITHUB_USER_IDS": "123",
        "REFACTRA_GITHUB_CLIENT_ID": "fixture-client",
        "REFACTRA_GITHUB_PRIVATE_KEY_PATH": str(key),
    }.items():
        monkeypatch.setenv(name, value)
    paths = []

    def github(request):
        paths.append(request.url.path)
        if github_says == 404:
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(200, json={"id": github_says})

    authorizer = RepositoryAuthorizer(transport=httpx.MockTransport(github))
    with pytest.raises(RunAccessDenied):
        authorize_run_repository(Run(**OWNER), authorizer)
    assert paths == ["/repositories/42/installation"]


def _recording_provider(calls):
    def handle(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 100}
            )
        return httpx.Response(200, json=response())

    return OpenAIAnalysisProvider("test-key", httpx.MockTransport(handle))


def _stop_code(session):
    event = session.scalar(select(RunEvent).where(RunEvent.event_type == "RUN_STOPPED"))
    return event.payload["code"]


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (RunAccessDenied("Removed from the allowlist."), "analysis_access_revoked"),
        (HTTPException(403, "Write access was removed."), "analysis_access_revoked"),
        (KeyError("REFACTRA_GITHUB_CLIENT_ID"), "analysis_access_unconfigured"),
        (OSError("Private key is missing."), "analysis_access_unconfigured"),
    ],
)
def test_lost_or_unusable_access_stops_before_any_provider_call(
    session_factory, queued, failure, code
):
    run_id, command_id = queued
    calls = []

    def authorize(run):
        assert run.id == run_id
        raise failure

    assert claim_command(session_factory, "worker", workflow=WORKFLOW) == command_id
    assert process_repository_analysis(
        session_factory, command_id, "worker", _recording_provider(calls), authorize=authorize
    )
    assert calls == []
    with session_factory() as session:
        assert session.get(ModelReservation, command_id) is None
        assert session.get(Run, run_id).status == "FAILED"
        assert session.get(RunCommand, command_id).status == "FAILED"
        assert _stop_code(session) == code


@pytest.mark.parametrize("recovers", [True, False])
def test_temporary_github_failure_retries_without_provider_calls(session_factory, queued, recovers):
    run_id, command_id = queued
    calls = []
    provider = _recording_provider(calls)

    def unavailable(_run):
        raise GitHubAppError("GitHub repository permissions could not be verified.")

    for attempt in range(1, ACCESS_RETRY_ATTEMPTS + 1):
        assert claim_command(session_factory, "worker", workflow=WORKFLOW) == command_id
        authorize = (lambda _run: None) if recovers and attempt == 2 else unavailable
        assert process_repository_analysis(
            session_factory, command_id, "worker", provider, authorize=authorize
        )
        with session_factory.begin() as session:
            command = session.get(RunCommand, command_id)
            if command.status != "PENDING":
                break
            assert calls == [] and session.get(Run, run_id).status == "ANALYZING"
            assert command.available_at > session.scalar(select(func.now()))
            assert claim_command(session_factory, "early", workflow=WORKFLOW) is None
            command.available_at = session.scalar(select(func.now()))

    with session_factory() as session:
        retries = session.scalars(
            select(RunEvent.payload).where(RunEvent.event_type == ANALYSIS_ACCESS_RETRY)
        ).all()
        if recovers:
            assert retries == [{"code": "analysis_access_unavailable", "attempt": 1}]
            assert calls == ["/v1/responses/input_tokens", "/v1/responses"]
            assert session.get(Run, run_id).status == "NEEDS_HUMAN_REVIEW"
            assert _stop_code(session) == "analysis_ready"
        else:
            assert len(retries) == ACCESS_RETRY_ATTEMPTS - 1
            assert calls == []
            assert session.get(ModelReservation, command_id) is None
            assert session.get(Run, run_id).status == "FAILED"
            assert _stop_code(session) == "analysis_access_unavailable"


class _Crash(BaseException):
    """Simulate the worker process dying; not caught by worker error handling."""


def _plan_commands(session, run_id):
    return session.scalars(
        select(RunCommand).where(RunCommand.run_id == run_id, RunCommand.kind == GENERATE_PLAN)
    ).all()


def test_crash_after_settlement_keeps_the_paid_result_and_one_successor(
    session_factory, queued, monkeypatch
):
    run_id, command_id = queued
    calls = []
    real_execute = analysis_worker.execute_read_only_analysis

    def execute_then_crash(*args, **kwargs):
        real_execute(*args, **kwargs)
        raise _Crash()

    monkeypatch.setattr(analysis_worker, "execute_read_only_analysis", execute_then_crash)
    assert claim_command(session_factory, "worker", workflow=WORKFLOW) == command_id
    with pytest.raises(_Crash):
        process_repository_analysis(
            session_factory,
            command_id,
            "worker",
            _recording_provider(calls),
            queue_plan=True,
            authorize=lambda _run: None,
        )

    assert calls == ["/v1/responses/input_tokens", "/v1/responses"]
    assert claim_command(session_factory, "restart", workflow=WORKFLOW) is None
    with session_factory() as session:
        assert session.get(ModelReservation, command_id).settled_at is not None
        assert session.get(RunAnalysisResult, run_id).reservation_id == command_id
        assert session.get(Run, run_id).status == "NEEDS_HUMAN_REVIEW"
        assert session.get(RunCommand, command_id).status == "DONE"
        assert len(_plan_commands(session, run_id)) == 1
        assert _stop_code(session) == "analysis_ready"


def test_restart_advances_a_saved_result_without_resending(session_factory, queued):
    run_id, command_id = queued
    calls = []
    provider = _recording_provider(calls)

    def save_result_only(session, result):
        # The result committed with settlement, but the command was never completed.
        session.add(
            RunAnalysisResult(
                run_id=run_id,
                reservation_id=command_id,
                response_id=result.response_id,
                analysis_text=result.text,
            )
        )

    assert claim_command(session_factory, "old", workflow=WORKFLOW) == command_id
    execute_read_only_analysis(
        session_factory, run_id, command_id, provider, save_response=save_result_only
    )
    with session_factory.begin() as session:
        session.get(RunCommand, command_id).lease_until = session.scalar(
            select(func.now())
        ) - timedelta(seconds=1)
    assert claim_command(session_factory, "new", workflow=WORKFLOW) == command_id
    assert process_repository_analysis(
        session_factory,
        command_id,
        "new",
        provider,
        queue_plan=True,
        authorize=lambda _run: pytest.fail("A saved result needs no new authorization."),
    )

    assert calls == ["/v1/responses/input_tokens", "/v1/responses"]
    assert claim_command(session_factory, "new", workflow=WORKFLOW) is None
    with session_factory() as session:
        assert session.get(Run, run_id).status == "NEEDS_HUMAN_REVIEW"
        assert session.get(RunCommand, command_id).status == "DONE"
        assert len(_plan_commands(session, run_id)) == 1
        assert _stop_code(session) == "analysis_ready"


@pytest.mark.parametrize("outcome", ["complete", "timeout", "access_lost"])
def test_a_run_stopped_while_the_worker_is_busy_stays_stopped(session_factory, queued, outcome):
    run_id, command_id = queued
    stopped = []

    def remove_app():
        # The webhook arrives after the worker claimed the command.
        with session_factory.begin() as session:
            assert stop_runs(session, 77, None) == 1
        with session_factory() as session:
            stopped.append(session.get(Run, run_id).version)

    def handle(request):
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 100}
            )
        remove_app()
        if outcome == "timeout":
            raise httpx.ReadTimeout("no provider response", request=request)
        return httpx.Response(200, json=response())

    def authorize(_run):
        if outcome == "access_lost":
            remove_app()
            raise RunAccessDenied("The App was removed.")

    assert claim_command(session_factory, "worker", workflow=WORKFLOW) == command_id
    assert process_repository_analysis(
        session_factory,
        command_id,
        "worker",
        OpenAIAnalysisProvider("test", httpx.MockTransport(handle)),
        queue_plan=True,
        authorize=authorize,
    )
    with session_factory() as session:
        run = session.get(Run, run_id)
        assert (run.status, [run.version]) == ("FAILED", stopped)
        reasons = select(RunEvent.payload).where(RunEvent.event_type == "RUN_STOPPED")
        assert session.scalars(reasons).all() == [{"code": STOP_CODE}]
        assert _plan_commands(session, run_id) == []
        command = session.get(RunCommand, command_id)
        assert command.completed_at is not None and command.lease_until is None
        result = session.get(RunAnalysisResult, run_id)
        if outcome == "complete":
            # The call was paid for, so its text and cost are kept.
            assert command.status == "DONE" and result.reservation_id == command_id
            assert session.get(ModelReservation, command_id).actual_cost_usd > 0
        else:
            assert command.status == "FAILED" and result is None


@pytest.mark.parametrize("settled", [True, False])
def test_restart_does_not_resend_when_receipt_has_no_saved_result(session_factory, queued, settled):
    run_id, command_id = queued

    def handle(request):
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 100}
            )
        if not settled:
            raise httpx.ReadTimeout("no provider response", request=request)
        return httpx.Response(200, json=response())

    assert claim_command(session_factory, "old", workflow=WORKFLOW) == command_id
    provider = OpenAIAnalysisProvider("test", httpx.MockTransport(handle))
    if settled:
        execute_read_only_analysis(session_factory, run_id, command_id, provider)
    else:
        with pytest.raises(AnalysisProviderError):
            execute_read_only_analysis(session_factory, run_id, command_id, provider)
    with session_factory.begin() as session:
        session.get(RunCommand, command_id).lease_until = session.scalar(
            select(func.now())
        ) - timedelta(seconds=1)
    assert claim_command(session_factory, "new", workflow=WORKFLOW) == command_id
    assert not process_repository_analysis(session_factory, command_id, "old", None)
    assert process_repository_analysis(session_factory, command_id, "new", None)
    with session_factory() as session:
        assert session.get(Run, run_id).status == "FAILED"
        assert session.get(RunAnalysisResult, run_id) is None
        event = session.scalar(select(RunEvent).where(RunEvent.event_type == "RUN_STOPPED"))
        code = "analysis_result_missing" if settled else "analysis_outcome_unknown"
        assert event.payload == {"code": code}
        assert (session.get(ModelReservation, command_id).settled_at is not None) == settled
