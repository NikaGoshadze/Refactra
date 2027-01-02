"""Request limits per session and per address, so nobody can exhaust shared resources.

A signed-in user is counted by the session cookie. A session alone is not enough: sign-in has
none yet, and made-up cookies would each start afresh. So every request also counts against the
visitor's address, which Caddy puts in CLIENT_ADDRESS_HEADER after dropping whatever the browser
sent under that name, and which the website's proxy passes on. The address is only a counter's
key. It never decides access, and it is not logged or stored: counters live in memory for about
a minute.

Counters live in this process. Production runs one API process; with several, each would
allow its own share.
"""

import json
import re
from collections import OrderedDict
from hashlib import sha256
from ipaddress import ip_address
from time import monotonic

from starlette.requests import HTTPConnection

from refactra.github_auth import GitHubOAuthConfig

CLIENT_ADDRESS_HEADER = "X-Refactra-Client-IP"
WINDOW_SECONDS = 60.0
# Every API request from one address. People in one office share an address and a run page that
# is being worked on asks about 50 times a minute, so this leaves room for some twenty of them.
ADDRESS_REQUESTS_PER_MINUTE = 1000
# GitHub sign-in, whatever cookies are sent. One sign-in is two requests: start and callback.
SIGN_IN_REQUESTS_PER_MINUTE = 20
SIGN_IN_PREFIX = "/api/v1/auth/github/"
# Every API request from one session.
REQUESTS_PER_MINUTE = 300
# Requests that call GitHub every time with no shared cache; this protects the App's rate
# limit, which all users share. The workspace sends one per visit and one per repository picked,
# and every POST under /runs follows a click. The website repeats none of them by itself.
GITHUB_REQUESTS_PER_MINUTE = 20
GITHUB_REQUESTS = re.compile(
    r"GET /api/v1/(user/repositories|repositories/[^/]+)|POST /api/v1/runs(/.*)?", re.DOTALL
)
# Bounds the memory of each limit. Past it the oldest window is dropped, so that visitor starts
# afresh. Going without a limit would let a flood switch it off, and refusing newcomers would
# let one lock everybody out. Resetting a counter this way takes 10,000 other addresses (or
# sessions) within a minute, which brings their owner nothing that those do not already allow.
MAX_TRACKED = 10_000


def _address_key(value: str | None) -> tuple[int, int] | None:
    """What one visitor is counted by: an IPv4 address, or the /64 network one IPv6 user gets.

    None without a public address: in local development and tests there is no Caddy, and a
    private address is a gateway that stands for many visitors. Those must not share a counter.
    """
    try:
        address = ip_address(value or "")
    except ValueError:
        return None
    address = getattr(address, "ipv4_mapped", None) or address
    if not address.is_global:
        return None
    return address.version, int(address) >> (64 if address.version == 6 else 0)


class RateLimitMiddleware:
    """Answer 429 with Retry-After once a limit is passed in the current minute."""

    def __init__(self, app, *, config: GitHubOAuthConfig | None = None, clock=monotonic):
        self.app = app
        self.session_cookie = (config or GitHubOAuthConfig.from_env()).session_cookie_name
        self.clock = clock
        # Limit name -> key -> (window start, requests in the window), oldest window first. Each
        # limit has its own table, so made-up sessions cannot push out the sign-in counters.
        self.windows: dict[str, OrderedDict] = {}

    def _over_limit(self, key, name: str, limit: int, now: float) -> float | None:
        """Count one request; return seconds until the window resets if it is over the limit."""
        windows = self.windows.setdefault(name, OrderedDict())
        while windows and now - next(iter(windows.values()))[0] >= WINDOW_SECONDS:
            windows.popitem(last=False)
        if key not in windows and len(windows) >= MAX_TRACKED:
            windows.popitem(last=False)
        start, count = windows.get(key, (now, 0))
        if count >= limit:
            return start + WINDOW_SECONDS - now
        windows[key] = (start, count + 1)
        return None

    def _limits(self, scope):
        """The limits this request counts against, as (key, name, requests per minute)."""
        # Starlette's own reading of the headers: another parser could miss a session that the
        # routes accept, for example after a malformed cookie, and leave it without limits.
        connection = HTTPConnection(scope)
        address = _address_key(connection.headers.get(CLIENT_ADDRESS_HEADER))
        if address is not None:
            yield address, "address", ADDRESS_REQUESTS_PER_MINUTE
            if scope["path"].startswith(SIGN_IN_PREFIX):
                yield address, "sign_in", SIGN_IN_REQUESTS_PER_MINUTE
        # Routes refuse a request without a session before calling GitHub.
        if session := connection.cookies.get(self.session_cookie):
            key = sha256(session.encode()).hexdigest()
            yield key, "session", REQUESTS_PER_MINUTE
            if GITHUB_REQUESTS.fullmatch(f"{scope['method']} {scope['path']}"):
                yield key, "github", GITHUB_REQUESTS_PER_MINUTE

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/v1/"):
            await self.app(scope, receive, send)
            return
        now = self.clock()
        for key, name, limit in self._limits(scope):
            wait = self._over_limit(key, name, limit, now)
            if wait is not None:
                break
        else:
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
