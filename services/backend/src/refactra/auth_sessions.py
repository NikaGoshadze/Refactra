"""Internal session storage. Issue only after the OAuth callback verifies identity.

The GitHub callback calls this service. Protected actions must separately verify
the session, CSRF protection and current repository permissions.
"""

import re
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from refactra.github_user_tokens import GitHubUserToken, TokenCipher, store_user_token
from refactra.models import AuthSession

SESSION_TTL = timedelta(hours=8)
# More devices than one person uses. Request limits count per session, so without a cap each
# further sign-in would add another allowance.
MAX_LIVE_SESSIONS = 10
# Expired or revoked rows stay this long, so a request that resolved one just before can finish.
PURGE_GRACE = timedelta(hours=1)
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


@dataclass(frozen=True)
class GitHubIdentity:
    user_id: int
    login: str

    def __post_init__(self):
        if self.user_id <= 0 or not self.login.strip() or len(self.login) > 255:
            raise ValueError("A positive GitHub user ID and nonblank login are required.")


def _token_hash(token: str) -> str:
    return sha256(token.encode("ascii")).hexdigest()


def session_token_hash(token: str | None) -> str | None:
    """The stored digest of a well-formed session token, or None."""
    if token is None or TOKEN_PATTERN.fullmatch(token) is None:
        return None
    return _token_hash(token)


def issue_session(
    session: Session,
    identity: GitHubIdentity,
    user_token: GitHubUserToken | None = None,
    cipher: TokenCipher | None = None,
) -> str:
    """Caller owns the transaction and must commit before returning the token to a browser.

    The user's GitHub token is kept, encrypted, only when a cipher is configured. The oldest
    sessions are revoked to stay within MAX_LIVE_SESSIONS; two sign-ins at the same moment may
    leave one more until the next.
    """
    others = (
        select(AuthSession.token_hash)
        .where(
            AuthSession.github_user_id == identity.user_id,
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > func.now(),
        )
        .order_by(AuthSession.created_at.desc())
        .offset(MAX_LIVE_SESSIONS - 1)
    )
    _revoke(session, AuthSession.token_hash.in_(others))
    token = token_urlsafe(32)
    now = session.scalar(select(func.now()))
    row = AuthSession(
        token_hash=_token_hash(token),
        github_user_id=identity.user_id,
        github_login=identity.login,
        expires_at=now + SESSION_TTL,
    )
    session.add(row)
    if user_token is not None and cipher is not None:
        store_user_token(session, row, user_token, cipher)
    session.flush()
    return token


def resolve_session(session: Session, token: str | None) -> GitHubIdentity | None:
    if token is None or TOKEN_PATTERN.fullmatch(token) is None:
        return None
    stored = session.scalar(
        select(AuthSession).where(
            AuthSession.token_hash == _token_hash(token),
            AuthSession.revoked_at.is_(None),
            AuthSession.expires_at > func.now(),
        )
    )
    if stored is None:
        return None
    return GitHubIdentity(user_id=stored.github_user_id, login=stored.github_login)


def _revoke(session: Session, which) -> None:
    session.execute(
        update(AuthSession)
        .where(which, AuthSession.revoked_at.is_(None))
        .values(
            revoked_at=func.now(),
            github_token_ciphertext=None,
            github_token_expires_at=None,
            github_refresh_ciphertext=None,
            github_refresh_expires_at=None,
        )
    )


def revoke_session(session: Session, token: str | None) -> None:
    """Idempotent revocation that also wipes the stored GitHub token; the caller commits it in
    the same transaction as logout."""
    if token is not None and TOKEN_PATTERN.fullmatch(token) is not None:
        _revoke(session, AuthSession.token_hash == _token_hash(token))


def purge_expired_sessions(session: Session) -> int:
    """Delete sessions that expired or were revoked more than PURGE_GRACE ago.

    Expired sessions otherwise keep the user's encrypted GitHub tokens, and the refresh token
    stays valid at GitHub for about six months. Every read already ignores these rows, so
    deleting them changes nothing a user can see. The caller commits.
    """
    cutoff = func.now() - PURGE_GRACE
    result = session.execute(
        delete(AuthSession)
        .where(or_(AuthSession.expires_at < cutoff, AuthSession.revoked_at < cutoff))
        # The worker calls this in a fresh session and needs no access to the session hash.
        .execution_options(synchronize_session=False)
    )
    return result.rowcount
