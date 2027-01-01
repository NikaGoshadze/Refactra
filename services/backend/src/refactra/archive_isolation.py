"""Unpack untrusted repository archives in a throwaway container instead of the worker process.

The worker downloads each run's archive from GitHub. Parsing a crafted archive is the riskiest
thing it does with untrusted input, so with REFACTRA_REPOSITORY_ISOLATION=docker the parsing runs
in the validation image with no network, a read-only filesystem, a non-root user, no
capabilities, tight memory, process and time limits, and gVisor when REFACTRA_VALIDATION_RUNTIME
is set. Production requires it (production.py). The container's output is untrusted too, so
every frame is checked again here against the same bounds.
"""

import os
import re
import struct
import subprocess
from uuid import uuid4

from refactra.diagnostics import workflow_log
from refactra.repository_snapshot import (
    MAX_ARCHIVE_BYTES,
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_SOURCE_BYTES,
    SourceFile,
    SourceTooLarge,
    _read_archive,
)

ISOLATION_ENV = "REFACTRA_REPOSITORY_ISOLATION"
TOO_LARGE = 3  # archive_reader's exit code for source beyond the size limits.
TIMEOUT_SECONDS = 60
REMOVE_SECONDS = 30
# Marks the Git and archive containers of one Refactra database, like the instance label of the
# check containers, so worker_leftovers never removes another installation's.
INSTANCE_LABEL = "org.refactra.instance"
# Frames hold every file plus its path and two 4-byte lengths, and an end marker.
MAX_OUTPUT_BYTES = MAX_SOURCE_BYTES + MAX_FILES * (8 + 4096) + 4
_UNSAFE_PATH = re.compile(r"[\x00-\x1f\x7f\\:]")


class ArchiveIsolationError(ValueError):
    """The isolated reader failed or returned something outside the bounds."""


def isolation_mode() -> str | None:
    value = os.getenv(ISOLATION_ENV, "").strip().lower()
    if value not in {"", "docker"}:
        raise ValueError(f"{ISOLATION_ENV} must be docker or empty.")
    return value or None


def remove_container(name: str) -> None:
    """Remove a container after use. A Docker that hangs or fails must not hold the worker; a
    container it leaves behind is removed when a worker next starts (worker_leftovers)."""
    try:
        subprocess.run(
            ["docker", "rm", "--force", name],
            capture_output=True,
            check=False,
            timeout=REMOVE_SECONDS,
        )
    except (OSError, subprocess.SubprocessError):
        workflow_log("container_cleanup_failed", warning=True, container=name)


def read_source_archive(data: bytes) -> tuple[SourceFile, ...]:
    """Unpack an archive, in a container when isolation is on, in-process otherwise."""
    if isolation_mode() != "docker":
        return _read_archive(data)
    if len(data) > MAX_ARCHIVE_BYTES:
        raise SourceTooLarge("Archive exceeds supported bounds.")
    return parse_frames(_run_isolated(data))


def _run_isolated(data: bytes) -> bytes:
    # Imported here: repository_validation's imports lead back to repository_snapshot.
    from refactra.repository_validation import (
        IMAGE,
        SECURITY_OPTIONS,
        USER,
        validation_instance,
        validation_runtime,
    )

    runtime = validation_runtime()
    name = f"refactra-archive-{uuid4().hex}"
    command = [
        "docker", "run", "--rm", "--interactive", "--name", name,
        *(("--runtime", runtime) if runtime else ()),
        "--network", "none", "--read-only", "--user", USER, "--cap-drop", "ALL",
        "--security-opt", SECURITY_OPTIONS[0], "--security-opt", SECURITY_OPTIONS[1],
        "--cpus", "1", "--memory", "512m", "--memory-swap", "512m", "--pids-limit", "64",
        "--log-driver", "none", "--label", "org.refactra.role=archive-reader",
        "--label", f"{INSTANCE_LABEL}={validation_instance()}",
        "--entrypoint", "/app/.venv/bin/python",
        IMAGE, "-I", "-m", "refactra.archive_reader",
    ]  # fmt: skip
    try:
        completed = subprocess.run(
            command, input=data, capture_output=True, timeout=TIMEOUT_SECONDS, check=False
        )
    except (OSError, subprocess.SubprocessError):
        raise ArchiveIsolationError("The isolated archive reader could not run.") from None
    finally:
        # A timed-out container keeps running unless removed; --rm handles the normal case.
        remove_container(name)
    if completed.returncode == TOO_LARGE:
        raise SourceTooLarge("The archive exceeds supported bounds.")
    if completed.returncode != 0 or len(completed.stdout) > MAX_OUTPUT_BYTES:
        raise ArchiveIsolationError("The archive was refused or could not be read safely.")
    return completed.stdout


def parse_frames(output: bytes) -> tuple[SourceFile, ...]:
    """Check the reader's frames against the same bounds as the in-process reader."""
    files, seen, offset, total = [], set(), 0, 0

    def take(size: int) -> bytes:
        nonlocal offset
        if offset + size > len(output):
            raise ArchiveIsolationError("The archive reader's output was cut short.")
        chunk = output[offset : offset + size]
        offset += size
        return chunk

    while True:
        (path_size,) = struct.unpack(">I", take(4))
        if path_size == 0:
            break
        if path_size > 4096:
            raise ArchiveIsolationError("An archive path is too long.")
        try:
            path = take(path_size).decode("utf-8")
        except UnicodeDecodeError:
            raise ArchiveIsolationError("An archive path is not valid text.") from None
        (content_size,) = struct.unpack(">I", take(4))
        if content_size > MAX_FILE_BYTES:
            raise ArchiveIsolationError("An archive file exceeds supported bounds.")
        content = take(content_size)
        parts = path.split("/")
        total += content_size
        if (
            any(part in {"", ".", ".."} for part in parts)
            or _UNSAFE_PATH.search(path)
            or path in seen
            or len(files) >= MAX_FILES
            or total > MAX_SOURCE_BYTES
        ):
            raise ArchiveIsolationError("The archive reader returned an unsafe file.")
        seen.add(path)
        files.append(SourceFile(path, content))
    if offset != len(output):
        raise ArchiveIsolationError("The archive reader returned trailing data.")
    return tuple(sorted(files, key=lambda source: source.path))
