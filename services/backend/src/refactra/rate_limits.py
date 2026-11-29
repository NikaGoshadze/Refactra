"""Per-session request limits, so one signed-in user cannot exhaust shared resources.

The website reaches the API through its own proxy, so every browser arrives from the same
address; limits are therefore keyed by the session cookie, never by IP. Requests without a
session are not limited here: protected routes refuse them before calling GitHub.

Counters live in this process. Production runs one API process; with several, each would
allow its own share.
"""

import json
import re
from hashlib import sha256
from http.cookies import CookieError, SimpleCookie
from time import monotonic

SESSION_COOKIES = ("__Host-refactra_session", "refactra_session")
WINDOW_SECONDS = 60.0
# Every API request from one session.
REQUESTS_PER_MINUTE = 300
# Routes that call GitHub on every request with no shared cache; this protects the App's
# rate limit, which all users share. The workspace calls them once per repository picked.
GITHUB_REQUESTS_PER_MINUTE = 20
GITHUB_ROUTES = re.compile(r"/api/v1/(user/repositories|repositories/[1-9][0-9]*)")
# Bounds memory against made-up cookies; past it, new sessions go unlimited until old
# windows end (made-up sessions are refused by the routes anyway).
MAX_TRACKED = 10_000


def _session_key(headers: list[tuple[bytes, bytes]]) -> str | None:
    for name, value in headers:
        if name != b"cookie":
            continue
        try:
            cookies = SimpleCookie(value.decode("latin-1"))
        except CookieError:
            return None
        for cookie in SESSION_COOKIES:
            if cookie in cookies and cookies[cookie].value:
                return sha256(cookies[cookie].value.encode()).hexdigest()
    return None


class RateLimitMiddleware:
    """Answer 429 with Retry-After once a session goes over a limit in the current minute."""

    def __init__(self, app, *, clock=monotonic):
        self.app = app
        self.clock = clock
        # (session key, limit name) -> (window start, requests in the window)
        self.windows: dict[tuple[str, str], tuple[float, int]] = {}

    def _over_limit(self, key: str, name: str, limit: int, now: float) -> float | None:
        """Count one request; return seconds until the window resets if it is over the limit."""
        start, count = self.windows.get((key, name), (now, 0))
        if now - start >= WINDOW_SECONDS:
            start, count = now, 0
        if count >= limit:
            return start + WINDOW_SECONDS - now
        if (key, name) not in self.windows and len(self.windows) >= MAX_TRACKED:
            self._prune(now)
            if len(self.windows) >= MAX_TRACKED:
                return None
        self.windows[(key, name)] = (start, count + 1)
        return None

    def _prune(self, now: float) -> None:
        self.windows = {
            item: window
            for item, window in self.windows.items()
            if now - window[0] < WINDOW_SECONDS
        }

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/v1/"):
            await self.app(scope, receive, send)
            return
        key = _session_key(scope["headers"])
        if key is None:
            await self.app(scope, receive, send)
            return
        now = self.clock()
        wait = self._over_limit(key, "all", REQUESTS_PER_MINUTE, now)
        if wait is None and GITHUB_ROUTES.fullmatch(scope["path"]):
            wait = self._over_limit(key, "github", GITHUB_REQUESTS_PER_MINUTE, now)
        if wait is None:
            await self.app(scope, receive, send)
            return
        body = json.dumps(
            {
                "error": {
                    "code": "rate_limited",
                    "message": "Too many requests. Wait a minute and try again.",
                }
            }
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 429,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"cache-control", b"no-store"),
                    (b"retry-after", str(max(1, round(wait))).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
