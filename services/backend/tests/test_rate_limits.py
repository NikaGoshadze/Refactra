from fastapi import FastAPI
from fastapi.testclient import TestClient

import refactra.rate_limits as limits
from refactra.api import create_app
from refactra.config import Settings

UNREACHABLE = "postgresql+psycopg://unused:unused@127.0.0.1:1/unused"


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def limited_app(clock):
    app = FastAPI()

    @app.get("/api/v1/{path:path}")
    def anything(path: str):
        return {"path": path}

    @app.get("/health/live")
    def health():
        return {"status": "ok"}

    app.add_middleware(limits.RateLimitMiddleware, clock=clock)
    return TestClient(app)


def get(client, path, session="session-a", cookie="refactra_session"):
    headers = {"Cookie": f"{cookie}={session}; analytics=x"} if session else {}
    return client.get(path, headers=headers)


def test_a_session_over_the_limit_gets_429_until_the_minute_ends(monkeypatch):
    monkeypatch.setattr(limits, "REQUESTS_PER_MINUTE", 3)
    clock = Clock()
    client = limited_app(clock)
    assert [get(client, "/api/v1/runs").status_code for _ in range(3)] == [200] * 3
    refused = get(client, "/api/v1/runs")
    assert refused.status_code == 429
    assert refused.json() == {
        "error": {
            "code": "rate_limited",
            "message": "Too many requests. Wait a minute and try again.",
        }
    }
    assert refused.headers["retry-after"] == "60"
    assert refused.headers["cache-control"] == "no-store"
    clock.now += 45
    assert get(client, "/api/v1/runs").headers["retry-after"] == "15"
    clock.now += 15
    assert get(client, "/api/v1/runs").status_code == 200


def test_sessions_are_counted_separately_and_requests_without_one_are_not_limited(monkeypatch):
    monkeypatch.setattr(limits, "REQUESTS_PER_MINUTE", 1)
    client = limited_app(Clock())
    assert get(client, "/api/v1/runs").status_code == 200
    assert get(client, "/api/v1/runs").status_code == 429
    # The HTTPS cookie name counts too, and each session has its own allowance.
    assert get(client, "/api/v1/runs", "session-b", "__Host-refactra_session").status_code == 200
    assert [get(client, "/api/v1/runs", None).status_code for _ in range(5)] == [200] * 5
    # Only API routes are limited.
    assert get(client, "/health/live").status_code == 200


def test_routes_that_call_github_have_a_lower_limit(monkeypatch):
    monkeypatch.setattr(limits, "GITHUB_REQUESTS_PER_MINUTE", 2)
    client = limited_app(Clock())
    assert get(client, "/api/v1/repositories/42").status_code == 200
    assert get(client, "/api/v1/user/repositories").status_code == 200
    assert get(client, "/api/v1/repositories/43").status_code == 429
    # Other routes still have the general allowance.
    assert get(client, "/api/v1/runs").status_code == 200
    assert get(client, "/api/v1/repositories/42/other").status_code == 200


def test_made_up_sessions_cannot_grow_memory_without_bound(monkeypatch):
    monkeypatch.setattr(limits, "MAX_TRACKED", 3)
    clock = Clock()
    app = FastAPI()
    middleware = limits.RateLimitMiddleware(app, clock=clock)
    for index in range(10):
        assert middleware._over_limit(f"made-up-{index}", "all", 300, clock.now) is None
    assert len(middleware.windows) == 3
    # Once their windows end, old entries make room for new sessions.
    clock.now += limits.WINDOW_SECONDS
    assert middleware._over_limit("fresh", "all", 300, clock.now) is None
    assert ("fresh", "all") in middleware.windows
    assert len(middleware.windows) == 1


def test_the_api_installs_the_limit_outside_the_body_limit(monkeypatch):
    monkeypatch.setattr(limits, "REQUESTS_PER_MINUTE", 1)
    with TestClient(create_app(Settings(UNREACHABLE, enable_mock=True))) as client:
        headers = {"Cookie": "refactra_session=fixture"}
        assert client.get("/api/v1/unknown", headers=headers).status_code == 404
        # A limited session is refused before its oversized body would be read (413).
        refused = client.post("/api/v1/mock/runs", headers=headers, content=b"x" * 20_000)
        assert refused.status_code == 429
        assert refused.headers["x-request-id"]
