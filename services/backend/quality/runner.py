"""Send quality tasks through the worker's own steps, with local sources in place of GitHub.

Only repository access and the download are replaced. Everything else, including the limits, the
prompts and the Docker checks, is the code of the checkout this runs in. Publishing is a separate
command that needs an owner's approval of the result, so no run can get there.
"""

import importlib.util
import json
import logging
import os
import subprocess
import tarfile
import tomllib
from collections import defaultdict
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from time import monotonic
from unittest.mock import patch
from uuid import UUID

import httpx
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from refactra import repository_plan_worker
from refactra.auth_sessions import GitHubIdentity
from refactra.candidate_validation_worker import process_candidate_validation
from refactra.github_app import InstallationToken
from refactra.models import ModelReservation, Run, RunCandidateResult, RunCommand, RunEvent
from refactra.refactoring_plan import (
    APPLY_PLAN_APPROVAL,
    PlanContent,
    approve_refactoring_plan,
    evaluate_plan_readiness,
    load_refactoring_plan,
)
from refactra.repository_analysis_worker import (
    GENERATE_CANDIDATE,
    GENERATE_PLAN,
    process_repository_analysis,
    process_repository_plan_approval,
)
from refactra.repository_candidate import (
    VALIDATE_CANDIDATE,
    VALIDATION_REPAIR_EVENT,
    process_repository_candidate,
)
from refactra.repository_plan_worker import process_initial_plan
from refactra.repository_revision import RepositoryRevision
from refactra.repository_runs import create_repository_run
from refactra.snapshot_preparation import (
    PREPARE_SNAPSHOT,
    enqueue_snapshot_preparation,
    process_snapshot_preparation,
)
from refactra.worker_health import fail_claimed_command

from . import graders

ROOT = Path(__file__).resolve().parent
WORKER = "quality"
LEASE = timedelta(seconds=60)


def load_tasks() -> dict[str, dict]:
    tasks = tomllib.loads((ROOT / "tasks.toml").read_text(encoding="utf-8"))["task"]
    return {task["id"]: task for task in tasks}


def git(*args: str, data: bytes | None = None) -> bytes:
    """Git without the user's settings, which could rewrite line endings, and without locks."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    env |= {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_OPTIONAL_LOCKS": "0"}
    command = ["git", "-c", "core.autocrlf=false", *args]
    return subprocess.run(command, input=data, capture_output=True, check=True, env=env).stdout


def read_tree(repository: Path, commit: str) -> dict[str, bytes]:
    """A commit's files. AI-Hub's history holds a real .env, which must never be read."""
    paths = (".", ":(exclude,glob)**/.env")
    archive = git("-C", str(repository), "archive", "--format=tar", commit, "--", *paths)
    with tarfile.open(fileobj=BytesIO(archive)) as tar:
        return {item.name: tar.extractfile(item).read() for item in tar if item.isfile()}


def read_source(task: dict, ai_hub: Path) -> dict[str, bytes]:
    if packages := task.get("packages"):  # Installed here, so their versions are in uv.lock.
        found = [Path(importlib.util.find_spec(name).origin) for name in packages]
        return {
            path.relative_to(found[0].parents[1]).as_posix(): path.read_bytes()
            for file in found
            for path in (file.parent.rglob("*.py") if file.name == "__init__.py" else [file])
        }
    files = read_tree(ai_hub, task["commit"])
    if git("-C", str(ai_hub), "ls-tree", "--name-only", task["commit"], "--", ".env"):
        files[".env"] = b""  # The model sees this name in production too, never the contents.
    return files


@dataclass(frozen=True)
class Source:
    """A task's files as the only commit of a repository of our own, and its GitHub archive."""

    repository_id: int
    repository: Path
    sha: str
    archive: bytes = field(repr=False)

    @classmethod
    def create(cls, repository_id: int, repository: Path, files: dict[str, bytes]) -> "Source":
        git("init", "--quiet", "--bare", str(repository))
        # A fixed author and date, so the same files always get the same commit SHA.
        stream = [
            b"commit refs/heads/main\ncommitter Quality <quality@localhost> 0 +0000\ndata 0\n"
        ]
        for path, data in sorted(files.items()):
            stream.append(b"M 100644 inline %s\ndata %d\n%s\n" % (path.encode(), len(data), data))
        git("-C", str(repository), "fast-import", "--quiet", data=b"".join(stream))
        sha = git("-C", str(repository), "rev-parse", "main").decode().strip()
        archive = git("-C", str(repository), "archive", "--format=zip", "--prefix=source/", sha)
        return cls(repository_id, repository, sha, archive)


class LocalGitHub:
    """Grants every run access and serves the local archives the way GitHub does."""

    def __init__(self, sources: list[Source]):
        self._archives = {str(source.repository_id): source.archive for source in sources}
        self.transport = httpx.MockTransport(self._serve)

    def _serve(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.github.com":
            repository_id = request.url.path.split("/")[2]
            address = f"https://codeload.github.com/{repository_id}"
            return httpx.Response(302, headers={"Location": address})
        archive = self._archives[request.url.path.strip("/")]
        return httpx.Response(200, stream=httpx.ByteStream(archive))

    def authorize(self, run: Run):
        """Stands in for run_access.authorize_run_repository."""
        expires = datetime.now(UTC) + timedelta(hours=1)
        return self, InstallationToken("local", run.github_repository_id, expires)


class RunLog(logging.Handler):
    """The workers' own log lines per run: they name reasons the saved events leave out."""

    def __init__(self):
        super().__init__()
        self.lines: dict[str, list[dict]] = defaultdict(list)

    def emit(self, record: logging.LogRecord) -> None:
        line = json.loads(record.getMessage())
        if "run_id" in line and line["event"] != "workflow_transition":
            line["warning"] = record.levelno >= logging.WARNING
            self.lines[line.pop("run_id")].append(line)


@dataclass(frozen=True)
class Job:
    task: dict
    label: str  # The round, or in a dry run the name of the prepared answer.
    provider: object


@dataclass
class Runner:
    session_factory: Callable
    sources: dict[str, Source]  # By task ID.
    work: Path  # Prepared commits, one folder per run.
    max_usd: Decimal
    github: LocalGitHub = field(init=False)
    log: RunLog = field(init=False, default_factory=RunLog)
    runs: list[UUID] = field(init=False, default_factory=list)

    def __post_init__(self):
        self.github = LocalGitHub(list(self.sources.values()))

    @contextmanager
    def active(self):
        """Use the local sources and collect the workers' log for as long as runs are going."""
        logger = logging.getLogger("refactra.workflow")
        level = logger.level
        logger.addHandler(self.log)
        logger.setLevel(logging.INFO)
        name = "authorize_run_repository"
        try:
            with patch.object(repository_plan_worker, name, self.github.authorize):
                yield self
        finally:
            logger.removeHandler(self.log)
            logger.setLevel(level)

    def spent(self) -> Decimal:
        """What the runs so far cost; an unfinished call counts with its reserved maximum."""
        return self._usage(self.runs)["cost_usd"]

    def run(self, job: Job) -> dict:
        """One task from request to graded result. Every way it can end is a record."""
        source = self.sources[job.task["id"]]
        record = {
            "task": job.task["id"],
            "label": job.label,
            "request": job.task["request"],
            "base_sha": source.sha,
            "outcome": "not started",
            "reason": None,
            "grades": {},
        }
        if self.spent() >= self.max_usd:
            return record | {"reason": f"The runs reached the limit of ${self.max_usd}."}
        try:
            run = self._create(job.task, source)
            started = monotonic()
            refusal = self._process(run, source, job.provider)
            seconds = round(monotonic() - started, 1)
            record |= self._collect(run, refusal)
            record["usage"] = self._usage([run.id]) | {"seconds": seconds}
            before, after = read_tree(source.repository, source.sha), None
            if record["outcome"] == "ready":
                artifact = self._artifact(run.id, record["revision"]) / "repository.git"
                after = read_tree(artifact, record["commit_sha"])
            record |= graders.grade(record, before, after, ROOT / "hidden")
        except Exception as error:
            # A fault in this tool or its setup must not lose the other tasks' results.
            record |= {"outcome": "tool error", "reason": f"{type(error).__name__}: {error}"}
        return record

    def _create(self, task: dict, source: Source) -> Run:
        revision = RepositoryRevision(
            source.repository_id, f"quality/{task['source']}", "main", "main", source.sha
        )
        with self.session_factory.begin() as session:
            run = create_repository_run(
                session,
                identity=GitHubIdentity(1, WORKER),
                installation_id=1,
                revision=revision,
                task_text=task["request"],
            )
            enqueue_snapshot_preparation(session, run.id)
        self.runs.append(run.id)
        return run

    def _claim(self, run_id: UUID) -> tuple[UUID, str] | None:
        """This run's next command. worker.claim_command takes the oldest command of any run,
        which would mix up the runs that go on side by side."""
        with self.session_factory.begin() as session:
            command = session.scalar(
                select(RunCommand)
                .where(RunCommand.run_id == run_id, RunCommand.status == "PENDING")
                .order_by(RunCommand.created_at, RunCommand.id)
                .limit(1)
            )
            if command is None:
                return None
            now = session.scalar(select(func.now()))
            command.status, command.claimed_by = "CLAIMED", WORKER
            command.lease_until = now + LEASE
            command.attempts += 1
            return command.id, command.kind

    def _process(self, run: Run, source: Source, provider) -> str | None:
        """Do what the worker does for each queued command; return why a plan was not approved."""
        local = {"authorize": self.github.authorize}
        steps = {
            PREPARE_SNAPSHOT: lambda *args: process_snapshot_preparation(*args, **local),
            "START": lambda *args: process_repository_analysis(
                *args, provider, queue_plan=True, **local
            ),
            GENERATE_PLAN: lambda *args: process_initial_plan(*args, provider),
            APPLY_PLAN_APPROVAL: process_repository_plan_approval,
            GENERATE_CANDIDATE: lambda *args: process_repository_candidate(*args, provider),
            VALIDATE_CANDIDATE: lambda *args: process_candidate_validation(
                *args, source=source.repository, artifacts=self.work
            ),
        }

        def work():
            while claimed := self._claim(run.id):
                command_id, kind = claimed
                try:
                    steps[kind](self.session_factory, command_id, WORKER)
                except SQLAlchemyError:
                    raise
                except Exception as error:  # As in the worker, this fails only the command.
                    fail_claimed_command(
                        self.session_factory, command_id, WORKER, type(error).__name__
                    )

        work()
        refusal = self._approve(run)
        work()
        return refusal

    def _approve(self, run: Run) -> str | None:
        """Approve the plan as its owner would, or say what stands in the way."""
        with self.session_factory.begin() as session:
            plan = load_refactoring_plan(session, run.id)
            if plan is None:
                return None  # The run stopped earlier; its events say why.
            content = PlanContent.model_validate_json(plan.document)
            readiness = evaluate_plan_readiness(content)
            if readiness.outcome != "ready":
                reasons = [*content.blocking_questions, *readiness.scope_errors]
                return f"plan {readiness.outcome}: {' '.join(reasons or [content.summary])}"
            approve_refactoring_plan(
                session,
                run.id,
                plan_id=plan.id,
                revision=plan.revision,
                sha256=plan.sha256,
                actor_id=run.requested_by,
            )
            return None

    def _artifact(self, run_id: UUID, revision: int) -> Path:
        return self.work / f"{run_id}-r{revision}"

    def _collect(self, run: Run, refusal: str | None) -> dict:
        """What the run left behind. Anything an older checkout does not save stays None."""
        with self.session_factory() as session:
            events = session.execute(
                select(RunEvent.event_type, RunEvent.payload)
                .where(RunEvent.run_id == run.id)
                .order_by(RunEvent.id)
            ).all()
            plan = load_refactoring_plan(session, run.id)
            plan = json.loads(plan.document) if plan else None
            result = session.execute(
                select(RunCandidateResult.revision, RunCandidateResult.document)
                .where(RunCandidateResult.run_id == run.id)
                .order_by(RunCandidateResult.revision.desc())
                .limit(1)
            ).first()
        saved = json.loads(result.document) if result else {}
        ready = any(kind == "CANDIDATE_REVIEW_READY" for kind, _ in events)
        receipt = {}
        if ready:
            file = self._artifact(run.id, result.revision) / "receipt.json"
            receipt = json.loads(file.read_text(encoding="utf-8"))
        log = self.log.lines.pop(str(run.id), [])
        codes = [
            " ".join(str(payload[key]) for key in ("code", "rejection", "detail") if key in payload)
            for kind, payload in events
            if kind.endswith(("_FAILED", "_STOPPED")) and payload.get("code") != "analysis_ready"
        ]
        causes = [
            line["reason"]
            for line in log
            if line.get("reason") and (line["warning"] or line["event"].endswith("_rejected"))
        ]
        return {
            "run_id": str(run.id),
            "outcome": "ready" if ready else "stopped",
            "reason": None if ready else refusal or "; ".join(dict.fromkeys(codes + causes)),
            "plan": plan,
            "revision": result.revision if result else None,
            "commit_sha": receipt.get("commit_sha"),
            "diff": saved.get("diff"),
            "checks": saved.get("validation", []),
            "review": saved.get("review", {}),
            "repair": next((p["detail"] for k, p in events if k == VALIDATION_REPAIR_EVENT), None),
            "publication": saved.get("candidate", {}).get("publication"),
            "pull_request": receipt.get("publication"),
            "log": log,
        }

    def _usage(self, run_ids: list[UUID]) -> dict:
        def total(actual, reserved):
            return func.coalesce(func.sum(func.coalesce(actual, reserved)), 0)

        row = ModelReservation
        with self.session_factory() as session:
            calls, tokens_in, tokens_out, cost = session.execute(
                select(
                    func.count(row.id),
                    total(row.actual_input_tokens, row.input_tokens),
                    total(row.actual_output_tokens, row.output_tokens),
                    total(row.actual_cost_usd, row.maximum_cost_usd),
                ).where(row.run_id.in_(run_ids))
            ).one()
        return {
            "calls": calls,
            "input_tokens": int(tokens_in),
            "output_tokens": int(tokens_out),
            "cost_usd": Decimal(cost),
        }
