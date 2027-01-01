"""User-facing explanations for stopped runs, shared by the run routes and the history."""

from refactra.publication_target import PUBLISH_CANDIDATE
from refactra.refactoring_plan import APPLY_PLAN_APPROVAL
from refactra.repository_analysis_worker import GENERATE_CANDIDATE
from refactra.repository_candidate import VALIDATE_CANDIDATE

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
}

# Candidate command kind -> (progress state, failure message).
CANDIDATE_STAGES = {
    APPLY_PLAN_APPROVAL: ("queued", "The worker could not verify the approved plan."),
    GENERATE_CANDIDATE: ("generating", "The worker could not generate the candidate patch."),
    VALIDATE_CANDIDATE: ("validating", "Candidate validation failed."),
    PUBLISH_CANDIDATE: ("publishing", "The worker could not finish publishing the draft PR."),
}
