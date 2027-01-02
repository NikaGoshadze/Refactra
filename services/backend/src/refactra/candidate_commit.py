"""Prepare a local Git commit from a saved, validated candidate revision."""

import argparse
import json
import logging
import os
import re
import subprocess
from base64 import b64encode
from functools import partial
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from refactra import publication_text
from refactra.archive_isolation import INSTANCE_LABEL, isolation_mode, remove_container
from refactra.candidate_patch import MAX_EDIT_FILE_BYTES, CandidatePatch, apply_candidate_patch
from refactra.config import Settings
from refactra.db import make_engine, sessions
from refactra.environment_template import append_template_entries
from refactra.models import Run, RunCandidateResult
from refactra.publication_target import (
    MAX_TARGET_BYTES,
    PublicationTargetError,
    save_publication_target,
    target_document,
)
from refactra.refactoring_plan import PlanContent, load_approved_plan, plan_edit_kind
from refactra.repository_snapshot import SourceFile, SourceSnapshot
from refactra.repository_workspace import (
    ApprovedWorkspace,
    WorkspacePreparationError,
    _workspace_files,
)

try:
    import resource
except ImportError:  # Windows has no file size limit; _require_small_base still applies there.
    resource = None

# The most the pinned commit may take in Git. Its source is at most 10 MB zipped, and a pack is
# about as small, but `export-ignore` in .gitattributes keeps files out of GitHub's zip that a
# fetch still downloads. Five times the zip limit leaves room for honest uses of that.
MAX_BASE_BYTES = 50 * 1024 * 1024
# The system stops Git at this size for any one file, and a fetch writes one file (see _git). The
# room above MAX_BASE_BYTES is for the approved changes, which are fetched together with the base.
MAX_GIT_FILE_BYTES = 64 * 1024 * 1024


class CandidateCommitError(ValueError):
    """An operator-safe reason the local commit could not be prepared."""

    def __init__(self, message: str, *, temporary: bool = False):
        super().__init__(message)
        self.temporary = temporary  # See github_app.is_temporary.


class BaseTooLarge(CandidateCommitError):
    """The pinned commit takes more space in Git than Refactra allows. Retrying cannot help."""


def _require_small_base(repository: Path) -> None:
    """Check what a fetch wrote, finished or not. This does not rely on the system having stopped
    Git: a container runtime could ignore the file size limit."""
    size = sum(file.stat().st_size for file in repository.rglob("*") if file.is_file())
    if size >= MAX_BASE_BYTES:
        raise BaseTooLarge(
            f"The pinned commit takes more than {MAX_BASE_BYTES // 1024**2} MB in Git."
        )


def _github_remote(run: Run) -> tuple[str, str]:
    """The run repository's HTTPS remote and a read token, after rechecking the run's access."""
    # Imported here: run access depends on modules that import this one.
    from refactra.github_app import GitHubAppError, is_temporary
    from refactra.repository_revision import resolve_revision
    from refactra.run_access import authorize_run_repository

    try:
        app, reader = authorize_run_repository(run)
        # The canonical name from GitHub; Git requests here never follow redirects.
        full_name = resolve_revision(reader, transport=app.transport).full_name
    except (GitHubAppError, OSError, ValueError) as error:
        raise CandidateCommitError(
            "GitHub did not allow reading the pinned revision.", temporary=is_temporary(error)
        ) from error
    return f"https://github.com/{full_name}.git", reader.value


BOT_ID_ENV = "REFACTRA_GITHUB_BOT_USER_ID"
SLUG_ENV = "REFACTRA_GITHUB_APP_SLUG"
_SLUG = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,98}[a-z0-9])?")


def commit_identity() -> tuple[str, str]:
    """Who authors and commits Refactra's changes. With the App's slug and its bot account's
    user ID, that is the bot (`<id>+<slug>[bot]@users.noreply.github.com`), so GitHub links the
    commits to the App instead of an unknown address. Every worker must use the same identity:
    a rebuilt commit has to reproduce the reviewed SHA."""
    slug = os.getenv(SLUG_ENV, "").strip()
    bot_id = os.getenv(BOT_ID_ENV, "").strip()
    if not bot_id:
        return "Refactra", "refactra@localhost"
    if not re.fullmatch(r"[1-9][0-9]{0,19}", bot_id) or not _SLUG.fullmatch(slug):
        raise ValueError(
            f"{BOT_ID_ENV} must be the bot account's numeric user ID, with {SLUG_ENV} set."
        )
    return f"{slug}[bot]", f"{bot_id}+{slug}[bot]@users.noreply.github.com"


# Git's words for a refusal: no access, nothing at that address, or a branch GitHub keeps as is.
_GIT_REFUSED = re.compile(
    rb"(?i)returned error: (?!408|429)4\d\d|authentication failed|could not read username"
    rb"|repository .*not found|not our ref|\[(?:remote )?rejected\](?!.*internal server error)"
)


def _git_failure(command: str, error: Exception) -> CandidateCommitError:
    """Only a refusal is final. Anything else is a lost connection, a server error at GitHub or a
    container that did not run: local commands read only files that Refactra wrote itself."""
    return CandidateCommitError(
        f"Git could not complete {command} for the saved candidate.",
        temporary=_GIT_REFUSED.search(getattr(error, "stderr", None) or b"") is None,
    )


def _git(
    repository: Path,
    *args: str,
    data: bytes | None = None,
    date: str = "",
    https_auth: tuple[str, str] | None = None,
) -> bytes:
    env = {
        key: value for key, value in os.environ.items() if not key.startswith(("GIT_", "REFACTRA_"))
    }
    env.update(
        GIT_ALLOW_PROTOCOL="file",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_LITERAL_PATHSPECS="1",
        GIT_NO_REPLACE_OBJECTS="1",
        GIT_TERMINAL_PROMPT="0",
        # Keep a fetch as the one pack that arrives. Unpacked, a few small deltas could become many
        # full-size files, each below the file size limit.
        GIT_CONFIG_COUNT="1",
        GIT_CONFIG_KEY_0="fetch.unpackLimit",
        GIT_CONFIG_VALUE_0="1",
    )
    if date:
        name, email = commit_identity()
        env.update(
            GIT_AUTHOR_NAME=name,
            GIT_AUTHOR_EMAIL=email,
            GIT_COMMITTER_NAME=name,
            GIT_COMMITTER_EMAIL=email,
            GIT_AUTHOR_DATE=date,
            GIT_COMMITTER_DATE=date,
        )
    if https_auth:
        remote, token = https_auth
        credential = b64encode(f"x-access-token:{token}".encode()).decode()
        env.update(
            GIT_ALLOW_PROTOCOL="https",
            GIT_CONFIG_COUNT="3",
            GIT_CONFIG_KEY_1=f"http.{remote}.extraHeader",
            GIT_CONFIG_VALUE_1=f"Authorization: Basic {credential}",
            GIT_CONFIG_KEY_2="http.followRedirects",
            GIT_CONFIG_VALUE_2="false",
        )
    if isolation_mode() == "docker":
        return _git_in_container(repository, args, env, data, network=https_auth is not None)
    limit = (MAX_GIT_FILE_BYTES, MAX_GIT_FILE_BYTES)
    try:
        return subprocess.run(
            ["git", f"--git-dir={repository}", *args],
            input=data if data is not None else b"",
            capture_output=True,
            check=True,
            timeout=60,
            env=env,
            preexec_fn=resource and partial(resource.setrlimit, resource.RLIMIT_FSIZE, limit),
        ).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise _git_failure(args[0], error) from None


def _git_in_container(
    repository: Path, args: tuple[str, ...], env: dict[str, str], data, *, network: bool
) -> bytes:
    """Run one Git command detached in a sandbox container, exchanging data through files.

    Git reads its input from a file and writes its output to another, both in the mounted
    repository folder, and `docker wait` gives the exit status. No attach stream is involved: a
    very short-lived container under gVisor could otherwise exit before the client had read its
    output, leaving an empty result.
    """
    token = uuid4().hex
    name = f"refactra-git-{token}"
    stdin_file = repository.parent / f".refactra-git-{token}.in"
    stdout_file = repository.parent / f".refactra-git-{token}.out"
    stderr_file = repository.parent / f".refactra-git-{token}.err"
    stdin_file.write_bytes(data if data is not None else b"")
    command = _git_container_command(
        repository,
        args,
        env,
        network,
        name=name,
        stdin=stdin_file.name,
        stdout=stdout_file.name,
        stderr=stderr_file.name,
    )
    try:
        subprocess.run(command, capture_output=True, check=True, timeout=30, env=env)
        status = subprocess.run(
            ["docker", "wait", name], capture_output=True, check=True, timeout=60, env=env
        ).stdout.strip()
        if status != b"0":
            _log_git_failure(args[0], status, stderr_file)
            raise subprocess.CalledProcessError(
                int(status or b"1"), command, stderr=stderr_file.read_bytes()
            )
        return stdout_file.read_bytes()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise _git_failure(args[0], error) from None
    finally:
        # Always removed: after a timeout the container would otherwise keep running.
        remove_container(name)
        for path in (stdin_file, stdout_file, stderr_file):
            path.unlink(missing_ok=True)


logger = logging.getLogger("refactra.worker")
# "Authorization: Basic <value>" loses the scheme and the value; a bare scheme loses its value.
_CREDENTIAL = re.compile(
    r"(?i)(authorization:?|bearer|basic|x-access-token:?)(?:\s+(?:basic|bearer|token)\b)?\s*\S+"
)


def _log_git_failure(command: str, status: bytes, stderr_file: Path) -> None:
    """Keep the end of Git's own explanation in the worker log (never shown to users), so a rare
    failure can be diagnosed. Control characters are removed and the text is cut short."""
    try:
        tail = stderr_file.read_bytes()[-600:].decode("utf-8", "replace")
    except OSError:
        tail = ""
    tail = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", tail).split())
    # Git never prints the token header it is given, but a credential must not reach a log anyway.
    tail = _CREDENTIAL.sub(r"\1 [redacted]", tail)
    logger.warning(
        "Containerised git %s exited with %s: %s",
        command,
        status.decode("ascii", "replace")[:8] or "?",
        tail or "(no output)",
    )


_GIT_CONFIG = "/etc/refactra-gitconfig"


def _safe_directory_config() -> Path:
    """A global Git config for the container that trusts its mounted repositories."""
    path = Path(gettempdir()) / "refactra-git-safe-directory.config"
    content = b"[safe]\n\tdirectory = *\n"
    if not path.is_file() or path.read_bytes() != content:
        path.write_bytes(content)
    return path.resolve()


def _git_container_command(
    repository: Path,
    args: tuple[str, ...],
    env: dict[str, str],
    network: bool,
    *,
    name: str,
    stdin: str,
    stdout: str,
    stderr: str,
) -> list[str]:
    """Run Git in a throwaway container of the validation image instead of the worker process.

    Fetching parses the repository's objects from GitHub, so with REFACTRA_REPOSITORY_ISOLATION
    Git runs with a read-only root, no capabilities, tight limits and gVisor when configured.
    The repository's folder is mounted read-write and any local repository argument read-only,
    at container paths. Only fetching from and pushing to GitHub get a network. The GIT_*
    settings, including the GitHub token header, pass by name, so no value appears in a process
    list. Git runs as the worker's own user, so the worker can still clean up what it writes.
    """
    # Imported here: repository_validation's imports lead back to this module.
    from refactra.repository_validation import (
        IMAGE,
        SECURITY_OPTIONS,
        validation_instance,
        validation_runtime,
    )

    runtime = validation_runtime()
    mounts = [f"type=bind,source={repository.parent.resolve()},target=/git/repository"]
    container_args = []
    for argument in args:
        path = Path(argument)
        if path.is_absolute() and path.is_dir():
            target = f"/git/source{len(mounts)}"
            mounts.append(f"type=bind,source={path.resolve()},target={target},readonly")
            argument = target
        container_args.append(argument)
    user = f"{os.getuid()}:{os.getgid()}" if hasattr(os, "getuid") else "10001:10001"
    # Mounted folders can appear owned by another user (Docker Desktop), which Git refuses as
    # "dubious ownership"; inside this single-purpose container that check protects nothing.
    # It must come from a global config file: Git clears config variables for the upload-pack
    # helper that serves a local fetch.
    mounts.append(f"type=bind,source={_safe_directory_config()},target={_GIT_CONFIG},readonly")
    env["GIT_CONFIG_GLOBAL"] = _GIT_CONFIG
    names = sorted(key for key in env if key.startswith("GIT_"))
    # sh redirects the input, output and error files (in the mounted folder) around Git, then
    # execs it.
    script = 'i=$1; o=$2; e=$3; shift 3; exec git "$@" < "$i" > "$o" 2> "$e"'
    redirect = (
        "-c", script, "sh",
        f"/git/repository/{stdin}", f"/git/repository/{stdout}", f"/git/repository/{stderr}",
    )  # fmt: skip
    return [
        "docker", "run", "--detach", "--name", name,
        *(("--runtime", runtime) if runtime else ()),
        "--network", "bridge" if network else "none",
        "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m", "--user", user,
        "--cap-drop", "ALL",
        "--security-opt", SECURITY_OPTIONS[0], "--security-opt", SECURITY_OPTIONS[1],
        "--cpus", "1", "--memory", "512m", "--memory-swap", "512m", "--pids-limit", "128",
        "--ulimit", f"fsize={MAX_GIT_FILE_BYTES}",
        "--log-driver", "none", "--label", "org.refactra.role=git",
        "--label", f"{INSTANCE_LABEL}={validation_instance()}",
        *(argument for mount in mounts for argument in ("--mount", mount)),
        "--env", "HOME=/tmp", *(argument for key in names for argument in ("--env", key)),
        "--entrypoint", "/bin/sh", IMAGE, *redirect,
        f"--git-dir=/git/repository/{repository.name}", *container_args,
    ]  # fmt: skip


def _add_publication(receipt: dict, run_id: UUID, revision: int, text, saved: dict) -> None:
    """Make the pull request text part of the target, so the owner approves the exact words.

    A long summary is shortened until the target can be saved. The facts Refactra writes below
    it stay whole.
    """
    checks = publication_text.check_notes(saved["validation"], saved.get("review"))
    text_changes = publication_text.text_change_notes(saved.get("review"))
    while True:
        pull_request = publication_text.pull_request_text(
            text,
            commit=receipt["commit_sha"],
            base_sha=receipt["destination"]["base_sha"],
            checks=checks,
            text_changes=text_changes,
        )
        receipt["publication"] = {
            "commit_message": publication_text.commit_message(run_id, revision, text),
            "pull_request_title": pull_request["title"],
            "pull_request_body": pull_request["body"],
        }
        excess = len(target_document(receipt)) - MAX_TARGET_BYTES
        if excess <= 0 or not text.pr_summary:
            return
        text = publication_text.shorter_summary(text, excess)


def prepare_candidate_commit(
    session_factory,
    run_id: UUID,
    revision: int,
    source: Path | None,
    output: Path,
    *,
    save_target=False,
) -> dict:
    """Build the commit from a saved candidate. The pinned base commit comes from `source`, a
    trusted local clone, or, when it is None, from GitHub with a short-lived read token for the
    run's repository, so any installed repository works without a clone on the worker."""
    with session_factory() as session:
        run = session.get(Run, run_id)
        result = session.scalar(
            select(RunCandidateResult).where(
                RunCandidateResult.run_id == run_id, RunCandidateResult.revision == revision
            )
        )
        if run is None or result is None:
            raise CandidateCommitError("Saved candidate revision not found.")
        plan = load_approved_plan(session, run)
        content = PlanContent.model_validate_json(plan.document)
        saved = json.loads(result.document)
        plan_ref = {"id": str(plan.id), "revision": plan.revision, "sha256": plan.sha256}
        if (
            saved["approved_plan"] != plan_ref
            or saved["repository"] != content.repository.model_dump()
        ):
            raise CandidateCommitError(
                "The saved result does not match the approved plan and base."
            )
        candidate = CandidatePatch.model_validate(saved["candidate"])
        if (candidate.base_sha, candidate.plan_sha256) != (
            content.repository.base_sha,
            plan.sha256,
        ):
            raise CandidateCommitError("The candidate does not match the approved commit and plan.")
        text = candidate.publication
        head_branch = publication_text.head_branch(run_id, revision, text)
        diff_sha = saved["diff_sha256"]
        receipt = {
            "run_id": str(run_id),
            "result_id": str(result.id),
            "result_revision": result.revision,
            "result_sha256": result.sha256,
            "diff_sha256": diff_sha,
            "approved_plan": plan_ref,
            "destination": {
                **content.repository.model_dump(),
                "head_branch": head_branch,
            },
        }
        date = f"@{int(result.created_at.timestamp())} +0000"
        run_snapshot = run
        session.expunge(run)

    if source is not None:
        source = source.resolve(strict=True)
    reuse_output = save_target and output.is_dir()
    if (
        (source is not None and not source.is_dir())
        or not output.parent.is_dir()
        or (output.exists() and not reuse_output)
        or output.is_symlink()
        or (source is not None and output.resolve().is_relative_to(source))
    ):
        raise CandidateCommitError("Provide a local Git repository and a new output directory.")
    remote = None if source is not None else _github_remote(run_snapshot)
    base = content.repository.base_sha
    with TemporaryDirectory(prefix="refactra-commit-", dir=output.parent) as temporary:
        staging = Path(temporary) / "artifact"
        staging.mkdir()
        git = partial(_git, staging / "repository.git")
        git("init", "--bare", "--template=", "--object-format=sha1")
        fetch = (
            "fetch",
            "--depth=1",
            "--no-write-fetch-head",
            "--no-tags",
            "--no-recurse-submodules",
        )
        try:
            if remote is None:
                git(*fetch, "--", str(source), base)
            else:
                url, token = remote
                git(*fetch, "--", url, base, https_auth=(url, token))
        finally:  # A fetch that was stopped fails with an unclear error of its own.
            _require_small_base(staging / "repository.git")
        if git("cat-file", "-t", base).strip() != b"commit":
            raise CandidateCommitError("The pinned revision is not a Git commit.")

        workspace = ApprovedWorkspace(
            Path(temporary) / "source",
            base,
            plan_ref["revision"],
            plan_ref["sha256"],
            0,
            tuple(content.changes),
            tuple(content.validation_checks),
        )
        modes = {}
        base_objects = {}
        source_files = []
        template_blobs = {}
        for edit in candidate.edits:
            entry = git("ls-tree", "-z", base, "--", edit.path)
            if not entry:
                modes[edit.path] = b"100644"
                continue
            mode, kind, oid = entry.split(b"\t", 1)[0].split()
            if kind != b"blob" or mode not in {b"100644", b"100755"}:
                raise CandidateCommitError("The pinned Git tree has a non-regular candidate path.")
            kind = plan_edit_kind(edit.path, edit.action)
            redact = kind == "env_delete"
            if not redact and int(git("cat-file", "-s", oid.decode())) > MAX_EDIT_FILE_BYTES:
                raise CandidateCommitError("A candidate path exceeds the source file size limit.")
            modes[edit.path] = mode
            base_objects[edit.path] = oid
            data = b"" if redact else git("cat-file", "blob", oid.decode())
            if kind == "env_template" and edit.action == "MODIFY":
                template_blobs[edit.path] = data
            source_files.append(SourceFile(edit.path, data))
        snapshot = SourceSnapshot(content.repository.repository_id, base, tuple(source_files))
        workspace.root.mkdir()
        for path, data in _workspace_files(snapshot, content).items():
            file = workspace.root / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(data)

        diff = apply_candidate_patch(workspace, candidate)
        if diff != saved["diff"].encode() or sha256(diff).hexdigest() != diff_sha:
            raise CandidateCommitError(
                "The Git base and candidate do not reproduce the reviewed diff."
            )

        git("read-tree", base)
        records = []
        changed_paths = set()
        for edit in candidate.edits:
            if edit.action == "DELETE":
                mode, oid = b"0", b"0" * 40
            else:
                mode = modes[edit.path]
                data = (workspace.root / edit.path).read_bytes()
                if edit.path in template_blobs:
                    data = append_template_entries(
                        template_blobs[edit.path], (edit.content or "").encode()
                    )
                oid = git("hash-object", "-w", "--stdin", data=data)
                oid = oid.strip()
                if oid == base_objects.get(edit.path):
                    continue
            changed_paths.add(edit.path.encode())
            records.append(mode + b" " + oid + b"\t" + edit.path.encode() + b"\0")
        git("update-index", "-z", "--index-info", data=b"".join(records))
        tree = git("write-tree").strip().decode()
        paths = git("diff-tree", "-r", "--no-renames", "--name-only", "-z", base, tree)
        if set(paths.split(b"\0")[:-1]) != changed_paths:
            raise CandidateCommitError(
                "Staging changed files outside the validated candidate scope."
            )
        commit = git(
            "commit-tree",
            tree,
            "-p",
            base,
            "-m",
            publication_text.commit_message(run_id, revision, text),
            date=date,
        )
        receipt["commit_sha"] = commit.strip().decode()
        if text is not None:
            _add_publication(receipt, run_id, revision, text, saved)
        head_ref = f"refs/heads/{head_branch}"
        receipt_text = json.dumps(receipt, indent=2) + "\n"
        if reuse_output:
            existing_receipt = (output / "receipt.json").read_text(encoding="utf-8")
            existing_commit = (
                _git(output / "repository.git", "rev-parse", "--verify", f"{head_ref}^{{commit}}")
                .strip()
                .decode()
            )
            if existing_receipt != receipt_text or existing_commit != receipt["commit_sha"]:
                raise CandidateCommitError("Existing artifact does not match the prepared commit.")
        else:
            git("update-ref", head_ref, receipt["commit_sha"])
            (staging / "receipt.json").write_text(receipt_text, encoding="utf-8")
            staging.rename(output)

    if save_target:
        with session_factory.begin() as session:
            target_sha = save_publication_target(session, receipt)
        receipt["publication_target_sha256"] = target_sha
    return receipt


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id", type=UUID)
    parser.add_argument("revision", type=int)
    parser.add_argument("--source", type=Path, required=True, help="Local Git clone of the target.")
    parser.add_argument(
        "--output", type=Path, required=True, help="Directory for the prepared commit artifact."
    )
    parser.add_argument(
        "--save-target", action="store_true", help="Record the verified publication target."
    )
    args = parser.parse_args()
    engine = make_engine(Settings.from_env().database_url)
    try:
        receipt = prepare_candidate_commit(
            sessions(engine),
            args.run_id,
            args.revision,
            args.source,
            args.output,
            save_target=args.save_target,
        )
        print(json.dumps(receipt))
    except (CandidateCommitError, PublicationTargetError, WorkspacePreparationError) as error:
        raise SystemExit(str(error)) from None
    except (OSError, SQLAlchemyError, KeyError, TypeError, ValueError):
        raise SystemExit(
            "Commit preparation stopped. Check the saved revision and local setup."
        ) from None
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
