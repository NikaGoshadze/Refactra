"""One temporary GitHub or Git failure after the analysis is tried again; a refusal stops at once.

GitHub is a fake behind the real access, revision and snapshot code, so these tests also cover
which answers count as temporary. None of the retries may repeat a model call.
"""

import json
import subprocess
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import select

import refactra.candidate_commit as commit
import refactra.candidate_validation_worker as validation_worker
import refactra.publication_pr as draft
import refactra.run_access as run_access
from refactra.analysis_context import save_analysis_context
from refactra.models import (
    Run,
    RunCandidateResult,
    RunCommand,
    RunEvent,
    RunPublicationTarget,
)
from refactra.openai_analysis import OpenAIAnalysisProvider
from refactra.publication_target import (
    PUBLICATION_BRANCH_PUSHED,
    PUBLICATION_PR_OPENED,
    PUBLISH_CANDIDATE,
    approve_publication_target,
)
from refactra.refactoring_plan import (
    APPLY_PLAN_APPROVAL,
    approve_refactoring_plan,
    save_refactoring_plan,
)
from refactra.repository_analysis_worker import (
    GENERATE_CANDIDATE,
    GENERATE_PLAN,
    WORKFLOW,
    enqueue_repository_analysis,
    process_repository_plan_approval,
)
from refactra.repository_candidate import VALIDATE_CANDIDATE, process_repository_candidate
from refactra.repository_plan_worker import process_initial_plan
from refactra.repository_validation import ValidationResult, candidate_checks
from refactra.run_access import RepositoryAuthorizer
from refactra.run_history import list_runs
from refactra.worker import claim_command
from refactra.worker_health import MAX_COMMAND_ATTEMPTS

from .test_analysis_context import prepare
from .test_candidate_commit import pinned_source as pinned_source
from .test_openai_analysis import response
from .test_refactoring_plan import analyze_fixture_run
from .test_refactoring_plan import proposal as proposal
from .test_repository_snapshot import zip_bytes

PERMISSION = "/collaborators/fixture/permission"
INSTALLATION = "/installation"
ARCHIVE = "/zipball/" + "a" * 40
DOWNLOAD = "/fixture/repo/zip"
PULLS = "/repos/fixture/repo/pulls"
LIMITED = (403, {"x-ratelimit-remaining": "0"})
CALL = ["/v1/responses/input_tokens", "/v1/responses"]  # One counted and sent model request.
NEW_CART = "def cart(): return 2\n"
COMMIT = "b" * 40


class FakeGitHub:
    """Grants access to fixture/repo. `faults` lists (path ending, answer), each used once; an
    answer of None is the normal one."""

    def __init__(self):
        self.faults = []
        self.branches = {"main": "a" * 40}
        self.opened = []  # Draft pull requests that exist on GitHub.
        self.requests = []

    def __call__(self, request):
        path = request.url.path
        self.requests.append((request.method, path))
        fault = next((item for item in self.faults if path.endswith(item[0])), None)
        if fault:
            self.faults.remove(fault)
        if fault and fault[1] is not None:
            if fault[1] == "timeout":
                raise httpx.ReadTimeout("No answer", request=request)
            status, headers = fault[1] if isinstance(fault[1], tuple) else (fault[1], {})
            return httpx.Response(status, headers=headers)
        if path == DOWNLOAD:
            files = [("root/src/cart.py", b"def cart(): return 1\n")]
            return httpx.Response(200, stream=httpx.ByteStream(zip_bytes(files)))
        if "/zipball/" in path:
            location = f"https://codeload.github.com{DOWNLOAD}"
            return httpx.Response(302, headers={"Location": location})
        if path.endswith("/access_tokens"):
            scope = json.loads(request.content)["permissions"]
            expires = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
            token = {"token": "ghs_fixture", "expires_at": expires, "permissions": scope}
            return httpx.Response(201, json={**token, "repositories": [{"id": 42}]})
        if path == PULLS:
            return self.pulls(request)
        name = path.rpartition("heads/")[2]
        branch = {"type": "commit", "sha": self.branches.get(name)}
        answers = {
            "/repositories/42/installation": {"id": 77},
            "/repositories/42": {"id": 42, "full_name": "fixture/repo", "default_branch": "main"},
            "/user/123": {"id": 123, "login": "fixture"},
            "/repos/fixture/repo" + PERMISSION: {"user": {"id": 123}, "permission": "write"},
            f"/repos/fixture/repo/git/ref/heads/{name}": {
                "ref": f"refs/heads/{name}",
                "object": branch,
            },
        }
        return httpx.Response(200, json=answers[path])

    def pulls(self, request):
        if request.method == "GET":
            return httpx.Response(200, json=self.opened)
        body = json.loads(request.content)
        repo = {"id": 42}
        pull = {
            "number": 18,
            "state": "open",
            "draft": body["draft"],
            "base": {"repo": repo, "ref": body["base"], "sha": self.branches["main"]},
            "head": {"repo": repo, "ref": body["head"], "sha": self.branches[body["head"]]},
        }
        self.opened.append(pull)
        return httpx.Response(201, json=pull)


@pytest.fixture(scope="module")
def app_key(tmp_path_factory):
    path = tmp_path_factory.mktemp("app") / "app.pem"
    path.write_bytes(
        rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return path


@pytest.fixture
def github(monkeypatch, app_key):
    monkeypatch.setenv("REFACTRA_ALLOWED_GITHUB_USER_IDS", "123")
    monkeypatch.setenv("REFACTRA_GITHUB_CLIENT_ID", "fixture-client")
    monkeypatch.setenv("REFACTRA_GITHUB_PRIVATE_KEY_PATH", str(app_key))
    fake = FakeGitHub()
    authorizer = RepositoryAuthorizer(transport=httpx.MockTransport(fake))
    monkeypatch.setattr(run_access, "RepositoryAuthorizer", lambda: authorizer)
    return fake


class _Crash(BaseException):
    """The worker process died; worker error handling does not catch it."""


def model(calls, *texts):
    """A provider that gives these replies in order; a text of None kills the worker instead."""
    replies = iter(texts)

    def handle(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/input_tokens"):
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 100}
            )
        text = next(replies)
        if text is None:
            raise _Crash
        payload = response()
        payload["output"][0]["content"][0]["text"] = json.dumps(text)
        return httpx.Response(200, json=payload)

    return OpenAIAnalysisProvider("fixture", httpx.MockTransport(handle))


def analyzed(session_factory, **options):
    run, _, context = prepare(session_factory, **options)
    with session_factory.begin() as session:
        save_analysis_context(session, context)
        enqueue_repository_analysis(session, run.id)
    return run


def approved(session_factory, proposal, **options):
    """A run whose approved plan changes src/cart.py; generation is queued next."""
    run = analyzed(session_factory, **options)
    analyze_fixture_run(session_factory)
    with session_factory.begin() as session:
        plan = save_refactoring_plan(session, run.id, proposal, expected_revision=0)
        approve_refactoring_plan(
            session,
            run.id,
            plan_id=plan.id,
            revision=1,
            sha256=plan.sha256,
            actor_id=run.requested_by,
        )
    job = claim_command(session_factory, "worker", workflow=WORKFLOW, kind=APPLY_PLAN_APPROVAL)
    assert process_repository_plan_approval(session_factory, job, "worker")
    return run


def settle(session_factory, kind, process):
    """Run one command until it ends, without the waits. Returns its status, the seconds it was
    told to wait before each new try, and the code of its final stop."""
    waits = []
    while True:
        job = claim_command(session_factory, "worker", workflow=WORKFLOW, kind=kind)
        assert job is not None and process(job)
        with session_factory.begin() as session:
            command = session.get(RunCommand, job)
            latest = session.scalar(select(RunEvent).order_by(RunEvent.id.desc()).limit(1))
            if command.status != "PENDING":
                return command.status, waits, latest.payload.get("code")
            assert command.claimed_by is None and command.lease_until is None
            # Written in the same transaction, so both carry the same database time.
            waits.append((command.available_at - latest.occurred_at).total_seconds())
            command.available_at = latest.occurred_at


def lose_worker(session_factory, kind, process):
    """The worker dies in the middle of the command; its lease then runs out."""
    job = claim_command(session_factory, "lost", workflow=WORKFLOW, kind=kind)
    with pytest.raises(_Crash):
        process(job, "lost")
    with session_factory.begin() as session:
        session.get(RunCommand, job).lease_until = datetime.now(UTC) - timedelta(minutes=1)


OUTCOMES = [
    ([502], "DONE", [15]),
    (["timeout", LIMITED], "DONE", [15, 15]),
    ([429, (403, {"retry-after": "60"}), 503], "FAILED", [15, 15]),
    ([(403, {"x-ratelimit-remaining": "4999"})], "FAILED", []),
    ([404], "FAILED", []),
]


@pytest.mark.parametrize("path", [PERMISSION, INSTALLATION])
@pytest.mark.parametrize("answers,status,waits", OUTCOMES)
def test_a_plan_waits_for_github_before_its_model_call(
    session_factory, github, proposal, path, answers, status, waits
):
    analyzed(session_factory)
    analyze_fixture_run(session_factory, queue_plan=True)
    github.faults = [(path, answer) for answer in answers]
    calls = []
    provider = model(calls, {**proposal, "title": "Extract the cart calculation"})
    assert settle(
        session_factory,
        GENERATE_PLAN,
        lambda job: process_initial_plan(session_factory, job, "worker", provider),
    ) == (status, waits, "plan_generation_failed" if status == "FAILED" else None)
    assert calls == (CALL if status == "DONE" else [])


@pytest.mark.parametrize("path", [ARCHIVE, DOWNLOAD])
@pytest.mark.parametrize("answers,status,waits", OUTCOMES)
def test_generation_waits_for_github_before_its_model_call(
    session_factory, github, proposal, path, answers, status, waits
):
    approved(session_factory, proposal)
    github.faults = [(path, answer) for answer in answers]
    calls = []
    provider = model(calls, {"edits": {"src/cart.py": NEW_CART}})
    assert settle(
        session_factory,
        GENERATE_CANDIDATE,
        lambda job: process_repository_candidate(session_factory, job, "worker", provider),
    ) == (status, waits, "candidate_generation_failed" if status == "FAILED" else None)
    assert calls == (CALL if status == "DONE" else [])


def test_a_download_slower_than_the_lease_does_not_end_generation(
    session_factory, github, proposal, monkeypatch
):
    approved(session_factory, proposal)
    calls = []
    provider = model(calls, {"edits": {"src/cart.py": NEW_CART}})
    job = claim_command(session_factory, "worker", workflow=WORKFLOW, kind=GENERATE_CANDIDATE)
    count = OpenAIAnalysisProvider.count_input_tokens

    def count_after_the_lease(self, request):
        with session_factory.begin() as session:
            session.get(RunCommand, job).lease_until = datetime.now(UTC) - timedelta(seconds=5)
        return count(self, request)

    monkeypatch.setattr(OpenAIAnalysisProvider, "count_input_tokens", count_after_the_lease)
    assert process_repository_candidate(session_factory, job, "worker", provider)
    with session_factory() as session:
        assert session.get(RunCommand, job).status == "DONE"
    assert calls == CALL


def test_generation_is_not_started_over_after_a_paid_reply(session_factory, github, proposal):
    approved(session_factory, proposal)
    calls = []
    rejected = {"edits": {"outside.py": NEW_CART}}
    provider = model(calls, rejected, {"edits": {"src/cart.py": NEW_CART}})

    def process(job):
        # The first reply is paid and rejected; GitHub then fails before its repair is sent.
        github.faults = [(DOWNLOAD, None), (DOWNLOAD, 502)]
        return process_repository_candidate(session_factory, job, "worker", provider)

    assert settle(session_factory, GENERATE_CANDIDATE, process) == (
        "FAILED",
        [],
        "candidate_generation_failed",
    )
    assert calls == CALL


@pytest.mark.parametrize("kind", [GENERATE_PLAN, GENERATE_CANDIDATE])
def test_a_model_call_with_an_unknown_outcome_is_never_repeated(
    session_factory, github, proposal, kind
):
    if kind == GENERATE_PLAN:
        analyzed(session_factory)
        analyze_fixture_run(session_factory, queue_plan=True)
        step = process_initial_plan
    else:
        approved(session_factory, proposal)
        step = process_repository_candidate
    calls = []
    provider = model(calls, None)

    def process(job, worker="worker"):
        return step(session_factory, job, worker, provider)

    lose_worker(session_factory, kind, process)
    github.faults = [(PERMISSION, 502)]
    status, _, _ = settle(session_factory, kind, process)
    assert status == "FAILED"
    assert calls == CALL


@pytest.fixture
def generated(session_factory, github, proposal, pinned_source, monkeypatch):
    """A saved candidate waiting for its checks, which pass and are counted."""
    source, base = pinned_source
    github.branches["main"] = base
    approved(session_factory, proposal, base_sha=base)
    provider = model([], {"edits": {"src/cart.py": NEW_CART}})
    job = claim_command(session_factory, "worker", workflow=WORKFLOW, kind=GENERATE_CANDIDATE)
    assert process_repository_candidate(session_factory, job, "worker", provider)
    checked = []

    def validate(workspace, owner):
        checked.append(owner.attempt)
        return [
            ValidationResult(
                check.check_id, check.paths, check.required, "PASSED", 0, 5, "", None, "fixture"
            )
            for check in candidate_checks(workspace.changes, workspace.validation_checks)
        ]

    monkeypatch.setattr(validation_worker, "validate_candidate", validate)
    return SimpleNamespace(source=source, base=base, checked=checked)


def validate_all(session_factory, generated, tmp_path, *, source):
    return settle(
        session_factory,
        VALIDATE_CANDIDATE,
        lambda job: validation_worker.process_candidate_validation(
            session_factory, job, "worker", source=source, artifacts=tmp_path
        ),
    )


@pytest.mark.parametrize(
    "answers,status,waits",
    [([502, LIMITED], "DONE", [15, 15]), ([502] * 3, "FAILED", [15, 15]), ([404], "FAILED", [])],
)
def test_checks_wait_for_the_pinned_source(
    session_factory, github, generated, tmp_path, answers, status, waits
):
    github.faults = [(f"/zipball/{generated.base}", answer) for answer in answers]
    assert validate_all(session_factory, generated, tmp_path, source=generated.source) == (
        status,
        waits,
        "candidate_validation_failed" if status == "FAILED" else None,
    )
    assert generated.checked == ([3] if status == "DONE" else [])


def test_a_failed_git_step_reuses_the_saved_checks(
    session_factory, generated, tmp_path, monkeypatch
):
    real_run = subprocess.run
    failures = [subprocess.TimeoutExpired("git", 60), OSError("No container")]

    def run(command, *args, **kwargs):
        if "cat-file" in command and failures:
            raise failures.pop()
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)
    assert validate_all(session_factory, generated, tmp_path, source=generated.source) == (
        "DONE",
        [15, 15],
        None,
    )
    assert generated.checked == [1]
    with session_factory() as session:
        assert session.scalar(select(RunPublicationTarget)) is not None


@pytest.mark.parametrize("answer,waits", [(502, [15, 15]), (403, [])])
def test_preparing_the_commit_retries_github_only_while_it_may_recover(
    session_factory, github, generated, tmp_path, monkeypatch, answer, waits
):
    save = validation_worker.save_validated_candidate

    def save_then_fail(*args):
        # Without a local clone, the commit's base is read from GitHub after the checks.
        github.faults = [(INSTALLATION, answer)] * 3
        return save(*args)

    monkeypatch.setattr(validation_worker, "save_validated_candidate", save_then_fail)
    assert validate_all(session_factory, generated, tmp_path, source=None) == (
        "FAILED",
        waits,
        "candidate_commit_preparation_failed",
    )
    assert generated.checked == [1]


def test_a_commit_that_is_too_large_in_git_stops_at_once(
    session_factory, generated, tmp_path, monkeypatch
):
    monkeypatch.setattr(commit, "MAX_BASE_BYTES", 100)  # Less than any fetch writes.
    monkeypatch.setattr(commit, "MAX_GIT_FILE_BYTES", 200)  # Linux stops the fetch itself.
    before = set(tmp_path.iterdir())
    assert validate_all(session_factory, generated, tmp_path, source=generated.source) == (
        "FAILED",
        [],
        "candidate_base_too_large",
    )
    with session_factory() as session:
        [summary] = list_runs(session, 123).runs
    assert "more than 50 MB in Git" in summary.stop_reason
    assert set(tmp_path.iterdir()) == before  # Nothing of the fetch stays.


REMOTE = "https://github.com/fixture/repo.git"
UNAVAILABLE = b"fatal: unable to access 'https://github.com/fixture/repo.git/': "


def git_answers(monkeypatch, *answers):
    """Git's next results on this host: an explanation fails it, None lets it finish."""
    replies = iter(answers)

    def run(command, **_):
        explanation = next(replies)
        if isinstance(explanation, Exception):
            raise explanation
        if explanation is not None:
            raise subprocess.CalledProcessError(128, command, stderr=explanation)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(commit, "subprocess", SimpleNamespace(**{**vars(subprocess), "run": run}))


@pytest.fixture
def approval(session_factory, github, proposal, monkeypatch):
    """An approved change; its push runs one Git command and then records the branch."""
    run = approved(session_factory, proposal)
    checks = json.dumps({"validation": []}).encode()
    text = {"pull_request_title": "Extract", "pull_request_body": "Cart"}
    target = json.dumps({"publication": text}).encode()
    target_sha = sha256(target).hexdigest()
    with session_factory.begin() as session:
        result = RunCandidateResult(
            run_id=run.id,
            revision=1,
            candidate_sha256="c" * 64,
            sha256=sha256(checks).hexdigest(),
            document=checks,
        )
        session.add(result)
        session.flush()
        session.add(RunPublicationTarget(result_id=result.id, sha256=target_sha, document=target))
        approve_publication_target(
            session, run.id, result_id=result.id, target_sha256=target_sha, actor_id=123
        )

    def push(session_factory, run_id, artifact, source=None):
        commit._git(artifact, "push", "--", REMOTE, https_auth=(REMOTE, "ghs_fixture"))
        github.branches["refactra/cart"] = COMMIT
        receipt = {
            "run_id": str(run_id),
            "target_sha256": target_sha,
            "commit_sha": COMMIT,
            "repository": "fixture/repo",
            "head_branch": "refactra/cart",
        }
        with session_factory.begin() as session:
            session.add(
                RunEvent(run_id=run_id, event_type=PUBLICATION_BRANCH_PUSHED, payload=receipt)
            )

    monkeypatch.setattr(draft, "push_approved_branch", push)
    monkeypatch.setattr(
        draft,
        "load_approved_target",
        lambda session, run_id: (
            session.get(Run, run_id),
            target_sha,
            COMMIT,
            "refactra/cart",
            session.scalar(select(RunCandidateResult)),
        ),
    )
    return run


def publish(session_factory, tmp_path):
    return settle(
        session_factory,
        PUBLISH_CANDIDATE,
        lambda job: draft.process_approved_publication(
            session_factory, job, "worker", artifacts=tmp_path
        ),
    )


def test_an_approved_change_outlasts_git_and_api_failures(
    session_factory, github, approval, tmp_path, monkeypatch
):
    no_host = UNAVAILABLE + b"Could not resolve host: github.com"
    git_answers(monkeypatch, no_host, UNAVAILABLE + b"The requested URL returned error: 503", None)
    github.faults = [(PULLS, 502), (PULLS, LIMITED)]
    assert publish(session_factory, tmp_path) == ("DONE", [5, 15, 45, 90], None)
    assert len(github.opened) == 1
    with session_factory() as session:
        opened = session.scalar(
            select(RunEvent.payload).where(RunEvent.event_type == PUBLICATION_PR_OPENED)
        )
    assert opened["pull_request_number"] == 18


@pytest.mark.parametrize(
    "push,pulls,waits,code",
    [
        ([subprocess.TimeoutExpired("git", 60)] * 5, [], [5, 15, 45, 90], "push_failed"),
        ([UNAVAILABLE + b"The requested URL returned error: 403"], [], [], "push_failed"),
        ([None], [500] * 5, [5, 15, 45, 90], "draft_failed"),
        ([None], [403] * 2, [5], "draft_failed"),
    ],
)
def test_publication_stops_after_five_tries_or_a_refusal(
    session_factory, github, approval, tmp_path, monkeypatch, push, pulls, waits, code
):
    # Every try is used for publishing; the worker never gives up on the command first.
    assert len(draft.PUBLICATION_RETRY_DELAYS) + 1 == MAX_COMMAND_ATTEMPTS
    git_answers(monkeypatch, *push)
    github.faults = [(PULLS, answer) for answer in pulls]
    assert publish(session_factory, tmp_path) == ("FAILED", waits, f"publication_{code}")
    assert github.opened == []


@pytest.mark.parametrize("refusals,status", [(1, "DONE"), (2, "FAILED")])
def test_github_refusing_a_draft_is_asked_once_more(
    session_factory, github, approval, tmp_path, monkeypatch, refusals, status
):
    # Just after the push GitHub may not know the branch everywhere yet.
    git_answers(monkeypatch, None)
    create, refused = github.pulls, []

    def pulls(request):
        if request.method == "POST" and len(refused) < refusals:
            refused.append(1)
            return httpx.Response(422, json={})
        return create(request)

    monkeypatch.setattr(github, "pulls", pulls)
    code = None if status == "DONE" else "publication_draft_failed"
    assert publish(session_factory, tmp_path) == (status, [5], code)
    assert len(refused) == refusals


def test_a_private_repository_without_drafts_says_so(
    session_factory, github, approval, tmp_path, monkeypatch
):
    # GitHub's answer in a private repository on its Free and Pro plans.
    git_answers(monkeypatch, None)
    refusal = {
        "message": "Validation Failed",
        "errors": [{"message": "Draft pull requests are not supported in this repository."}],
    }
    github.faults = [(PULLS, None), (PULLS, None)]
    answer = github.pulls
    monkeypatch.setattr(
        github,
        "pulls",
        lambda request: (
            httpx.Response(422, json=refusal) if request.method == "POST" else answer(request)
        ),
    )
    assert publish(session_factory, tmp_path) == ("FAILED", [], "publication_drafts_unsupported")
    with session_factory() as session:
        [summary] = list_runs(session, 123).runs
    assert "Team and Enterprise plans" in summary.stop_reason


def test_a_base_moved_after_the_push_says_so(
    session_factory, github, approval, tmp_path, monkeypatch
):
    git_answers(monkeypatch, None)
    github.branches["main"] = "f" * 40
    assert publish(session_factory, tmp_path) == ("FAILED", [], "publication_base_moved")
    assert github.opened == [] and ("POST", PULLS) not in github.requests


@pytest.mark.parametrize("answered", [True, False])
def test_a_draft_opened_while_the_base_moved_is_recorded(
    session_factory, github, approval, tmp_path, monkeypatch, answered
):
    git_answers(monkeypatch, None)
    create = github.pulls

    def pulls(request):
        if request.method == "GET":
            return create(request)
        github.branches["main"] = "f" * 40
        created = create(request)
        if not answered:
            raise httpx.ReadTimeout("The answer was lost", request=request)
        return created

    monkeypatch.setattr(github, "pulls", pulls)
    assert publish(session_factory, tmp_path) == ("DONE", [] if answered else [5], None)
    assert len(github.opened) == 1


@pytest.mark.parametrize(
    "explanation,temporary",
    [
        (UNAVAILABLE + b"Failed to connect to github.com port 443", True),
        (UNAVAILABLE + b"The requested URL returned error: 429", True),
        (b"error: RPC failed; curl 56 Recv failure: Connection was reset", True),
        (b"fatal: early EOF\nfatal: fetch-pack: invalid index-pack output", True),
        (b"! [remote rejected] b -> refactra/b (Internal Server Error)", True),
        (b"", True),
        (UNAVAILABLE + b"The requested URL returned error: 401", False),
        (b"remote: Repository not found.\nfatal: repository 'https://x/' not found", False),
        (b"fatal: Authentication failed for 'https://github.com/fixture/repo.git/'", False),
        (b"fatal: could not read Username for 'https://github.com': prompts disabled", False),
        (b"fatal: remote error: upload-pack: not our ref " + b"a" * 40, False),
        (b"! [rejected] b -> refactra/b (stale info)", False),
        (b"! [remote rejected] b -> refactra/b (protected branch hook declined)", False),
    ],
)
@pytest.mark.parametrize("isolation", ["", "docker"])
def test_only_a_refusal_from_git_is_final(tmp_path, monkeypatch, isolation, explanation, temporary):
    monkeypatch.setenv("REFACTRA_REPOSITORY_ISOLATION", isolation)
    repository = tmp_path / "repository.git"

    def run(command, **_):
        if command[:2] == ["docker", "run"]:
            (stderr,) = (part for part in command if part.endswith(".err"))
            (tmp_path / stderr.rpartition("/")[2]).write_bytes(explanation)
        elif command[0] == "git":
            raise subprocess.CalledProcessError(128, command, stderr=explanation)
        return subprocess.CompletedProcess(command, 0, b"128\n", b"")

    monkeypatch.setattr(commit, "subprocess", SimpleNamespace(**{**vars(subprocess), "run": run}))
    with pytest.raises(commit.CandidateCommitError, match="complete push") as error:
        commit._git(repository, "push", "--", REMOTE, https_auth=(REMOTE, "ghs_fixture"))
    assert error.value.temporary is temporary
    assert "github.com" not in str(error.value)


def test_a_container_that_cannot_start_is_temporary(tmp_path, monkeypatch):
    monkeypatch.setenv("REFACTRA_REPOSITORY_ISOLATION", "docker")

    def run(command, **_):
        if command[:2] == ["docker", "run"]:
            raise subprocess.CalledProcessError(125, command, stderr=b"docker: daemon error")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(commit, "subprocess", SimpleNamespace(**{**vars(subprocess), "run": run}))
    with pytest.raises(commit.CandidateCommitError) as error:
        commit._git(tmp_path / "repository.git", "cat-file", "-t", "a" * 40)
    assert error.value.temporary is True
