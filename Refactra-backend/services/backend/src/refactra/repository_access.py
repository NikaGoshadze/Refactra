"""Local eligibility gate; GitHub repository permissions must be checked separately.

Repository routes apply this gate first; passing it alone does not authorize a GitHub operation.
Owners listed in REFACTRA_ALLOWED_GITHUB_USER_IDS always pass. Everyone else needs an
`invited` row in user_access; signing in without one puts the user on the waitlist, which
holds at most REFACTRA_WAITLIST_LIMIT people (default 1,000) so throwaway accounts cannot
fill the table. Someone who signs in while it is full is `unlisted` and can try again later.
"""

import os
import re
from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from refactra.auth_sessions import GitHubIdentity, resolve_session
from refactra.models import UserAccess

Access = Literal["allowed", "waitlisted", "unlisted", "denied"]
WAITLISTED = {
    "code": "waitlisted",
    "message": "You're on the Refactra waitlist. You'll get access once the owner invites you.",
}
DENIED = {"code": "repository_access_denied", "message": "Repository access is not allowed."}
WAITLIST_FULL = {
    "code": "waitlist_full",
    "message": "The Refactra waitlist is full right now. Sign in again later to join it.",
}
WAITLIST_LIMIT_ENV = "REFACTRA_WAITLIST_LIMIT"
DEFAULT_WAITLIST_LIMIT = 1000


def waitlist_limit() -> int:
    value = os.getenv(WAITLIST_LIMIT_ENV, "").strip()
    if not value:
        return DEFAULT_WAITLIST_LIMIT
    if not re.fullmatch(r"[0-9]+", value):
        raise ValueError(f"{WAITLIST_LIMIT_ENV} must be a whole number.")
    return int(value)


# Background workers re-check queued runs without a request session. They register their
# session factory at startup so invites in the database count there too; without one, only
# the operator list in REFACTRA_ALLOWED_GITHUB_USER_IDS does.
_invite_sessions = None


def use_invite_store(session_factory) -> None:
    global _invite_sessions
    _invite_sessions = session_factory


def _positive_id(value: str) -> int:
    if not re.fullmatch(r"[1-9][0-9]*", value.strip()):
        raise ValueError("Repository access settings require positive numeric IDs.")
    return int(value)


@dataclass(frozen=True)
class RepositoryAccessPolicy:
    """Who may use Refactra. Which repositories is GitHub's decision, through the App
    installation and the user's current write permission."""

    allowed_user_ids: frozenset[int] = frozenset()

    @classmethod
    def from_env(cls) -> "RepositoryAccessPolicy":
        users = os.getenv("REFACTRA_ALLOWED_GITHUB_USER_IDS", "").strip()
        return cls(
            allowed_user_ids=(
                frozenset(_positive_id(value) for value in users.split(","))
                if users
                else frozenset()
            ),
        )

    def access(self, session: Session, user_id: int) -> Access:
        if user_id in self.allowed_user_ids:
            return "allowed"
        status = session.scalar(
            select(UserAccess.status).where(UserAccess.github_user_id == user_id)
        )
        if status is None:
            return "unlisted"  # Never signed in, or the waitlist was full when they did.
        return {"invited": "allowed", "waitlisted": "waitlisted"}.get(status, "denied")

    def allows(self, user_id: int) -> bool:
        """For workers: the operator list, plus invites when a store is registered."""
        if user_id in self.allowed_user_ids:
            return True
        if _invite_sessions is None:
            return False
        with _invite_sessions() as session:
            return self.access(session, user_id) == "allowed"

    def require_allowed_user(self, session: Session, token: str | None) -> GitHubIdentity:
        """Resolve an active session for an owner or an invited user."""
        identity = resolve_session(session, token)
        if identity is None:
            raise HTTPException(
                401,
                {"code": "authentication_required", "message": "Sign in to access repositories."},
            )
        access = self.access(session, identity.user_id)
        if access != "allowed":
            notice = {"waitlisted": WAITLISTED, "unlisted": WAITLIST_FULL}.get(access, DENIED)
            raise HTTPException(403, notice)
        return identity

    def join_waitlist(self, session: Session, identity: GitHubIdentity) -> Access:
        """Record a signed-in user who is not allowed yet; the caller commits."""
        access = self.access(session, identity.user_id)
        if access == "allowed" or access == "waitlisted":
            if access == "waitlisted":
                session.execute(
                    UserAccess.__table__.update()
                    .where(UserAccess.github_user_id == identity.user_id)
                    .values(github_login=identity.login)
                )
            return access
        if access == "denied":
            return "denied"  # Removed users are not put back on the waitlist.
        waiting = session.scalar(
            select(func.count()).select_from(UserAccess).where(UserAccess.status == "waitlisted")
        )
        if waiting >= waitlist_limit():
            # A soft cap: two sign-ins at the same moment may both still get in.
            return "unlisted"
        session.execute(
            insert(UserAccess)
            .values(
                github_user_id=identity.user_id, github_login=identity.login, status="waitlisted"
            )
            .on_conflict_do_nothing()
        )
        return "waitlisted"
