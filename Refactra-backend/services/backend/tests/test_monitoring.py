import json
import os
from datetime import UTC, datetime, timedelta

import httpx
import pytest

import refactra.monitoring as monitoring
from refactra.worker_health import record_heartbeat

from .test_usage_limits import run_with_context, spend

SITE = "https://refactra.example/sign-in"
ALERTS = "https://ntfy.example/private-topic"
NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)


@pytest.fixture
def server():
    """A fake website and ntfy topic: record alerts, answer the site with a chosen status."""
    state = {"site": 200, "alerts": []}

    def handler(request):
        if str(request.url) == SITE:
            if state["site"] is None:
                raise httpx.ConnectError("down")
            return httpx.Response(state["site"])
        assert str(request.url) == ALERTS
        state["alerts"].append(
            {
                "title": request.headers["Title"],
                "priority": request.headers["Priority"],
                "body": request.content.decode(),
            }
        )
        return httpx.Response(200)

    state["client"] = httpx.Client(transport=httpx.MockTransport(handler))
    return state


@pytest.fixture
def healthy(session_factory, tmp_path, monkeypatch):
    """A running worker, a fresh backup and a budget well below its limit."""
    monkeypatch.setenv("REFACTRA_MONTHLY_USD", "10")
    # The test machine's own disk must not decide these tests.
    roomy = type("Usage", (), {"total": 100 * 1024**3, "free": 60 * 1024**3})()
    monkeypatch.setattr(monitoring.shutil, "disk_usage", lambda path: roomy)
    record_heartbeat(session_factory, "worker", "repository_workflow", started=True)
    marker = tmp_path / "last-success"
    marker.touch()
    os.utime(marker, (NOW.timestamp(), NOW.timestamp()))
    return marker


def check(session_factory, server, tmp_path, marker, now=NOW):
    return monitoring.run(
        session_factory=session_factory,
        site_url=SITE,
        alert_url=ALERTS,
        state_path=tmp_path / "state.json",
        backup_marker=marker,
        client=server["client"],
        now=now,
    )


def test_a_healthy_server_raises_no_alert(session_factory, server, tmp_path, healthy):
    assert check(session_factory, server, tmp_path, healthy) == []
    assert server["alerts"] == []
    assert json.loads((tmp_path / "state.json").read_text()) == []


def test_problems_alert_once_and_their_end_sends_all_clear(
    session_factory, server, tmp_path, healthy
):
    server["site"] = 502
    problems = check(session_factory, server, tmp_path, healthy)
    assert [p.key for p in problems] == ["site"]
    assert server["alerts"] == [
        {
            "title": "Refactra: 1 problem",
            "priority": "high",
            "body": f"- The website answered 502 at {SITE}.",
        }
    ]
    # The same problem on the next run sends nothing more.
    check(session_factory, server, tmp_path, healthy)
    assert len(server["alerts"]) == 1
    # A new problem alongside it sends the full current list.
    server["site"] = None
    check(session_factory, server, tmp_path, healthy, now=NOW + timedelta(hours=30))
    assert server["alerts"][-1]["title"] == "Refactra: 2 problems"
    assert "did not answer" in server["alerts"][-1]["body"]
    assert "backup was 30 h ago" in server["alerts"][-1]["body"]
    server["site"] = 200
    check(session_factory, server, tmp_path, healthy)
    assert server["alerts"][-1]["title"] == "Refactra: all clear"
    assert len(server["alerts"]) == 3


def test_a_failed_alert_is_retried_on_the_next_run(session_factory, server, tmp_path, healthy):
    server["site"] = 500
    failing = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(500 if str(request.url) == SITE else 503)
        )
    )
    with pytest.raises(httpx.HTTPStatusError):
        monitoring.run(
            session_factory=session_factory,
            site_url=SITE,
            alert_url=ALERTS,
            state_path=tmp_path / "state.json",
            backup_marker=healthy,
            client=failing,
            now=NOW,
        )
    assert not (tmp_path / "state.json").exists()
    check(session_factory, server, tmp_path, healthy)
    assert server["alerts"][0]["title"] == "Refactra: 1 problem"


def test_budget_and_backup_problems(session_factory, server, tmp_path, healthy, monkeypatch):
    monkeypatch.setenv("REFACTRA_MONTHLY_USD", "1")
    run = run_with_context(session_factory)
    spend(session_factory, run.id, "0.50")
    spend(session_factory, run.id, "0.35")
    problems = check(session_factory, server, tmp_path, tmp_path / "missing-marker")
    by_key = {problem.key: problem.message for problem in problems}
    assert by_key["budget-80"] == "Model spending this month is $0.85 of $1.00 (85%)."
    assert by_key["backup"] == "No successful database backup has been recorded."
    spend(session_factory, run.id, "0.20")
    keys = {p.key for p in check(session_factory, server, tmp_path, healthy)}
    # Crossing the full budget is a new problem, so it alerts again.
    assert "budget-100" in keys and "budget-80" not in keys
    assert server["alerts"][-1]["body"].startswith("- Model spending this month is $1.05")


def test_a_missing_worker_and_an_unreadable_database_are_reported(server, tmp_path, healthy):
    def broken():
        raise RuntimeError("connection refused")

    problems = check(broken, server, tmp_path, healthy)
    assert [(p.key, p.message) for p in problems] == [
        ("database", "The database could not be read (RuntimeError).")
    ]


def test_a_stale_heartbeat_is_reported(session_factory, server, tmp_path, monkeypatch):
    monkeypatch.setattr(
        monitoring,
        "worker_status",
        lambda session: type(
            "Status",
            (),
            {
                "status": "stale",
                "heartbeat_age_seconds": 600,
                "stalled": False,
                "oldest_pending_seconds": None,
            },
        )(),
    )
    marker = tmp_path / "m"
    marker.touch()
    problems = check(session_factory, server, tmp_path, marker, now=datetime.now(UTC))
    assert ("worker", "The worker is not running (last heartbeat 10 min ago).") in [
        (p.key, p.message) for p in problems
    ]


def test_a_full_disk_is_reported(monkeypatch):
    usage = type("Usage", (), {"total": 100 * 1024**3, "free": 10 * 1024**3})()
    monkeypatch.setattr(monitoring.shutil, "disk_usage", lambda path: usage)
    assert [p.message for p in monitoring.check_disk()] == ["The disk is 90% full (10.0 GB free)."]


def test_settings_are_checked_before_anything_runs(monkeypatch):
    monkeypatch.delenv("REFACTRA_DOMAIN", raising=False)
    with pytest.raises(SystemExit, match="REFACTRA_DOMAIN"):
        monitoring.main()
    monkeypatch.setenv("REFACTRA_DOMAIN", "refactra.example")
    monkeypatch.setenv("REFACTRA_ALERT_URL", "http://ntfy.sh/topic")
    with pytest.raises(SystemExit, match="https"):
        monitoring.main()
