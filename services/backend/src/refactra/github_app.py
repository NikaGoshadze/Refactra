"""Trusted GitHub App integration. Callers must authorize the user/repository first.

This module is not exposed through API routes. Keep keys and returned tokens in
trusted server memory, outside repository workspaces and persisted run records.
"""

import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from time import monotonic, time

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa


class GitHubAppError(Exception):
    """Sanitized integration failure; never include credentials or upstream bodies."""

    def __init__(self, message: str, *, temporary: bool = False):
        super().__init__(message)
        self.temporary = temporary  # See is_temporary.


class AppNotInstalled(GitHubAppError):
    """The App is not installed on the repository, or the installation cannot reach it."""


def is_temporary(error: Exception) -> bool:
    """Whether the same step may work later: GitHub did not answer, failed on its own side or
    asked us to slow down. Any other answer is a refusal, which asking again does not change."""
    if isinstance(error, httpx.HTTPStatusError):
        status, headers = error.response.status_code, error.response.headers
        # GitHub sends rate limits as 429 or 403; only these headers tell that 403 from no access.
        limited = "retry-after" in headers or headers.get("x-ratelimit-remaining") == "0"
        return status >= 500 or status in {408, 429} or (status == 403 and limited)
    return isinstance(error, httpx.TransportError) or getattr(error, "temporary", False)


@dataclass(frozen=True)
class InstallationToken:
    value: str = field(repr=False)
    repository_id: int
    expires_at: datetime


class AppCache:
    """Recent installation lookups and App tokens, to spare the App's GitHub rate limit.

    Both kinds of call are made with the App's own credentials, so every user's requests
    count against the same limit. The user's own write permission is still checked on GitHub
    for every request; this only avoids asking again which installation covers a repository,
    and minting a fresh token while one with plenty of time left is at hand. Callers that see
    a GitHub failure after a cached answer call `forget` and ask again, which handles an App
    that was removed or a repository that moved to another installation.
    """

    INSTALLATION_TTL_SECONDS = 300.0
    # A reused token keeps at least this long, so the work that follows never sees it expire.
    TOKEN_MARGIN = timedelta(minutes=10)

    def __init__(self, clock=monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._installations: dict[tuple[str, int], tuple[float, int]] = {}
        self._tokens: dict[tuple, InstallationToken] = {}

    def installation(self, client_id: str, repository_id: int) -> int | None:
        with self._lock:
            cached = self._installations.get((client_id, repository_id))
            if cached is None or cached[0] <= self._clock():
                return None
            return cached[1]

    def remember_installation(self, client_id: str, repository_id: int, installation: int) -> None:
        now = self._clock()
        with self._lock:
            self._installations = {k: v for k, v in self._installations.items() if v[0] > now}
            self._installations[(client_id, repository_id)] = (
                now + self.INSTALLATION_TTL_SECONDS,
                installation,
            )

    def token(self, key: tuple) -> InstallationToken | None:
        with self._lock:
            token = self._tokens.get(key)
        if token is None or token.expires_at - datetime.now(UTC) <= self.TOKEN_MARGIN:
            return None
        return token

    def remember_token(self, key: tuple, token: InstallationToken) -> None:
        now = datetime.now(UTC)
        with self._lock:
            self._tokens = {k: v for k, v in self._tokens.items() if v.expires_at > now}
            self._tokens[key] = token

    def forget(self, repository_id: int) -> None:
        """Drop everything cached for a repository after GitHub refused a cached answer."""
        with self._lock:
            self._installations = {
                k: v for k, v in self._installations.items() if k[1] != repository_id
            }
            self._tokens = {k: v for k, v in self._tokens.items() if k[2] != repository_id}


@dataclass(frozen=True)
class GitHubAppClient:
    client_id: str
    private_key: bytes = field(repr=False)
    transport: httpx.BaseTransport | None = field(default=None, repr=False)
    # Shared by the API's requests; None (the worker, operator commands) always asks GitHub.
    cache: AppCache | None = field(default=None, repr=False, compare=False)

    def mint_read_token(self, installation_id: int, repository_id: int) -> InstallationToken:
        """Request contents/metadata read access for exactly one authorized repository."""
        return self._mint_token(installation_id, repository_id, {"contents": "read"})

    def mint_push_token(self, installation_id: int, repository_id: int) -> InstallationToken:
        """Request contents write access for one approved repository."""
        return self._mint_token(installation_id, repository_id, {"contents": "write"})

    def mint_pull_request_token(
        self, installation_id: int, repository_id: int
    ) -> InstallationToken:
        """Request pull request write access for one approved repository."""
        return self._mint_token(installation_id, repository_id, {"pull_requests": "write"})

    def repository_installation(self, repository_id: int) -> int:
        """The ID of the App installation that covers this repository.

        Raises AppNotInstalled when GitHub reports none, and GitHubAppError otherwise.
        """
        if type(repository_id) is not int or repository_id <= 0:
            raise ValueError("A positive repository ID is required.")
        if self.cache is not None:
            cached = self.cache.installation(self.client_id, repository_id)
            if cached is not None:
                return cached
        try:
            with httpx.Client(
                timeout=10.0, follow_redirects=False, trust_env=False, transport=self.transport
            ) as client:
                response = client.get(
                    f"https://api.github.com/repositories/{repository_id}/installation",
                    headers=self._headers(self._app_jwt()),
                )
            if response.status_code == 404:
                raise AppNotInstalled("The App is not installed on this repository.")
            response.raise_for_status()
            if response.status_code != 200:
                raise ValueError("Installation lookup failed")
            installation_id = response.json()["id"]
            if type(installation_id) is not int or installation_id <= 0:
                raise ValueError("Unexpected installation")
        except (httpx.HTTPError, jwt.PyJWTError, ValueError, KeyError, TypeError) as error:
            raise GitHubAppError(
                "GitHub App authentication could not be completed.", temporary=is_temporary(error)
            ) from None
        if self.cache is not None:
            self.cache.remember_installation(self.client_id, repository_id, installation_id)
        return installation_id

    def _app_jwt(self) -> str:
        if not isinstance(self.client_id, str) or not self.client_id.strip():
            raise ValueError("Missing client ID")
        signing_key = serialization.load_pem_private_key(self.private_key, password=None)
        if not isinstance(signing_key, rsa.RSAPrivateKey):
            raise ValueError("An RSA private key is required")
        now = int(time())
        return jwt.encode(
            {"iat": now - 60, "exp": now + 540, "iss": self.client_id},
            signing_key,
            algorithm="RS256",
        )

    @staticmethod
    def _headers(app_jwt: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {app_jwt}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
        }

    def _mint_token(
        self, installation_id: int, repository_id: int, permissions: dict[str, str]
    ) -> InstallationToken:
        if any(type(value) is not int or value <= 0 for value in (installation_id, repository_id)):
            raise ValueError("Positive installation and repository IDs are required.")
        permissions = {**permissions, "metadata": "read"}
        key = (self.client_id, installation_id, repository_id, tuple(sorted(permissions.items())))
        if self.cache is not None and (cached := self.cache.token(key)) is not None:
            return cached
        token = self._request_token(installation_id, repository_id, permissions)
        if self.cache is not None:
            self.cache.remember_token(key, token)
        return token

    def _request_token(
        self, installation_id: int, repository_id: int, permissions: dict[str, str]
    ) -> InstallationToken:
        try:
            app_jwt = self._app_jwt()
            with httpx.Client(
                timeout=10.0, follow_redirects=False, trust_env=False, transport=self.transport
            ) as client:
                response = client.post(
                    f"https://api.github.com/app/installations/{installation_id}/access_tokens",
                    headers=self._headers(app_jwt),
                    json={"repository_ids": [repository_id], "permissions": permissions},
                )
            response.raise_for_status()
            if response.status_code != 201:
                raise ValueError("Token request failed")
            data = response.json()
            token = data["token"]
            expires_at = datetime.fromisoformat(data["expires_at"])
            current_time = datetime.fromtimestamp(time(), UTC)
            repositories = data["repositories"]
            if (
                not isinstance(token, str)
                or not token.strip()
                or expires_at.tzinfo is None
                or not current_time < expires_at <= current_time + timedelta(hours=1, seconds=60)
                or data["permissions"] != permissions
                or not isinstance(repositories, list)
                or len(repositories) != 1
                or type(repositories[0]["id"]) is not int
                or repositories[0]["id"] != repository_id
            ):
                raise ValueError("Unexpected token scope or expiry")
            return InstallationToken(token, repository_id, expires_at)
        except (httpx.HTTPError, jwt.PyJWTError, ValueError, KeyError, TypeError) as error:
            raise GitHubAppError(
                "GitHub App authentication could not be completed.", temporary=is_temporary(error)
            ) from None
