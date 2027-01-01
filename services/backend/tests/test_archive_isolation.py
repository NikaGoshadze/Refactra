import os
import struct
import subprocess
from io import BytesIO

import pytest

import refactra.archive_isolation as isolation
from refactra.archive_reader import write_frames
from refactra.repository_snapshot import MAX_FILE_BYTES, MAX_FILES, SourceFile

from .test_repository_snapshot import zip_bytes

ARCHIVE = zip_bytes(
    [("repo-abc/src/cart.py", b"def cart(): pass\n"), ("repo-abc/README.md", b"# Cart\n")]
)
EXPECTED = (SourceFile("README.md", b"# Cart\n"), SourceFile("src/cart.py", b"def cart(): pass\n"))


def frames(files):
    output = BytesIO()
    write_frames(files, output)
    return output.getvalue()


def frame(path: bytes, content: bytes) -> bytes:
    return struct.pack(">I", len(path)) + path + struct.pack(">I", len(content)) + content


def test_without_isolation_the_archive_is_read_in_process(monkeypatch):
    monkeypatch.delenv(isolation.ISOLATION_ENV, raising=False)
    monkeypatch.setattr(isolation, "_run_isolated", lambda data: pytest.fail("no container"))
    assert isolation.read_source_archive(ARCHIVE) == EXPECTED


def test_the_container_is_locked_down_and_its_frames_are_used(monkeypatch):
    monkeypatch.setenv(isolation.ISOLATION_ENV, "docker")
    monkeypatch.setenv("REFACTRA_VALIDATION_RUNTIME", "runsc")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if command[:2] == ["docker", "run"]:
            assert kwargs["input"] == ARCHIVE and kwargs["timeout"] == isolation.TIMEOUT_SECONDS
            return subprocess.CompletedProcess(command, 0, frames(EXPECTED), b"")
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(isolation.subprocess, "run", run)
    assert isolation.read_source_archive(ARCHIVE) == EXPECTED
    command = " ".join(calls[0])
    for flag in (
        "--network none", "--read-only", "--user 10001:10001", "--cap-drop ALL",
        "--security-opt no-new-privileges", "--memory 512m", "--pids-limit 64",
        "--runtime runsc", "-I -m refactra.archive_reader",
    ):  # fmt: skip
        assert flag in command, flag
    # The container is removed even when docker run already did it.
    assert calls[1][:3] == ["docker", "rm", "--force"]


def test_a_docker_that_hangs_on_removal_does_not_hold_the_worker(monkeypatch, caplog):
    monkeypatch.setenv(isolation.ISOLATION_ENV, "docker")

    def run(command, **kwargs):
        if command[:2] == ["docker", "rm"]:
            assert kwargs["timeout"] == isolation.REMOVE_SECONDS
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return subprocess.CompletedProcess(command, 0, frames(EXPECTED), b"")

    monkeypatch.setattr(isolation.subprocess, "run", run)
    assert isolation.read_source_archive(ARCHIVE) == EXPECTED
    assert "container_cleanup_failed" in caplog.text


@pytest.mark.parametrize(
    "result",
    [
        subprocess.CompletedProcess([], 2, b"", b"bad archive"),
        subprocess.TimeoutExpired(["docker"], 60),
        OSError("docker missing"),
    ],
)
def test_a_failed_reader_never_yields_files(monkeypatch, result):
    monkeypatch.setenv(isolation.ISOLATION_ENV, "docker")
    removed = []

    def run(command, **kwargs):
        if command[:2] == ["docker", "rm"]:
            removed.append(command)
            return subprocess.CompletedProcess(command, 0, b"", b"")
        if isinstance(result, BaseException):
            raise result
        return result

    monkeypatch.setattr(isolation.subprocess, "run", run)
    with pytest.raises(isolation.ArchiveIsolationError):
        isolation.read_source_archive(ARCHIVE)
    assert removed, "the container must be removed even after a failure"


def test_a_reader_that_finds_the_source_too_large_says_so(monkeypatch):
    monkeypatch.setenv(isolation.ISOLATION_ENV, "docker")
    monkeypatch.setattr(
        isolation.subprocess,
        "run",
        lambda command, **_: subprocess.CompletedProcess(command, isolation.TOO_LARGE, b"", b""),
    )
    with pytest.raises(isolation.SourceTooLarge):
        isolation.read_source_archive(ARCHIVE)


@pytest.mark.parametrize(
    "output",
    [
        frame(b"../escape.py", b"x") + struct.pack(">I", 0),
        frame(b"src/\x07bell.py", b"x") + struct.pack(">I", 0),
        frame(b"a.py", b"x") + frame(b"a.py", b"y") + struct.pack(">I", 0),
        frame(b"a.py", b"x"),  # no end marker
        frame(b"a.py", b"x") + struct.pack(">I", 0) + b"extra",
        struct.pack(">I", 3) + b"a.py",  # length disagrees with the data
        frame(b"\xff\xfe.py", b"x") + struct.pack(">I", 0),
        struct.pack(">I", 4) + b"a.py" + struct.pack(">I", MAX_FILE_BYTES + 1),
        b"".join(frame(f"f{index}.py".encode(), b"") for index in range(MAX_FILES + 1))
        + struct.pack(">I", 0),
    ],
)
def test_untrusted_reader_output_is_checked_again(output):
    with pytest.raises(isolation.ArchiveIsolationError):
        isolation.parse_frames(output)


def test_unknown_isolation_settings_are_refused(monkeypatch):
    monkeypatch.setenv(isolation.ISOLATION_ENV, "podman")
    with pytest.raises(ValueError, match="docker or empty"):
        isolation.read_source_archive(ARCHIVE)


@pytest.mark.skipif(os.getenv("REFACTRA_TEST_PYTHON_DOCKER") != "1", reason="Requires Docker.")
def test_a_real_container_unpacks_the_archive_and_refuses_a_hostile_one(monkeypatch):
    monkeypatch.setenv(isolation.ISOLATION_ENV, "docker")
    assert isolation.read_source_archive(ARCHIVE) == EXPECTED
    hostile = zip_bytes([("repo-abc/../../etc/passwd", b"root:x:0:0\n")])
    with pytest.raises(isolation.ArchiveIsolationError):
        isolation.read_source_archive(hostile)
    crowded = zip_bytes([(f"repo-abc/f{index}.py", b"") for index in range(MAX_FILES + 1)])
    with pytest.raises(isolation.SourceTooLarge):
        isolation.read_source_archive(crowded)
