from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Path, Request, Response
from pydantic import AwareDatetime, BaseModel
from sqlalchemy import func, update

from refactra.auth_sessions import resolve_session
from refactra.github_auth import GitHubOAuthConfig
from refactra.models import UserAccess
from refactra.repository_access import RepositoryAccessPolicy
from refactra.session_routes import is_trusted_mutation

UserID = Annotated[int, Path(gt=0, le=2**63 - 1)]


class WaitlistEntry(BaseModel):
    github_login: str
    requested_at: AwareDatetime
    status: Literal["waitlisted", "invited", "removed"]


class Decision(BaseModel):
    decision: Literal["approve", "decline"]
    requested_at: AwareDatetime


def create_waitlist_review_router(session_factory) -> APIRouter:
    router = APIRouter(prefix="/api/v1/waitlist", tags=["Waitlist"])
    oauth = GitHubOAuthConfig.from_env()
    owner_ids = RepositoryAccessPolicy.from_env().allowed_user_ids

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
            result = WaitlistEntry.model_validate(entry, from_attributes=True)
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
            entry = session.scalar(
                update(UserAccess)
                .where(
                    UserAccess.github_user_id == user_id,
                    UserAccess.requested_at == choice.requested_at,
                    UserAccess.status == "waitlisted",
                )
                .values(
                    status="invited" if choice.decision == "approve" else "removed",
                    decided_at=func.now(),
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
            result = WaitlistEntry.model_validate(entry, from_attributes=True)
        response.headers["Cache-Control"] = "no-store"
        return result

    return router
