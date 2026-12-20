from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Path, Request, Response
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import func, select, update

from refactra.auth_sessions import resolve_session
from refactra.github_auth import GitHubOAuthConfig
from refactra.invitation_email import InvitationMailer
from refactra.models import UserAccess
from refactra.repository_access import RepositoryAccessPolicy
from refactra.session_routes import is_trusted_mutation

UserID = Annotated[int, Path(gt=0, le=2**63 - 1)]


class WaitlistEntry(BaseModel):
    github_login: str
    requested_at: AwareDatetime
    status: Literal["waitlisted", "invited", "removed"]
    invitation_delivery: (
        Literal["disabled", "missing_email", "pending", "sending", "sent", "failed", "uncertain"]
        | None
    ) = None
    invitation_attempt: int = 0


class Decision(BaseModel):
    decision: Literal["approve", "decline", "retry_email"]
    requested_at: AwareDatetime
    invitation_attempt: int | None = Field(default=None, ge=0)


def create_waitlist_review_router(session_factory) -> APIRouter:
    router = APIRouter(prefix="/api/v1/waitlist", tags=["Waitlist"])
    oauth = GitHubOAuthConfig.from_env()
    owner_ids = RepositoryAccessPolicy.from_env().allowed_user_ids
    mailer = InvitationMailer.from_env()

    def present(entry: UserAccess) -> WaitlistEntry:
        result = WaitlistEntry.model_validate(entry, from_attributes=True)
        if entry.status != "invited":
            result.invitation_delivery = None
        elif entry.invitation_delivery in {"pending", "failed"}:
            if mailer is None:
                result.invitation_delivery = "disabled"
            elif entry.invitation_email is None:
                result.invitation_delivery = "missing_email"
        elif (
            entry.invitation_delivery == "sending"
            and entry.invitation_started_at is not None
            and entry.invitation_started_at < datetime.now(UTC) - timedelta(minutes=2)
        ):
            result.invitation_delivery = "uncertain"
        return result

    def deliver(user_id: int, requested_at: datetime, attempt: int) -> bool:
        if mailer is None:
            return False
        conditions = (
            UserAccess.github_user_id == user_id,
            UserAccess.requested_at == requested_at,
            UserAccess.status == "invited",
            UserAccess.invitation_email.is_not(None),
        )
        # Commit the claim before contacting SMTP. An interrupted attempt is never resent
        # automatically, since the relay may already have accepted it.
        with session_factory.begin() as session:
            claimed = session.scalar(
                update(UserAccess)
                .where(
                    *conditions,
                    UserAccess.invitation_delivery.in_(("pending", "failed")),
                    UserAccess.invitation_attempt == attempt,
                )
                .values(
                    invitation_delivery="sending",
                    invitation_attempt=attempt + 1,
                    invitation_started_at=func.now(),
                )
                .returning(UserAccess.invitation_attempt)
            )
        if claimed is None:
            return False
        # Serialize with account deletion or revocation once delivery starts.
        with session_factory.begin() as session:
            entry = session.scalar(
                select(UserAccess)
                .where(
                    *conditions,
                    UserAccess.invitation_delivery == "sending",
                    UserAccess.invitation_attempt == claimed,
                )
                .with_for_update()
            )
            if entry is not None and entry.invitation_email is not None:
                sign_in_url = (
                    urlsplit(oauth.callback_url)
                    ._replace(path="/sign-in", query="", fragment="")
                    .geturl()
                )
                entry.invitation_delivery = mailer.send(entry.invitation_email, sign_in_url)
                if entry.invitation_delivery != "failed":
                    entry.invitation_email = None
        return True

    def require_owner(session, request: Request) -> None:
        identity = resolve_session(session, request.cookies.get(oauth.session_cookie_name))
        if identity is None:
            raise HTTPException(
                401,
                {"code": "authentication_required", "message": "Sign in to review the request."},
            )
        if identity.user_id not in owner_ids:
            raise HTTPException(
                403,
                {"code": "owner_required", "message": "Only a Refactra owner can review access."},
            )

    @router.get("/{user_id}/review", response_model=WaitlistEntry)
    def review(user_id: UserID, request: Request, response: Response):
        with session_factory() as session:
            require_owner(session, request)
            entry = session.get(UserAccess, user_id)
            if entry is None:
                raise HTTPException(
                    404,
                    {"code": "waitlist_entry_missing", "message": "This request no longer exists."},
                )
            result = present(entry)
        response.headers["Cache-Control"] = "no-store"
        return result

    @router.post("/{user_id}/review", response_model=WaitlistEntry)
    def decide(user_id: UserID, choice: Decision, request: Request, response: Response):
        if not is_trusted_mutation(request, oauth):
            raise HTTPException(
                403, {"code": "csrf_rejected", "message": "Review requires a trusted origin."}
            )
        with session_factory.begin() as session:
            require_owner(session, request)
            if choice.decision != "retry_email":
                approved = choice.decision == "approve"
                entry = session.scalar(
                    update(UserAccess)
                    .where(
                        UserAccess.github_user_id == user_id,
                        UserAccess.requested_at == choice.requested_at,
                        UserAccess.status == "waitlisted",
                    )
                    .values(
                        status="invited" if approved else "removed",
                        decided_at=func.now(),
                        invitation_delivery="pending" if approved else None,
                        invitation_email=UserAccess.invitation_email if approved else None,
                    )
                    .returning(UserAccess)
                )
                if entry is None:
                    raise HTTPException(
                        409,
                        {
                            "code": "waitlist_entry_changed",
                            "message": "This request changed. Reload to see its current status.",
                        },
                    )
                if not approved:
                    response.headers["Cache-Control"] = "no-store"
                    return present(entry)
        if choice.decision == "approve":
            deliver(user_id, choice.requested_at, 0)
        elif choice.invitation_attempt is None or not deliver(
            user_id, choice.requested_at, choice.invitation_attempt
        ):
            raise HTTPException(
                409,
                {
                    "code": "invitation_not_retryable",
                    "message": "This invitation cannot be retried. Reload to check its status.",
                },
            )
        return review(user_id, request, response)

    return router
