import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

import refactra.rate_limits as limits
from refactra.api import create_app
from refactra.config import Settings
from refactra.github_auth import CALLBACK_PATH, GitHubOAuthConfig

UNREACHABLE = "postgresql+psycopg://unused:unused@127.0.0.1:1/unused"
HTTPS = GitHubOAuthConfig("fixture-client", f"https://refactra.example{CALLBACK_PATH}", "x" * 32)
LOGIN = "/api/v1/auth/github/login"
TOKEN = "R" * 43


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def limited_app(clock, config=None):
    app = FastAPI()

    @app.api_route("/api/v1/{path:path}", methods=["GET", "POST"])
    def anything(path: str, request: Request):
        return {"session": request.cookies.get((config or HTTPS).session_cookie_name)}

    @app.get("/health/live")
    def health():
        return {"status": "ok"}

    app.add_middleware(limits.RateLimitMiddleware, config=config, clock=clock)
    return TestClient(app)


def get(client, path, session="session-a", address=None, method="GET"):
    headers = {"Cookie": f"refactra_session={session}; analytics=x"} if session else {}
    if address is not None:
        headers["X-Refactra-Client-IP"] = address
    return client.request(method, path, headers=headers)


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
    # Each session has its own allowance.
    assert get(client, "/api/v1/runs", "session-b").status_code == 200
    assert [get(client, "/api/v1/runs", None).status_code for _ in range(5)] == [200] * 5
    # Only API routes are limited.
    assert get(client, "/health/live").status_code == 200


@pytest.mark.parametrize(
    "cookies",
    [
        f"__Host-refactra_session={TOKEN}",
        f"refactra_session=a b; __Host-refactra_session={TOKEN}",
        f"__Host-refactra_session={TOKEN}; refactra_session=a b",
        f"refactra_sessionX; __Host-refactra_session={TOKEN}",
        f'refactra_session="; __Host-refactra_session={TOKEN}',
    ],
)
def test_a_malformed_cookie_does_not_hide_the_session_the_routes_accept(monkeypatch, cookies):
    monkeypatch.setattr(limits, "GITHUB_REQUESTS_PER_MINUTE", 2)
    client = limited_app(Clock(), HTTPS)
    answers = [
        client.get("/api/v1/user/repositories", headers={"Cookie": cookies}) for _ in range(3)
    ]
    assert answers[0].json() == {"session": TOKEN}
    assert [answer.status_code for answer in answers] == [200, 200, 429]


def test_sign_in_is_limited_per_address_whatever_cookies_are_sent():
    client = limited_app(Clock())

    def sign_in(address, session=None, path=LOGIN):
        return get(client, path, session, address).status_code

    answers = [
        sign_in("8.8.8.8", f"made-up-{index}", (LOGIN, CALLBACK_PATH)[index % 2])
        for index in range(21)
    ]
    assert answers == [200] * 20 + [429]
    assert sign_in("::ffff:8.8.8.8") == 429  # The same address in another notation.
    # Other addresses and other requests are not affected.
    assert sign_in("8.8.4.4") == 200
    assert get(client, "/api/v1/auth/session", None, "8.8.8.8").status_code == 200
    # One IPv6 visitor can use any address of a /64 network.
    answers = [sign_in(f"2a01:4f8:1:2:{index:x}::1") for index in range(21)]
    assert answers == [200] * 20 + [429]
    assert sign_in("2a01:4f8:1:3::1") == 200


@pytest.mark.parametrize(
    "address",
    [None, "", "not-an-address", "8.8.8.8, 8.8.4.4", "127.0.0.1", "172.18.0.1", "fe80::1"],
)
def test_requests_without_a_public_address_do_not_share_one_allowance(address):
    client = limited_app(Clock())
    assert {get(client, LOGIN, None, address).status_code for _ in range(30)} == {200}


def test_made_up_sessions_share_the_allowance_of_their_address(monkeypatch):
    monkeypatch.setattr(limits, "ADDRESS_REQUESTS_PER_MINUTE", 5)
    client = limited_app(Clock())
    answers = [
        get(client, "/api/v1/runs", f"made-up-{index}", "8.8.8.8").status_code for index in range(6)
    ]
    assert answers == [200] * 5 + [429]
    assert get(client, "/api/v1/runs", "session-a", "8.8.4.4").status_code == 200


def test_routes_that_call_github_have_a_lower_limit(monkeypatch):
    monkeypatch.setattr(limits, "GITHUB_REQUESTS_PER_MINUTE", 2)
    client = limited_app(Clock())
    assert get(client, "/api/v1/repositories/42").status_code == 200
    assert get(client, "/api/v1/user/repositories").status_code == 200
    assert get(client, "/api/v1/repositories/43").status_code == 429
    # Other routes still have the general allowance.
    assert get(client, "/api/v1/runs").status_code == 200
    assert get(client, "/api/v1/repositories/42/other").status_code == 200


def test_run_changes_count_as_github_requests(monkeypatch):
    monkeypatch.setattr(limits, "GITHUB_REQUESTS_PER_MINUTE", 7)
    client = limited_app(Clock())
    run = "/api/v1/runs/367dfc44-100b-4af2-9ed7-ddf97ae24d52"
    changes = ["/plan", "/plan", "/plan/approve", "/result/approve", "/result/waivers"]
    paths = ["/api/v1/runs", *(run + change for change in changes), "/api/v1/runs"]
    assert {get(client, path, method="POST").status_code for path in paths} == {200}
    assert {get(client, path, method="POST").status_code for path in paths} == {429}
    # Reading and polling runs, and the mock runs, keep the general allowance.
    assert get(client, f"{run}/plan").status_code == 200
    assert get(client, "/api/v1/mock/runs", method="POST").status_code == 200


def test_counters_stay_bounded_and_a_flood_does_not_switch_a_limit_off(monkeypatch):
    monkeypatch.setattr(limits, "MAX_TRACKED", 3)
    clock = Clock()
    middleware = limits.RateLimitMiddleware(FastAPI(), clock=clock)

    def over(key, name="session"):
        return middleware._over_limit(key, name, 1, clock.now) is not None

    assert not over("visitor", "sign_in")
    for index in range(10):
        assert not over(f"made-up-{index}")
    # The oldest made room, and the newest is still limited.
    assert len(middleware.windows["session"]) == 3
    assert over("made-up-9")
    # Made-up sessions have a table of their own, so this counter is still there.
    assert over("visitor", "sign_in")
    # Nothing is kept once its minute is over.
    clock.now += limits.WINDOW_SECONDS
    assert not over("fresh")
    assert list(middleware.windows["session"]) == ["fresh"]


def test_the_api_installs_the_limit_outside_the_body_limit(monkeypatch):
    monkeypatch.setattr(limits, "REQUESTS_PER_MINUTE", 1)
    with TestClient(create_app(Settings(UNREACHABLE, enable_mock=True))) as client:
        headers = {"Cookie": "refactra_session=fixture"}
        assert client.get("/api/v1/unknown", headers=headers).status_code == 404
        # A limited session is refused before its oversized body would be read (413).
        refused = client.post("/api/v1/mock/runs", headers=headers, content=b"x" * 20_000)
        assert refused.status_code == 429
        assert refused.headers["x-request-id"]
