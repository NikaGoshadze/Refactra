"""Open or recover the draft pull request for an approved GitHub branch."""

import argparse
import json
from datetime import timedelta
from pathlib import Path
from uuid import UUID

import httpx
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from refactra import publication_text
from refactra.config import Settings
from refactra.db import make_engine, sessions
from refactra.diagnostics import diagnostic_id
from refactra.github_app import GitHubAppError, is_temporary
from refactra.models import Run, RunEvent, RunPublicationTarget
from refactra.publication_branch import load_approved_target, push_approved_branch
from refactra.publication_target import (
    PUBLICATION_BRANCH_PUSHED,
    PUBLICATION_PR_OPENED,
    PUBLISH_CANDIDATE,
    BaseBranchMoved,
    PublicationTargetError,
    load_publication_approval,
    publication_command_key,
)
from refactra.repository_analysis_worker import _claimed_command
from refactra.repository_plan_worker import authorize_run_repository
from refactra.repository_revision import resolve_revision

# Growing gaps in seconds, because an approved change cannot be queued again once publishing has
# stopped. Four gaps make five tries, all that MAX_COMMAND_ATTEMPTS allows one command.
PUBLICATION_RETRY_DELAYS = (5, 15, 45, 90)


def _publication_event(session: Session, run_id: UUID, kind: str) -> dict | None:
    return session.scalar(
        select(RunEvent.payload)
        .where(RunEvent.run_id == run_id, RunEvent.event_type == kind)
        .order_by(RunEvent.id)
        .limit(1)
    )


def _draft_number(pr: dict, run: Run, head: str, commit: str) -> int:
    # The base commit is not compared: that branch can move while the draft opens, and the draft
    # still holds exactly the approved commit.
    number = pr["number"]
    if (
        type(number) is not int
        or number <= 0
        or pr["state"] != "open"
        or pr["draft"] is not True
        or (pr["head"]["repo"]["id"], pr["head"]["ref"], pr["head"]["sha"])
        != (run.github_repository_id, head, commit)
        or (pr["base"]["repo"]["id"], pr["base"]["ref"])
        != (run.github_repository_id, run.base_branch)
    ):
        raise PublicationTargetError("The GitHub pull request does not match the approved draft.")
    return number


class DraftsUnsupported(GitHubAppError):
    """A private repository on a GitHub plan without draft pull requests."""


def _refuses_drafts(response: httpx.Response) -> bool:
    """GitHub answers "Draft pull requests are not supported in this repository." """
    try:
        body = response.json()
        problems = [body.get("message"), *(item.get("message") for item in body.get("errors", []))]
    except (AttributeError, TypeError, ValueError):
        return False
    return any("draft pull requests are not supported" in str(text).lower() for text in problems)


def _open_or_find_draft(
    client: httpx.Client,
    repository: str,
    run: Run,
    head: str,
    commit: str,
    pull_request: dict[str, str],
    *,
    base_moved: bool,
) -> int:
    path = f"/repos/{repository}/pulls"
    params = {"state": "all", "head": f"{repository.split('/')[0]}:{head}", "per_page": 2}

    def existing_draft() -> int | None:
        response = client.get(path, params=params)
        response.raise_for_status()
        entries = response.json()
        if not isinstance(entries, list) or len(entries) > 1:
            raise PublicationTargetError("GitHub returned an ambiguous pull request listing.")
        return _draft_number(entries[0], run, head, commit) if entries else None

    temporary = False
    try:
        if number := existing_draft():
            return number
        if base_moved:
            # Not checked sooner: an earlier try may have opened the draft without an answer.
            raise BaseBranchMoved("The GitHub base branch moved after the approved push.")
        response = client.post(
            path,
            json={
                "title": pull_request["title"],
                "head": head,
                "base": run.base_branch,
                "draft": True,
                "body": pull_request["body"],
            },
        )
        if response.status_code == 201:
            return _draft_number(response.json(), run, head, commit)
        if response.status_code == 422:
            if number := existing_draft():
                return number
            if _refuses_drafts(response):
                raise DraftsUnsupported("GitHub does not offer draft pull requests here.")
        response.raise_for_status()
    except (httpx.HTTPError, KeyError, TypeError) as error:
        temporary = is_temporary(error)
    raise GitHubAppError(
        "GitHub could not confirm the draft. Retry to check the existing branch.",
        temporary=temporary,
    ) from None


def open_approved_draft(session_factory, run_id: UUID) -> dict:
    with session_factory() as session:
        run, target_sha, commit, head, result = load_approved_target(session, run_id)
        branch = _publication_event(session, run_id, PUBLICATION_BRANCH_PUSHED)
        # The approved target carries the AI-written title and body; older targets do not.
        approved = json.loads(session.get(RunPublicationTarget, result.id).document).get(
            "publication"
        )
        if approved:
            pull_request = {
                "title": approved["pull_request_title"],
                "body": approved["pull_request_body"],
            }
        else:
            saved = json.loads(result.document)
            pull_request = publication_text.pull_request_text(
                None,
                commit=commit,
                base_sha=run.base_sha,
                warnings=publication_text.validation_warnings(saved["validation"], diagnostic_id),
                text_changes=publication_text.text_change_notes(saved.get("review")),
            )
    if branch is None or (branch["target_sha256"], branch["commit_sha"], branch["head_branch"]) != (
        target_sha,
        commit,
        head,
    ):
        raise PublicationTargetError("Push the approved branch before opening its draft PR.")
    app, reader = authorize_run_repository(run)
    with session_factory() as session:
        recorded = _publication_event(session, run_id, PUBLICATION_PR_OPENED)
    if recorded is not None:
        return _matching_receipt(recorded, branch)

    # GitHub calls run with no database transaction or row lock held. A retry after an
    # ambiguous response finds the existing draft before creating one.
    base = resolve_revision(reader, base_branch=run.base_branch, transport=app.transport)
    tip = resolve_revision(reader, base_branch=head, transport=app.transport)
    if (base.full_name, tip.full_name, tip.commit_sha) != (
        branch["repository"],
        branch["repository"],
        commit,
    ):
        raise PublicationTargetError("The GitHub branches no longer match the approved commits.")
    writer = app.mint_pull_request_token(run.github_installation_id, run.github_repository_id)
    with httpx.Client(
        base_url="https://api.github.com",
        timeout=10.0,
        follow_redirects=False,
        trust_env=False,
        transport=app.transport,
        headers={
            "Authorization": f"Bearer {writer.value}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2026-03-10",
        },
    ) as client:
        number = _open_or_find_draft(
            client,
            base.full_name,
            run,
            head,
            commit,
            pull_request,
            base_moved=base.commit_sha != run.base_sha,
        )
    receipt = {
        **branch,
        "pull_request_number": number,
        "pull_request_url": f"https://github.com/{base.full_name}/pull/{number}",
    }
    with session_factory.begin() as session:
        # Lock only to record the verified outcome once.
        session.get(Run, run_id, with_for_update=True)
        recorded = _publication_event(session, run_id, PUBLICATION_PR_OPENED)
        if recorded is not None:
            return _matching_receipt(recorded, branch)
        session.add(RunEvent(run_id=run_id, event_type=PUBLICATION_PR_OPENED, payload=receipt))
    return receipt


def _matching_receipt(receipt: dict, branch: dict) -> dict:
    if any(receipt.get(key) != value for key, value in branch.items()):
        raise PublicationTargetError(
            "The recorded pull request does not match the approved branch."
        )
    return receipt


def process_approved_publication(
    session_factory,
    command_id: UUID,
    worker_id: str,
    *,
    artifacts: Path,
    source: Path | None = None,
) -> bool:
    with session_factory.begin() as session:
        command = _claimed_command(session, command_id, worker_id)
        now = session.scalar(select(func.now()))
        if command is None or command.kind != PUBLISH_CANDIDATE or command.lease_until <= now:
            return False
        run_id, attempt = command.run_id, command.attempts
        approval = load_publication_approval(session, run_id)
        valid = approval is not None and command.dedupe_key == publication_command_key(
            run_id, approval.target_sha256
        )
        pushed = _publication_event(session, run_id, PUBLICATION_BRANCH_PUSHED)

    code = "publication_approval_mismatch"
    success = retry = False
    if valid:
        try:
            if pushed is None:
                code = "publication_push_failed"
                artifact = artifacts / f"{run_id}-r{approval.result_revision}"
                push_approved_branch(session_factory, run_id, artifact, source=source)
            code = "publication_draft_failed"
            open_approved_draft(session_factory, run_id)
            success = True
        except BaseBranchMoved:
            code = "publication_base_moved"  # Retrying cannot help; the user starts again.
        except DraftsUnsupported:
            code = "publication_drafts_unsupported"  # Nor here; the pushed branch stays.
        except (
            GitHubAppError,
            HTTPException,
            KeyError,
            OSError,
            TypeError,
            ValueError,
        ) as error:
            # Persist the stage without copying credentials or upstream responses.
            # GitHub can also refuse a draft for a moment because the new branch is not visible
            # everywhere yet, so its refusals get one more try.
            refusals = 1 if isinstance(error, GitHubAppError) else 0
            retry = attempt <= (len(PUBLICATION_RETRY_DELAYS) if is_temporary(error) else refusals)

    with session_factory.begin() as session:
        command = _claimed_command(session, command_id, worker_id)
        if command is None or command.attempts != attempt:
            return False
        now = session.scalar(select(func.now()))
        command.lease_until = None
        if retry:
            command.status = "PENDING"
            command.claimed_by = None
            command.available_at = now + timedelta(seconds=PUBLICATION_RETRY_DELAYS[attempt - 1])
        else:
            command.status = "DONE" if success else "FAILED"
            command.completed_at = now
        if not success:
            session.add(
                RunEvent(
                    run_id=run_id,
                    event_type="PUBLICATION_RETRY_SCHEDULED" if retry else "PUBLICATION_STOPPED",
                    payload={"command_id": str(command_id), "code": code},
                )
            )
        return True


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", type=UUID)
    args = parser.parse_args()
    engine = make_engine(Settings.from_env().database_url)
    try:
        print(json.dumps(open_approved_draft(sessions(engine), args.run_id)))
    except (PublicationTargetError, GitHubAppError) as error:
        raise SystemExit(str(error)) from None
    except (HTTPException, OSError, SQLAlchemyError, ValueError, KeyError, TypeError):
        raise SystemExit(
            "Draft PR publication stopped. Check repository access and publication state."
        ) from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
