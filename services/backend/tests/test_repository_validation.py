import json
import os
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select

from refactra import repository_validation as validation
from refactra.models import Run, RunCommand
from refactra.python_dependency_cache import PythonLockError, pinned_python_requirements
from refactra.python_test_support import (
    PYTEST_ENTRY,
    declared_test_imports,
    project_folders,
    python_unavailable_reason,
)
from refactra.refactoring_plan import FLASK_CHECK, ProposedChange, ValidationCheck
from refactra.repository_workspace import ApprovedWorkspace


def test_flask_check_never_collects_application_modules_as_tests(tmp_path, monkeypatch):
    check = ValidationCheck(
        check_id=FLASK_CHECK,
        paths=["web.py"],
        required=True,
        criteria_ids=["AC1"],
    )
    (tmp_path / "web.py").touch()
    workspace = ApprovedWorkspace(tmp_path, "a" * 40, 1, "b" * 64, 0, (), (check,))
    monkeypatch.setattr(validation, "_docker", lambda *args: pytest.fail("Docker was called"))
    route, baseline = validation.validate_candidate(workspace)
    assert route.status == "UNAVAILABLE" and "pytest test modules" in route.reason
    assert not validation.blocks_candidate([route, baseline])


def test_validation_preflights_explicit_paths_before_docker(tmp_path, monkeypatch):
    check = ValidationCheck(
        check_id="python.pytest", paths=["--collect-only.py"], required=True, criteria_ids=["AC1"]
    )
    workspace = ApprovedWorkspace(tmp_path, "a" * 40, 1, "b" * 64, 0, (), (check,))
    monkeypatch.setattr(validation, "_docker", lambda *args: pytest.fail("Docker was called"))
    unavailable, baseline = validation.validate_candidate(workspace)
    assert unavailable.status == "UNAVAILABLE" and "staged Python files" in unavailable.reason
    assert baseline.status == "PASSED" and baseline.check_id == "repository.patch"
    assert not validation.blocks_candidate([unavailable, baseline])
    (tmp_path / "--collect-only.py").touch()
    assert validation._targets(workspace, check) == ["./--collect-only.py"]


def test_validation_refuses_to_start_with_network_access():
    with pytest.raises(validation.RepositoryValidationError, match="required validation isolation"):
        validation._verify_isolation({"HostConfig": {"NetworkMode": "bridge"}, "Mounts": []})


@pytest.mark.parametrize(
    ("ports", "accepted"), [({}, True), (None, True), ({"80/tcp": [{"HostPort": "80"}]}, False)]
)
def test_a_container_without_published_ports_passes_in_every_docker_version(
    monkeypatch, ports, accepted
):
    monkeypatch.delenv(validation.RUNTIME_ENV, raising=False)
    host = {
        "NetworkMode": "none",
        "ReadonlyRootfs": True,
        "Privileged": False,
        "CapDrop": ["ALL"],
        "SecurityOpt": validation.SECURITY_OPTIONS,
        "NanoCpus": 2_000_000_000,
        "Memory": 2 * 1024**3,
        "MemorySwap": 2 * 1024**3,
        "PidsLimit": 128,
        "Tmpfs": {"/tmp": validation.TMPFS},
        "Init": True,
        "PidMode": "",
        "PortBindings": ports,
        "LogConfig": {"Type": "none"},
    }
    info = {
        "HostConfig": host,
        "Mounts": [{"Type": "bind", "Destination": "/workspace", "RW": False}],
        "Config": {"User": validation.USER},
    }
    if accepted:
        validation._verify_isolation(info)
    else:
        with pytest.raises(validation.RepositoryValidationError, match="isolation"):
            validation._verify_isolation(info)


@pytest.mark.parametrize(
    ("contents", "secondary", "unavailable"),
    [
        ("import fixture_missing_dependency", None, "fixture-missing-dependency"),
        ("# no tests here", None, "collected no tests"),
        ("import fixture_missing_dependency", "import missing_repo_module", None),
        ("import missing_repo_module", None, None),
        ("def test_broken(): assert False", None, None),
    ],
)
def test_pytest_distinguishes_unavailable_checks_from_real_errors(
    tmp_path, contents, secondary, unavailable
):
    (tmp_path / "requirements.txt").write_text("fixture-missing-dependency>=1\n")
    files = ["test_first.py"]
    (tmp_path / files[0]).write_text(contents)
    if secondary:
        files.append("test_second.py")
        (tmp_path / files[1]).write_text(secondary)
    declared = declared_test_imports(tmp_path, files)
    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            PYTEST_ENTRY,
            json.dumps([declared, []]),
            "-q",
            "--noconftest",
            "-p",
            "no:cacheprovider",
            *files,
        ],
        cwd=tmp_path,
        env=os.environ | {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    reason = python_unavailable_reason(completed.returncode, completed.stdout, declared)
    if unavailable:
        assert reason and unavailable in reason, completed.stdout
    else:
        assert reason is None and completed.returncode in {1, 2}, completed.stdout


CART = "def total(): return 3\n"
CLIENT = "import pytest\n@pytest.fixture\ndef client(): return 3\n"
USES_CLIENT = "def test_total(client): assert client == 3\n"


@pytest.mark.parametrize(
    ("files", "status", "text"),
    [
        # Shared fixtures and the usual project layouts work as they do in the repository.
        ({"conftest.py": CLIENT, "tests/test_a.py": USES_CLIENT}, "PASSED", "1 passed"),
        (
            {
                "src/shop/cart.py": CART,
                "tests/test_a.py": "from shop.cart import total\ndef test_a(): assert total()\n",
            },
            "PASSED",
            "1 passed",
        ),
        (
            {
                "backend/app.py": CART,
                "backend/tests/test_a.py": "from app import total\ndef test_a(): assert total()\n",
            },
            "PASSED",
            "1 passed",
        ),
        # Nothing ran, so nothing was checked.
        (
            {"tests/test_a.py": "import pytest\ndef test_a(): pytest.skip('no database')\n"},
            "UNAVAILABLE",
            "Every test was skipped",
        ),
        # A conftest.py that cannot work offline does not fail tests that never needed it.
        (
            {
                "conftest.py": "import os\nos.environ['FIXTURE_DATABASE_URL']\n",
                "tests/test_a.py": "def test_a(): pass\n",
            },
            "PASSED",
            "Ran without the repository's conftest.py",
        ),
        (
            {
                "conftest.py": "import pytest\n@pytest.fixture(autouse=True)\n"
                "def database(): raise ConnectionError('refused')\n",
                "tests/test_a.py": "def test_a(): pass\n",
            },
            "PASSED",
            "Ran without the repository's conftest.py",
        ),
        (
            {
                "requirements.txt": "fixture-missing\n",
                "conftest.py": "import fixture_missing\n" + CLIENT,
                "tests/test_a.py": USES_CLIENT,
            },
            "UNAVAILABLE",
            "conftest.py needs fixture-missing",
        ),
        # Real failures stay failures, also a name the change removed from under conftest.py.
        (
            {"conftest.py": CLIENT, "tests/test_a.py": "def test_a(client): assert client == 4\n"},
            "FAILED",
            "assert 3 == 4",
        ),
        (
            {
                "cart.py": CART,
                "conftest.py": "from cart import cart_total\n",
                "tests/test_a.py": "def test_a(): pass\n",
            },
            "FAILED",
            "cannot import name 'cart_total'",
        ),
        (
            {"conftest.py": CLIENT, "tests/test_a.py": "def test_a(server): pass\n"},
            "FAILED",
            "fixture 'server' not found",
        ),
    ],
)
def test_pytest_runs_like_the_repository_does(tmp_path, monkeypatch, files, status, text):
    for path, content in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(content)
    (empty := tmp_path / "empty.ini").touch()
    runs = []

    # The container's own command, run here against the same folder.
    def docker(*args, **_kwargs):
        if args[0] == "create":
            command = args[args.index("/app/.venv/bin/python") + 1 :]
            runs.append([part.replace("/workspace", tmp_path.as_posix()) for part in command])
            return "runner"
        state = {"Status": "exited", "Error": "", "ExitCode": codes[-1] if codes else None}
        return json.dumps({"State": state})

    codes = []

    def capture(_container):
        completed = subprocess.run(
            [sys.executable, *(str(empty) if part == "/dev/null" else part for part in runs[-1])],
            cwd=tmp_path,
            env=os.environ | {"PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
            capture_output=True,
            check=False,
            timeout=30,
        )
        codes.append(completed.returncode)
        return completed.stdout + completed.stderr, None

    monkeypatch.setattr(validation, "_docker", docker)
    monkeypatch.setattr(validation, "_capture", capture)
    monkeypatch.setattr(validation, "_verify_isolation", lambda *_: None)
    path = next(path for path in files if "test_a" in path)
    check = ValidationCheck(
        check_id="python.pytest", paths=[path], required=True, criteria_ids=["AC1"]
    )
    workspace = ApprovedWorkspace(tmp_path, "a" * 40, 1, "b" * 64, 1, (), (check,))
    result, baseline = validation.validate_candidate(workspace)
    assert result.status == status, result.output
    assert text in (result.reason or "") + result.output
    # A passed check carries no reason, and a failed one shows pytest's own kind of exit code.
    assert status == "UNAVAILABLE" or (result.reason is None and result.exit_code in {0, 1, 4})
    assert validation.blocks_candidate([result, baseline]) == (status == "FAILED")


def test_project_folders_stay_inside_the_project(tmp_path):
    for folder in ("src", "api/src", "api/tests/unit", "web"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "web/pyproject.toml").touch()
    assert project_folders(tmp_path, ["test_root.py"]) == ["/workspace/src"]
    assert project_folders(tmp_path, ["api/tests/unit/test_a.py"]) == [
        "/workspace/api",
        "/workspace/api/src",
        "/workspace/src",
    ]
    assert project_folders(tmp_path, ["web/checks/test_a.py"]) == [
        "/workspace/web",
        "/workspace/src",
    ]


def test_declared_imports_include_nested_manifest_and_exclude_local_modules(tmp_path):
    package = tmp_path / "app"
    package.mkdir()
    (tmp_path / "requirements.txt").write_text("flask\npython-dotenv>=1\nlocal-module\n")
    (tmp_path / "local_module.py").touch()
    (package / "pyproject.toml").write_text(
        '[project]\ndependencies = ["Pillow>=1"]\n[dependency-groups]\ntest = ["PyYAML"]\n'
    )
    assert declared_test_imports(tmp_path, ["app/test_route.py"]) == {
        "flask": "flask",
        "dotenv": "python-dotenv",
        "PIL": "pillow",
        "yaml": "pyyaml",
    }


def runner_readable(path):
    """Let the non-root runner read a test workspace; pytest creates it 0700 on Linux."""
    path.chmod(0o755)


@pytest.mark.skipif(os.getenv("REFACTRA_TEST_PYTHON_DOCKER") != "1", reason="Requires Docker.")
def test_the_check_sandbox_holds_no_refactra_source_dependencies_or_git():
    # Untrusted tests run in CHECK_IMAGE; whatever they can read, they can print into the output.
    probe = (
        "import importlib.util, os, shutil, sys\n"
        "from refactra import flask_smoke, python_test_support\n"
        "assert importlib.util.find_spec('pytest') and importlib.util.find_spec('flask')\n"
        "for name in ('refactra.api', 'refactra.config', 'fastapi', 'sqlalchemy', 'httpx'):\n"
        "    assert importlib.util.find_spec(name) is None, name\n"
        "assert sorted(os.listdir('/app')) == ['.venv'], os.listdir('/app')\n"
        "assert shutil.which('git') is None\n"
        "print('sandbox ok')\n"
    )
    result = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "--entrypoint", "/app/.venv/bin/python",
         validation.CHECK_IMAGE, "-I", "-c", probe],
        capture_output=True, text=True, timeout=120, check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "sandbox ok"


@pytest.mark.skipif(os.getenv("REFACTRA_TEST_PYTHON_DOCKER") != "1", reason="Requires Docker.")
def test_cached_web_dependencies_run_inside_the_offline_container(tmp_path):
    runner_readable(tmp_path)
    path = "test_web.py"
    (tmp_path / path).write_text(
        "from dotenv import dotenv_values\n"
        "from flask import Flask\n"
        "def test_web_ready():\n"
        "    assert Flask(__name__).test_client().get('/').status_code == 404\n"
        "    assert callable(dotenv_values)\n"
    )
    change = ProposedChange(path=path, action="CREATE", intent="Verify web dependencies.")
    check = ValidationCheck(
        check_id="python.pytest", paths=[path], required=True, criteria_ids=["AC1"]
    )
    workspace = ApprovedWorkspace(tmp_path, "a" * 40, 1, "b" * 64, 1, (change,), (check,))
    pytest_result, baseline = validation.validate_candidate(workspace)
    assert pytest_result.status == baseline.status == "PASSED", pytest_result.output


@pytest.mark.skipif(os.getenv("REFACTRA_TEST_PYTHON_DOCKER") != "1", reason="Requires Docker.")
@pytest.mark.parametrize(
    "mode, expected",
    [("fixed", "PASSED"), ("wrong_type", "FAILED"), ("helper_only", "UNAVAILABLE")],
)
def test_flask_smoke_checks_a_changed_route_with_fake_dependencies(tmp_path, mode, expected):
    runner_readable(tmp_path)
    argument = "search" if mode == "wrong_type" else "store"
    (tmp_path / "web_app.py").write_text(
        "from flask import Flask, request\n"
        "app = Flask(__name__)\n"
        "def search(query, backend):\n    return backend.similarity_search(query)\n"
        "store = None\n"
        "@app.post('/search')\n"
        f"def index():\n    return search(request.form['query'], {argument})\n"
    )
    body = """from types import SimpleNamespace
import web_app

def test_search(monkeypatch):
    fake = SimpleNamespace(similarity_search=lambda query: 'Found ' + query)
    monkeypatch.setattr(web_app, 'store', fake)
    response = web_app.app.test_client().post('/search', data={'query': 'Ada'})
    assert response.status_code == 200
    assert response.data == b'Found Ada'
"""
    if mode == "helper_only":
        body = "import web_app\ndef test_helper(): assert callable(web_app.search)\n"
    name = "test_web_app.py"
    (tmp_path / name).write_text(body)
    change = ProposedChange(path="web_app.py", action="MODIFY", intent="Update the Flask route.")
    check = ValidationCheck(check_id=FLASK_CHECK, paths=[name], required=True, criteria_ids=["AC1"])
    workspace = ApprovedWorkspace(tmp_path, "a" * 40, 1, "b" * 64, 2, (change,), (check,))
    result, baseline = validation.validate_candidate(workspace)
    assert result.status == expected and baseline.status == "PASSED", (result, baseline)
    assert validation.blocks_candidate([result, baseline]) == (mode == "wrong_type")


def _scope(checks) -> list[tuple]:
    return [(check.check_id, check.paths, check.required) for check in checks]


def test_approved_checks_keep_their_scope_and_the_patch_check_runs_last():
    changes = [ProposedChange(path="src/cart.py", action="MODIFY", intent="Change the cart.")]
    approved = [
        ValidationCheck(
            check_id="python.pytest",
            paths=["tests/test_cart.py"],
            required=True,
            criteria_ids=["AC1"],
        ),
        ValidationCheck(
            check_id="typescript.tsc",
            paths=["tsconfig.json"],
            required=False,
            criteria_ids=["AC1"],
        ),
    ]
    assert _scope(validation.candidate_checks(changes, approved)) == [
        ("python.pytest", ["tests/test_cart.py"], True),
        ("typescript.tsc", ["tsconfig.json"], False),
        ("repository.patch", ["src/cart.py"], True),
    ]


def test_a_check_without_a_runner_is_reported_unavailable_without_docker(tmp_path, monkeypatch):
    # Go support was removed; older plans may still name go.test.
    change = ProposedChange(path="main.go", action="MODIFY", intent="Change the tool.")
    check = ValidationCheck(
        check_id="go.test", paths=["main.go"], required=True, criteria_ids=["AC1"]
    )
    (tmp_path / "main.go").write_text("package main\n")
    workspace = ApprovedWorkspace(tmp_path, "a" * 40, 1, "b" * 64, 1, (change,), (check,))
    monkeypatch.setattr(validation, "_docker", lambda *args, **kwargs: pytest.fail("Docker"))
    unavailable, baseline = validation.validate_candidate(workspace)
    assert (unavailable.check_id, unavailable.status) == ("go.test", "UNAVAILABLE")
    assert unavailable.reason == "Refactra has no runner for this check."
    assert baseline.check_id == "repository.patch"


def lock_for(version: str = "1.0") -> bytes:
    return f"example-wheel=={version} --hash=sha256:{'a' * 64}\n".encode()


@pytest.mark.parametrize(
    "content", [b"flask>=3\n", b"flask==3.0\n", b"-r other.txt\n", b"thing @ https://example.org"]
)
def test_python_lock_rejects_unpinned_or_non_registry_requirements(content):
    with pytest.raises(PythonLockError):
        pinned_python_requirements(content)


def test_python_lock_accepts_hash_continuations_and_comments():
    lock = b"# generated lock\n" + lock_for().replace(b" --hash", b" \\\n    --hash")
    assert pinned_python_requirements(lock) == lock_for()


def test_python_cache_reuses_only_identical_lock_and_runner(monkeypatch):
    images = {}
    built = []
    cached_id = "sha256:" + "c" * 64

    def docker(*args, **kwargs):
        if args[0] == "image":
            if args[-1] not in images:
                raise validation.RepositoryValidationError("Image missing.")
            return images[args[-1]]
        if args[0] == "build":
            root = Path(args[-1])
            assert {path.name for path in root.iterdir()} == {"Dockerfile", "requirements.lock"}
            dockerfile = (root / "Dockerfile").read_text()
            assert "--only-binary :all: --require-hashes" in dockerfile
            # Neither uv's cache nor a failed build's container may stay on the disk.
            assert "--no-cache" in dockerfile and "--force-rm" in args
            built.append(args)
            key = args[-2].split(":")[1]
            images[args[-2]] = f"{key} {cached_id}"
        return ""

    monkeypatch.setattr(validation, "_docker", docker)
    now = [20_000 * 86400]
    monkeypatch.setattr(validation, "time", lambda: now[0])
    base = "sha256:" + "a" * 64
    assert validation._locked_python_image(lock_for(), base) == cached_id
    assert validation._locked_python_image(lock_for(), base) == cached_id
    assert len(built) == 1
    validation._locked_python_image(lock_for("2.0"), base)
    validation._locked_python_image(lock_for(), "sha256:" + "b" * 64)
    assert len(built) == 3
    # The hourly cleanup removes images by age, so one from an earlier day is not used again.
    now[0] += 86400
    validation._locked_python_image(lock_for(), base)
    assert len(built) == 4


@pytest.mark.parametrize(
    ("exit_code", "reason"),
    [
        (90, "are too large: installing them may take at most 1.5 GB and 60,000 files"),
        (91, "short of disk space at the moment"),
        (1, "Could not prepare the locked Python wheels."),
    ],
)
def test_a_stopped_install_says_why(tmp_path, monkeypatch, exit_code, reason):
    def run(command, **_):
        if command[1] == "build":
            raise subprocess.CalledProcessError(exit_code, command)
        if command[1:3] == ["image", "inspect"] and command[-1].startswith("refactra-python"):
            raise subprocess.CalledProcessError(1, command)
        return subprocess.CompletedProcess(command, 0, "sha256:" + "a" * 64, "")

    monkeypatch.setattr(subprocess, "run", run)
    (tmp_path / "test_app.py").write_text("def test_example(): pass\n")
    change = ProposedChange(path="test_app.py", action="CREATE", intent="Add a test.")
    check = ValidationCheck(
        check_id="python.pytest", paths=["test_app.py"], required=True, criteria_ids=["AC1"]
    )
    workspace = ApprovedWorkspace(
        tmp_path, "a" * 40, 1, "b" * 64, 1, (change,), (check,), lock_for()
    )
    checks = validation.validate_candidate(workspace)
    assert checks[0].status == "UNAVAILABLE" and reason in checks[0].reason
    assert not validation.blocks_candidate(checks)


@pytest.mark.skipif(os.getenv("REFACTRA_TEST_PYTHON_DOCKER") != "1", reason="Requires Docker.")
def test_a_real_locked_install_stops_at_its_limits_and_leaves_nothing(monkeypatch):
    digest = "9121e2c1fdb355232495be3194c8dfe87ccc2d5dee45947b78e68f499790d7a7"
    lock = f"iniconfig==2.3.1 --hash=sha256:{digest}\n".encode()
    base = validation._docker("image", "inspect", "--format", "{{.Id}}", validation.CHECK_IMAGE)
    # A day of its own, so that the images here are not ones a worker uses.
    monkeypatch.setattr(validation, "time", lambda: 86400.0)
    dockerfile = validation._locked_python_dockerfile
    keys = set()

    def recorded(base_tag, key):
        keys.add(key)
        return dockerfile(base_tag, key)

    monkeypatch.setattr(validation, "_locked_python_dockerfile", recorded)

    def containers():
        [key] = keys
        label = f"label={validation._CACHE_LABEL}={key}"
        return validation._docker("ps", "--all", "--quiet", "--filter", label)

    for name, limit, reason in [
        ("INSTALL_MAX_KB", 8, "too large"),
        ("INSTALL_MAX_FILES", 3, "too large"),
        ("INSTALL_MIN_FREE_KB", 10**12, "short of disk space"),
    ]:
        with monkeypatch.context() as limited:
            limited.setattr(validation, name, limit)
            with pytest.raises(validation.RepositoryValidationError, match=reason):
                validation._locked_python_image(lock, base)
        assert containers() == ""
    image = validation._locked_python_image(lock, base)
    try:
        assert containers() == ""
        listing = ("run", "--rm", "--network", "none", "--entrypoint", "sh", image, "-c")
        assert "iniconfig" in validation._docker(*listing, "ls /locked-deps")
    finally:
        validation._docker("rmi", image)


def test_failed_lock_preparation_leaves_patch_review_available(tmp_path, monkeypatch):
    path = "test_app.py"
    (tmp_path / path).write_text("def test_example(): pass\n")
    change = ProposedChange(path=path, action="CREATE", intent="Add a test.")
    check = ValidationCheck(
        check_id="python.pytest", paths=[path], required=True, criteria_ids=["AC1"]
    )
    workspace = ApprovedWorkspace(
        tmp_path, "a" * 40, 1, "b" * 64, 1, (change,), (check,), b"flask>=3"
    )
    monkeypatch.setattr(validation, "_docker", lambda *args: "sha256:" + "a" * 64)
    checks = validation.validate_candidate(workspace)
    assert checks[0].status == "UNAVAILABLE" and "exact package versions" in checks[0].reason
    assert checks[1].status == "PASSED" and not validation.blocks_candidate(checks)


@pytest.mark.parametrize("runtime", [None, "runsc"])
def test_a_configured_runtime_is_requested_and_verified(tmp_path, monkeypatch, runtime):
    calls = []
    inspected = {"runtime": "runc"}

    def docker(*args, **_kwargs):
        calls.append(args)
        if args[0] == "create":
            return "runner-id"
        if args[0] == "inspect":
            return json.dumps({"HostConfig": {"Runtime": inspected["runtime"]}, "Mounts": []})
        return ""

    if runtime:
        monkeypatch.setenv(validation.RUNTIME_ENV, runtime)
    else:
        monkeypatch.delenv(validation.RUNTIME_ENV, raising=False)
    monkeypatch.setattr(validation, "_docker", docker)
    workspace = ApprovedWorkspace(tmp_path, "a" * 40, 1, "b" * 64, 0, ())
    check = validation.CandidateCheck("typescript.tsc", ["tsconfig.json"], True)
    owner = validation.ContainerOwner("instance-a", "command-1", 1)
    with pytest.raises(validation.RepositoryValidationError, match="isolation"):
        validation._validate_check(workspace, check, ["./tsconfig.json"], "sha256:image", owner)
    create = calls[0]
    if runtime:
        assert create[create.index("--runtime") + 1] == "runsc"
    else:
        assert "--runtime" not in create
    # A container that ended up on another runtime is rejected before it runs.
    if runtime:
        info = {"HostConfig": {"Runtime": "runc"}}
        with pytest.raises(validation.RepositoryValidationError, match="isolation"):
            validation._verify_isolation({**info, "Mounts": [], "Config": {"User": ""}})


def test_the_runtime_setting_is_validated_and_checked_against_docker(monkeypatch):
    monkeypatch.setenv(validation.RUNTIME_ENV, "runsc; rm -rf /")
    with pytest.raises(validation.RepositoryValidationError, match="runtime name"):
        validation.validation_runtime()
    monkeypatch.setenv(validation.RUNTIME_ENV, "runsc")
    runtimes = {"runc": {}, "io.containerd.runc.v2": {}}
    monkeypatch.setattr(validation, "_docker", lambda *args, **_kw: json.dumps(runtimes))
    with pytest.raises(validation.RepositoryValidationError, match="no runsc runtime"):
        validation.require_runtime_available()
    runtimes["runsc"] = {"path": "/usr/local/bin/runsc"}
    assert validation.require_runtime_available() == "runsc"
    monkeypatch.delenv(validation.RUNTIME_ENV)
    assert validation.require_runtime_available() is None


def test_runners_are_labeled_for_reconciliation_and_stop_themselves(tmp_path, monkeypatch):
    calls = []

    def docker(*args, **_kwargs):
        calls.append(args)
        if args[0] == "create":
            return "runner-id"
        if args[0] == "inspect":
            return json.dumps({"HostConfig": {"NetworkMode": "bridge"}, "Mounts": []})
        return ""

    monkeypatch.setattr(validation, "_docker", docker)
    workspace = ApprovedWorkspace(tmp_path, "a" * 40, 1, "b" * 64, 0, ())
    check = validation.CandidateCheck("typescript.tsc", ["tsconfig.json"], True)
    owner = validation.ContainerOwner("instance-a", "command-1", 2)
    with pytest.raises(validation.RepositoryValidationError, match="isolation"):
        validation._validate_check(workspace, check, ["./tsconfig.json"], "sha256:image", owner)
    create = calls[0]
    assert create[0] == "create" and "--init" in create
    labels = {create[index + 1] for index, item in enumerate(create) if item == "--label"}
    prefix = validation.CONTAINER_LABEL
    assert {
        f"{prefix}=1",
        f"{prefix}.instance=instance-a",
        f"{prefix}.command=command-1",
        f"{prefix}.attempt=2",
    } <= labels
    deadline = next(int(item.split("=")[1]) for item in labels if ".deadline=" in item)
    assert deadline > time.time() + validation.CONTAINER_DEADLINE
    image = create.index("sha256:image")
    assert create[-4:-2] == ("--ignoreDeprecations", "6.0")
    assert create[image - 2 : image] == ("--entrypoint", "timeout")
    assert create[image + 1 : image + 5] == (
        "-s",
        "KILL",
        str(validation.CONTAINER_DEADLINE),
        "/usr/local/bin/node",
    )
    assert calls[-1] == ("rm", "-f", "runner-id")


def _command(session, *, status, attempts, lease_seconds):
    run = Run(task_text="Reconcile runners")
    session.add(run)
    session.flush()
    now = session.scalar(select(func.now()))
    command = RunCommand(
        run_id=run.id,
        kind="VALIDATE_CANDIDATE",
        dedupe_key=f"validation:{run.id}",
        status=status,
        attempts=attempts,
        claimed_by="worker" if status == "CLAIMED" else None,
        lease_until=now + timedelta(seconds=lease_seconds) if status == "CLAIMED" else None,
    )
    session.add(command)
    session.flush()
    return str(command.id)


def test_reconciliation_removes_only_inactive_runners_of_this_instance(
    session_factory, monkeypatch
):
    with session_factory.begin() as session:
        active = _command(session, status="CLAIMED", attempts=2, lease_seconds=60)
        expired_lease = _command(session, status="CLAIMED", attempts=1, lease_seconds=-5)
        finished = _command(session, status="DONE", attempts=1, lease_seconds=0)
    future, past = int(time.time()) + 600, int(time.time()) - 5
    listing = "\n".join(
        [
            f"keep-active|{active}|2|{future}",
            f"keep-operator|operator|0|{future}",
            f"old-attempt|{active}|1|{future}",
            f"lease-expired|{expired_lease}|1|{future}",
            f"finished|{finished}|1|{future}",
            f"past-deadline|{active}|2|{past}",
            "unlabeled-deadline|not-a-uuid|1|",
        ]
    )
    calls = []

    def docker(*args, **_kwargs):
        calls.append(args)
        return listing if args[0] == "ps" else ""

    monkeypatch.setattr(validation, "_docker", docker)
    assert validation.reconcile_validation_containers(session_factory, "instance-a") == 5
    assert f"label={validation.CONTAINER_LABEL}.instance=instance-a" in calls[0]
    removed = {args[2] for args in calls if args[:2] == ("rm", "-f")}
    assert removed == {
        "old-attempt",
        "lease-expired",
        "finished",
        "past-deadline",
        "unlabeled-deadline",
    }


def test_reconciliation_skips_quietly_without_docker(session_factory, monkeypatch):
    def unavailable(*_args, **_kwargs):
        raise validation.RepositoryValidationError("Docker is unavailable.")

    monkeypatch.setattr(validation, "_docker", unavailable)
    assert validation.reconcile_validation_containers(session_factory, "instance-a") == 0


@pytest.mark.skipif(os.getenv("REFACTRA_TEST_PYTHON_DOCKER") != "1", reason="Requires Docker.")
def test_reconciliation_removes_real_orphans_and_leaves_other_containers(session_factory):
    with session_factory.begin() as session:
        finished = _command(session, status="DONE", attempts=1, lease_seconds=0)
        active = _command(session, status="CLAIMED", attempts=1, lease_seconds=120)
    instance = f"test-{time.time_ns()}"
    deadline = str(int(time.time()) + 600)

    def start(name, command, attempt="1", labeled=True):
        labels = []
        if labeled:
            prefix = validation.CONTAINER_LABEL
            for key, value in {
                prefix: "1",
                f"{prefix}.instance": instance,
                f"{prefix}.command": command,
                f"{prefix}.attempt": attempt,
                f"{prefix}.deadline": deadline,
            }.items():
                labels += ["--label", f"{key}={value}"]
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--name",
                name,
                "--init",
                "--network",
                "none",
                *labels,
                "--entrypoint",
                "sleep",
                validation.IMAGE,
                "300",
            ],
            check=True,
            capture_output=True,
        )

    names = {
        "orphan": f"{instance}-orphan",
        "active": f"{instance}-active",
        "unrelated": f"{instance}-unrelated",
    }
    try:
        start(names["orphan"], finished)
        start(names["active"], active)
        start(names["unrelated"], finished, labeled=False)
        assert validation.reconcile_validation_containers(session_factory, instance) == 1
        running = subprocess.run(
            ["docker", "ps", "-a", "--filter", f"name={instance}", "--format", "{{.Names}}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.split()
        assert sorted(running) == sorted([names["active"], names["unrelated"]])
    finally:
        subprocess.run(["docker", "rm", "-f", *names.values()], capture_output=True)


@pytest.mark.skipif(
    os.getenv("REFACTRA_TEST_TYPESCRIPT_DOCKER") != "1",
    reason="Requires a rebuilt local backend image and Docker.",
)
@pytest.mark.parametrize(
    ("source", "expected"), [("number = 2", "PASSED"), ("number = 'two'", "FAILED")]
)
def test_typescript_checks_ignore_deprecated_tsconfig_options(tmp_path, source, expected):
    runner_readable(tmp_path)
    # An older tsconfig that TypeScript 6 would otherwise reject before checking any code.
    (tmp_path / "tsconfig.json").write_text(
        '{"compilerOptions": {"target": "ES5", "moduleResolution": "node", "baseUrl": ".",'
        ' "strict": true}, "include": ["cart.ts"]}'
    )
    (tmp_path / "cart.ts").write_text(f"export const total: {source};\n")
    change = ProposedChange(path="cart.ts", action="MODIFY", intent="Update the total.")
    check = ValidationCheck(
        check_id="typescript.tsc", paths=["tsconfig.json"], required=True, criteria_ids=["AC1"]
    )
    workspace = ApprovedWorkspace(tmp_path, "a" * 40, 1, "b" * 64, 2, (change,), (check,))
    result, baseline = validation.validate_candidate(workspace)
    assert result.status == expected, result.output
    assert "TS5107" not in result.output and "TS5101" not in result.output
    assert baseline.status == "PASSED"


def test_slow_checks_cannot_hold_the_worker(tmp_path, monkeypatch):
    clock = [0.0]

    def slow(_workspace, check, *_):
        clock[0] += 170
        return validation.ValidationResult(
            check.check_id, check.paths, True, "PASSED", 0, 1, "", None, "image"
        )

    monkeypatch.setattr(validation, "monotonic", lambda: clock[0])
    monkeypatch.setattr(validation, "_docker", lambda *_, **__: "sha256:image")
    monkeypatch.setattr(validation, "_validate_pytest", slow)
    checks = []
    for number in range(6):
        path = f"test_{number}.py"
        (tmp_path / path).write_text("def test_it(): pass\n")
        checks.append(
            ValidationCheck(
                check_id="python.pytest", paths=[path], required=True, criteria_ids=["AC1"]
            )
        )
    change = ProposedChange(path="test_0.py", action="MODIFY", intent="Update the test.")
    workspace = ApprovedWorkspace(tmp_path, "a" * 40, 1, "b" * 64, 6, (change,), tuple(checks))
    *results, patch = validation.validate_candidate(workspace)
    assert [result.status for result in results] == ["PASSED"] * 3 + ["UNAVAILABLE"] * 3
    assert "did not start" in results[-1].reason and "8 minutes" in results[-1].reason
    assert patch.status == "PASSED"
    # The last check may start just before the limit and run twice.
    assert validation.ALL_CHECKS_TIMEOUT + 2 * validation.CHECK_TIMEOUT < 15 * 60
