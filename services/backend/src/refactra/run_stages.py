"""User-facing explanations for stopped runs, shared by the run routes and the history."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from refactra.models import RunEvent
from refactra.publication_target import PUBLISH_CANDIDATE
from refactra.refactoring_plan import APPLY_PLAN_APPROVAL
from refactra.repository_analysis_worker import GENERATE_CANDIDATE
from refactra.repository_candidate import VALIDATE_CANDIDATE, VALIDATION_REPAIR_EVENT

ANALYSIS_FAILURE_MESSAGES = {
    "analysis_access_revoked": "The run owner no longer has access to this repository.",
    "analysis_access_unavailable": "GitHub access could not be verified. Submit the run again.",
    "analysis_access_unconfigured": "The worker's repository access settings are unavailable.",
    "snapshot_unavailable": "The pinned source could not be retrieved. Submit the run again.",
    "snapshot_unsupported": "The pinned source exceeds the supported analysis limits.",
    "snapshot_too_large": (
        "This repository is larger than Refactra supports: at most 10 MB as GitHub's zip download, "
        "1,000 files, 2 MB per file and 20 MB in total. Try a smaller repository."
    ),
    "worker_command_failed": "The worker stopped this run after an unexpected error.",
    "command_attempts_exhausted": "The worker stopped this run after repeated interruptions.",
    "analysis_budget_exceeded": "The run reached an analysis budget limit.",
    "analysis_input_invalid": "The saved input could not be analyzed.",
    "analysis_outcome_unknown": "The model request outcome could not be confirmed.",
    "analysis_provider_failed": "The model did not return a complete analysis.",
    "analysis_result_missing": "The model request was recorded, but the analysis was not saved.",
    "github_access_removed": "Refactra's GitHub App was removed from this repository.",
}

# Publication stop codes with their own explanation; others use the publishing stage's message.
PUBLICATION_FAILURE_MESSAGES = {
    "publication_base_moved": (
        "The base branch changed on GitHub after this run started, so the change was not "
        "published: it was made and checked against the older code. Start a similar task to "
        "redo it on the current branch."
    ),
    "publication_drafts_unsupported": (
        "The new branch is on GitHub, but GitHub allows draft pull requests in a private "
        "repository only on its Team and Enterprise plans. You can open a pull request from that "
        "branch on GitHub yourself."
    ),
}

# The code for a pinned commit that is too large in Git (candidate_commit.MAX_BASE_BYTES).
BASE_TOO_LARGE = (
    "The change could not be prepared, because this repository's files take more than 50 MB in "
    "Git. Files that export-ignore keeps out of GitHub's zip download count too. Try a smaller "
    "repository."
)

_RENEWS = "It renews on the first of next month (UTC)."
_TOO_LARGE = (
    "The files this task needs are too large for one model request. Start a new run that names "
    "fewer or smaller files."
)
# The limit that stopped a run (BudgetExceeded.code). The run's own limits share RUN_LIMIT.
LIMIT_MESSAGES = {
    "user_monthly_cost": f"You have used this month's model allowance. {_RENEWS}",
    "monthly_cost": f"Refactra has used this month's model budget. {_RENEWS}",
    "request_input_tokens": _TOO_LARGE,
    "model_context_tokens": _TOO_LARGE,
}
RUN_LIMIT = "This run has used all the model requests it may make. Start a similar task to go on."

# Candidate command kind -> (progress state, failure message).
CANDIDATE_STAGES = {
    APPLY_PLAN_APPROVAL: ("queued", "The worker could not verify the approved plan."),
    GENERATE_CANDIDATE: ("generating", "The worker could not generate the candidate patch."),
    VALIDATE_CANDIDATE: ("validating", "Candidate validation failed."),
    PUBLISH_CANDIDATE: ("publishing", "The worker could not finish publishing the draft PR."),
}

# The newest event of each type says why a run's latest step stopped.
STOP_EVENTS = (
    "RUN_STOPPED",
    "PLAN_GENERATION_FAILED",
    "CANDIDATE_GENERATION_FAILED",
    VALIDATION_REPAIR_EVENT,
    "CANDIDATE_VALIDATION_STOPPED",
    "PUBLICATION_STOPPED",
)


def latest_events(session: Session, run_ids: list[UUID], types) -> dict[UUID, dict[str, dict]]:
    """Each run's newest payload per event type."""
    events: dict[UUID, dict[str, dict]] = {}
    for run_id, kind, payload in session.execute(
        select(RunEvent.run_id, RunEvent.event_type, RunEvent.payload)
        .where(RunEvent.run_id.in_(run_ids), RunEvent.event_type.in_(types))
        .order_by(RunEvent.id)
    ):
        events.setdefault(run_id, {})[kind] = payload if isinstance(payload, dict) else {}
    return events


def latest_event(session: Session, run_id: UUID, kind: str) -> dict:
    return latest_events(session, [run_id], [kind]).get(run_id, {}).get(kind, {})


def _limit(stop: dict) -> str:
    return LIMIT_MESSAGES.get(stop.get("limit"), RUN_LIMIT)


def analysis_failure(stop: dict) -> tuple[str, str]:
    """The stop code and message of a run that ended before its plan."""
    code = stop.get("code")
    if code == "analysis_budget_exceeded":
        return code, _limit(stop)
    if code in ANALYSIS_FAILURE_MESSAGES:
        return code, ANALYSIS_FAILURE_MESSAGES[code]
    return "analysis_failed", "Analysis could not be completed."


def plan_failure(stop: dict, *, updating: bool = False) -> str:
    """Why no plan was saved, or with `updating`, why a saved plan was not updated."""
    if stop.get("code") == "plan_budget_exceeded":
        message = _limit(stop)
        if updating and message == RUN_LIMIT:
            return (
                "This run has no model requests left for another plan update, because the rest is "
                "kept for making the change. Approve this plan, or start a similar task that "
                "includes your changes."
            )
        return message
    if updating:
        return "The worker could not update the plan. Revise your feedback and try again."
    return "The worker could not generate a plan. Start the run again."


def candidate_failure(kind: str, events: dict[str, dict]) -> str:
    """Why a step after plan approval stopped, from saved codes and our own fixed reasons. Names a
    recorded path at most, never file contents."""
    message = CANDIDATE_STAGES[kind][1]
    if kind == PUBLISH_CANDIDATE:
        stop = events.get("PUBLICATION_STOPPED", {})
        return PUBLICATION_FAILURE_MESSAGES.get(stop.get("code"), message)
    if kind == VALIDATE_CANDIDATE:
        stop = events.get("CANDIDATE_VALIDATION_STOPPED", {})
        if stop.get("code") == "candidate_base_too_large":
            return BASE_TOO_LARGE
        detail = stop.get("detail")
        if not detail or not isinstance(detail, str):
            return message
        repaired = VALIDATION_REPAIR_EVENT in events
        attempt = " after one automatic repair" if repaired else ""
        return f"The change failed its checks{attempt}: {detail}"
    if kind == GENERATE_CANDIDATE:
        stop = events.get("CANDIDATE_GENERATION_FAILED", {})
        code, path, rejection = stop.get("code"), stop.get("path"), stop.get("rejection")
        if code == "candidate_budget_exceeded":
            return _limit(stop)
        if code == "candidate_source_withheld" and isinstance(path, str):
            return (
                f"{path} may contain a credential, so it was not sent to the model. "
                "Remove the credential from that file, then start a new run."
            )
        if code == "candidate_generation_failed" and rejection and isinstance(rejection, str):
            if rejection == "The approved candidate made no changes.":
                return (
                    "The model's change made no edits, twice. The plan may describe work that is "
                    "already done; start a new run with a more specific task."
                )
            return f"The model's change was rejected twice: {rejection}"
    return message
