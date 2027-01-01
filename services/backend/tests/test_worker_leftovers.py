"""What a killed worker leaves behind is removed, and nothing else. Only tmp_path is touched."""

import os
import re
import subprocess
import tempfile
from pathlib import Path
from time import time
from uuid import uuid4

import pytest

import refactra
import refactra.archive_isolation as isolation
import refactra.worker as worker
import refactra.worker_leftovers as leftovers
from refactra.candidate_commit import CandidateCommitError, _git
from refactra.repository_validation import RepositoryValidationError, validation_instance
from refactra.worker_health import MAX_JOB_SECONDS

OLD = leftovers.LEFTOVER_AGE_SECONDS + 60


@pytest.fixture
def state(tmp_path, monkeypatch):
    """The folders systemd makes for the worker's unit, as the worker sees them."""
    root = tmp_path / "state"
    (root / "tmp").mkdir(parents=True)
    (root / "artifacts").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root / "tmp"))
    monkeypatch.setenv("STATE_DIRECTORY", f"{root}{os.pathsep}{root / 'tmp'}")
    return root


def folder(path: Path, age: int = OLD) -> Path:
    (path / "source").mkdir(parents=True)
    (path / "source" / "app.py").write_text("SECRET = 1\n")
    os.utime(path, (time() - age,) * 2)
    return path


def test_every_temporary_folder_of_the_code_is_removed(state):
    sources = Path(refactra.__file__).parent.glob("*.py")
    prefixes = re.findall(
        r'TemporaryDirectory\(\s*prefix="([^"]+)"(, dir=)?',
        "".join(path.read_text(encoding="utf-8") for path in sources),
    )
    assert len(prefixes) == 5
    made = []
    for prefix, beside_artifacts in prefixes:
        parent = state / ("artifacts" if beside_artifacts else "tmp")
        made.append(Path(tempfile.mkdtemp(prefix=prefix, dir=parent)))
        folder(made[-1])
    assert leftovers.remove_leftover_folders(state / "artifacts") == 5
    assert not any(path.exists() for path in made)


def test_everything_else_stays(state, tmp_path):
    temp, artifacts = state / "tmp", state / "artifacts"
    assert leftovers.LEFTOVER_AGE_SECONDS > MAX_JOB_SECONDS
    kept = [
        folder(temp / "refactra-workspace-abcd1234", age=MAX_JOB_SECONDS),  # Could be in use.
        folder(temp / "refactra-workspace-abc"),
        folder(temp / "refactra-workspace-abcd1234.bak"),
        folder(temp / "refactra-e2e-abcd1234"),
        folder(temp / "refactra-commit-abcd1234"),  # Made only in the artifact folder.
        folder(temp / "other" / "refactra-workspace-abcd1234"),
        folder(artifacts / f"{uuid4()}-r1"),
        folder(artifacts / "refactra-push-abcd1234"),
        folder(state / "refactra-workspace-abcd1234"),
    ]
    for name in ("refactra-workspace-file1234", f"{uuid4()}.asset"):
        for parent in (temp, artifacts):
            kept.append(parent / name)
            kept[-1].write_text("a file\n")
            os.utime(kept[-1], (time() - OLD,) * 2)
    target = folder(tmp_path / "elsewhere")
    link = temp / "refactra-push-linked12"
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:  # Windows without the symlink privilege still makes junctions.
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    assert leftovers.remove_leftover_folders(artifacts) == 0
    assert all(path.exists() for path in kept)
    assert (link / "source" / "app.py").is_file() and (target / "source" / "app.py").is_file()


@pytest.mark.parametrize("owned", [None, "", "elsewhere"])
def test_a_shared_folder_is_never_cleaned(state, tmp_path, monkeypatch, owned):
    """On a developer's computer other programs and other workers use the same folders."""
    if owned is None:
        monkeypatch.delenv("STATE_DIRECTORY")
    else:
        monkeypatch.setenv("STATE_DIRECTORY", owned and str(tmp_path / owned))
    workspace = folder(state / "tmp" / "refactra-workspace-abcd1234")
    commit = folder(state / "artifacts" / "refactra-commit-abcd1234")
    assert leftovers.remove_leftover_folders(state / "artifacts") == 0
    assert workspace.exists() and commit.exists()


def test_a_folder_that_cannot_be_removed_does_not_stop_the_worker(state, monkeypatch, caplog):
    folder(state / "tmp" / "refactra-push-abcd1234")

    def refuse(_path):
        raise PermissionError("in use")

    monkeypatch.setattr(leftovers.shutil, "rmtree", refuse)
    assert leftovers.remove_leftover_folders(state / "artifacts") == 0
    assert "leftover_folder_cleanup_failed" in caplog.text


def test_only_this_databases_containers_are_removed(monkeypatch, caplog):
    monkeypatch.setenv(isolation.ISOLATION_ENV, "docker")
    calls = []

    def docker(*args, **_kwargs):
        calls.append(args)
        if args[0] == "ps":
            return "aaa\nbbb"
        if args[-1] == "aaa":
            raise RepositoryValidationError("Docker rm failed.")
        return ""

    monkeypatch.setattr(leftovers, "_docker", docker)
    assert leftovers.remove_leftover_containers() == 1  # One failure does not stop the rest.
    label = f"label=org.refactra.instance={validation_instance()}"
    assert calls == [
        ("ps", "--all", "--quiet", "--filter", label),
        ("rm", "-f", "aaa"),
        ("rm", "-f", "bbb"),
    ]
    assert "container_cleanup_failed" in caplog.text


def test_containers_are_left_alone_without_isolation_or_an_answer(monkeypatch, caplog):
    def docker(*_args, **_kwargs):
        raise RepositoryValidationError("Docker ps failed.")

    monkeypatch.setattr(leftovers, "_docker", docker)
    monkeypatch.delenv(isolation.ISOLATION_ENV, raising=False)
    assert leftovers.remove_leftover_containers() == 0
    assert "leftover_containers_skipped" not in caplog.text
    monkeypatch.setenv(isolation.ISOLATION_ENV, "docker")
    assert leftovers.remove_leftover_containers() == 0
    assert "leftover_containers_skipped" in caplog.text


@pytest.mark.parametrize("status", [b"0", b"1"])
def test_git_containers_are_labelled_and_a_hanging_removal_is_tolerated(
    tmp_path, monkeypatch, caplog, status
):
    monkeypatch.setenv(isolation.ISOLATION_ENV, "docker")
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))  # For the shared Git settings file.
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        if command[1] == "run":
            next(tmp_path.glob(".refactra-git-*.in")).with_suffix(".out").write_bytes(b"blob")
        if command[1] == "rm":
            assert kwargs["timeout"] == isolation.REMOVE_SECONDS
            raise subprocess.TimeoutExpired(command, kwargs["timeout"])
        return subprocess.CompletedProcess(command, 0, status, b"")

    monkeypatch.setattr(subprocess, "run", run)
    if status == b"0":
        assert _git(tmp_path / "repository.git", "cat-file", "blob", "HEAD") == b"blob"
    else:  # Git's own failure is reported, not the removal's.
        with pytest.raises(CandidateCommitError, match="cat-file"):
            _git(tmp_path / "repository.git", "cat-file", "blob", "HEAD")
    assert f"org.refactra.instance={validation_instance()}" in commands[0]
    assert "container_cleanup_failed" in caplog.text
    assert not list(tmp_path.glob(".refactra-git-*"))


def test_a_starting_worker_removes_what_a_killed_one_left(state, monkeypatch, database):
    workspace = folder(state / "tmp" / "refactra-workspace-abcd1234")
    commit = folder(state / "artifacts" / "refactra-commit-abcd1234")
    removed = []

    def docker(*args, **_kwargs):
        if args[0] == "ps":
            return "aaa"
        removed.append(args)
        return ""

    monkeypatch.setattr("refactra.worker_leftovers._docker", docker)
    monkeypatch.setenv(isolation.ISOLATION_ENV, "docker")
    monkeypatch.setenv("REFACTRA_OPENAI_API_KEY", "fixture-key")
    monkeypatch.setattr(worker, "OpenAIAnalysisProvider", lambda key: key)
    monkeypatch.setattr(worker, "reconcile_validation_containers", lambda _factory: 0)
    monkeypatch.setattr(worker, "make_engine", lambda _url: database)
    monkeypatch.setattr(worker, "WORKER_LOCK", uuid4().int >> 65)
    monkeypatch.setattr(worker.signal, "signal", lambda *_: None)
    artifacts = str(state / "artifacts")
    monkeypatch.setattr(
        "sys.argv",
        ["worker", "--once", "--repository-workflow", "--candidate-artifacts", artifacts],
    )
    worker.main()
    assert removed == [("rm", "-f", "aaa")]
    assert not workspace.exists() and not commit.exists()
