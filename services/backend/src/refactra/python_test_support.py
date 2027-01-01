"""Identify declared Python dependencies and report collection failures offline."""

import json
import re
import tomllib
from pathlib import Path, PurePosixPath

_MANIFEST_LIMIT = 64 * 1024
_MAX_DECLARED_IMPORTS = 128
_REQUIREMENT = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)(?=\s*(?:\[|[<>=!~;@#]|$))")
_ALIASES = {
    "beautifulsoup4": "bs4",
    "opencv-python": "cv2",
    "pillow": "PIL",
    "psycopg2-binary": "psycopg2",
    "pyjwt": "jwt",
    "python-dateutil": "dateutil",
    "python-dotenv": "dotenv",
    "pyyaml": "yaml",
    "scikit-learn": "sklearn",
}
# Files that mark the folder a project's tests are normally started from.
_PROJECT_FILES = ("pyproject.toml", "setup.cfg", "setup.py", "pytest.ini", "tox.ini", "manage.py")
_MISSING_PREFIX = "REFACTRA_MISSING_PYTHON:"
_MISSING_EXIT = 76
NO_ROUTE_REQUESTS = 77
_ALL_SKIPPED_EXIT = 78
_SETUP_ONLY_EXIT = 79
_CONFTEST_ERROR = "ImportError while loading conftest"

PYTEST_ENTRY = f"""
import importlib.util
import json
import sys

plugins = []
if '--refactra-flask' in sys.argv:
    sys.argv.remove('--refactra-flask')
    from refactra import flask_smoke
    plugins.append(flask_smoke)
sys.path.insert(0, '/locked-deps')
import pytest

declared, folders = json.loads(sys.argv.pop(1))
missing = set()
for name in declared:
    try:
        if importlib.util.find_spec(name) is None:
            missing.add(name)
    except (ImportError, ValueError):
        pass

class Collection:
    failed = 0
    missing_modules = []
    passed = tests_failed = setup_failed = 0

    def pytest_collectreport(self, report):
        if report.failed:
            self.failed += 1

    def pytest_exception_interact(self, node, call, report):
        if isinstance(report, pytest.CollectReport):
            error = call.excinfo.value
            if type(error) is pytest.Collector.CollectError:
                error = error.__cause__
            if type(error) is ModuleNotFoundError and error.name in missing:
                self.missing_modules.append(error.name)

    def pytest_runtest_logreport(self, report):
        if report.when == 'setup':
            self.setup_failed += report.failed
        else:
            self.passed += report.when == 'call' and report.passed
            self.tests_failed += report.failed

collection = Collection()
sys.path.insert(0, '/workspace')
# Last, so a project's own folders never hide the standard library or a dependency.
sys.path.extend(folders)
code = pytest.main(sys.argv[1:], plugins=[collection, *plugins])
if code == pytest.ExitCode.INTERRUPTED and collection.failed:
    if collection.failed == len(collection.missing_modules):
        print({_MISSING_PREFIX!r} + json.dumps(sorted(set(collection.missing_modules))), flush=True)
        raise SystemExit({_MISSING_EXIT})
if code == pytest.ExitCode.OK and not collection.passed:
    raise SystemExit({_ALL_SKIPPED_EXIT})
if code == pytest.ExitCode.TESTS_FAILED and not collection.tests_failed:
    if '--noconftest' not in sys.argv:
        raise SystemExit({_SETUP_ONLY_EXIT})
raise SystemExit(code)
"""


def _manifest(path: Path) -> str:
    try:
        if not path.is_file() or path.resolve() != path:
            return ""
        with path.open("rb") as stream:
            data = stream.read(_MANIFEST_LIMIT + 1)
        return data.decode("utf-8") if len(data) <= _MANIFEST_LIMIT else ""
    except (OSError, UnicodeError):
        return ""


def _project_requirements(path: Path) -> list[str]:
    try:
        document = tomllib.loads(_manifest(path))
    except ValueError:
        return []
    project = document.get("project", {})
    if not isinstance(project, dict):
        return []
    groups = [project.get("dependencies")]
    for table in (project.get("optional-dependencies"), document.get("dependency-groups")):
        if isinstance(table, dict):
            groups.extend(table.values())
    return [
        value
        for group in groups
        if isinstance(group, list)
        for value in group
        if isinstance(value, str)
    ]


def declared_test_imports(root: Path, targets: list[str]) -> dict[str, str]:
    root = root.resolve(strict=True)
    directories = {root / parent for name in targets for parent in PurePosixPath(name).parents}
    declared = {}
    for directory in sorted(directories):
        requirements = _manifest(directory / "requirements.txt").splitlines()
        requirements += _project_requirements(directory / "pyproject.toml")
        for requirement in requirements:
            if match := _REQUIREMENT.match(requirement):
                distribution = re.sub(r"[-_.]+", "-", match[1]).lower()
                name = _ALIASES.get(distribution, distribution.replace("-", "_"))
                if name.isidentifier() and not any(
                    (local / f"{name}.py").is_file() or (local / name).is_dir()
                    for local in directories
                ):
                    declared[name] = distribution
                if len(declared) == _MAX_DECLARED_IMPORTS:
                    return declared
    return declared


def project_folders(root: Path, targets: list[str]) -> list[str]:
    """Folders a project's tests can import from besides the repository root.

    Covers the usual layouts: packages under src/, and a project in a folder of its own.
    """
    root = root.resolve(strict=True)
    folders = []
    for target in targets:
        path = PurePosixPath(target)
        for child, parent in zip(path.parents, path.parents[1:], strict=False):
            if child.name in {"test", "tests"} or any(
                (root / parent / name).is_file() for name in _PROJECT_FILES
            ):
                folders += [parent, parent / "src"]
        folders.append(PurePosixPath("src"))
    return [
        f"/workspace/{folder}"
        for folder in dict.fromkeys(folders)
        if folder != PurePosixPath(".") and (root / folder).is_dir()
    ]


def has_conftest(root: Path, targets: list[str]) -> bool:
    parents = {parent for target in targets for parent in PurePosixPath(target).parents}
    return any((root / parent / "conftest.py").is_file() for parent in parents)


def conftest_needs_more(exit_code: int | None, output: str) -> bool:
    """Whether a failure came from conftest.py itself, before any test could fail.

    Shared fixtures often need a service or package the offline runner does not have. A name
    that conftest.py can no longer import is different: the change most likely renamed it.
    """
    if exit_code == _SETUP_ONLY_EXIT:
        return True
    return (
        exit_code == 4  # pytest.ExitCode.USAGE_ERROR
        and _CONFTEST_ERROR in output
        and "ImportError: cannot import name" not in output
    )


def conftest_unavailable_reason(output: str, declared: dict[str, str]) -> str | None:
    """Name the declared dependency that conftest.py needs and the offline runner lacks."""
    _, found, trace = output.partition(_CONFTEST_ERROR)
    missing = re.search(r"(?m)^E\s+ModuleNotFoundError: No module named '(\w+)", trace)
    if not found or not missing or missing[1] not in declared:
        return None
    return f"conftest.py needs {declared[missing[1]]}, which the offline runner lacks."


def python_unavailable_reason(
    exit_code: int | None, output: str, declared: dict[str, str]
) -> str | None:
    if exit_code == 5:  # pytest.ExitCode.NO_TESTS_COLLECTED
        return "Pytest collected no tests from the approved files."
    if exit_code == _ALL_SKIPPED_EXIT:
        return "Every test was skipped, so nothing was checked."
    if exit_code != _MISSING_EXIT:
        return None
    line = output.rstrip().rpartition("\n")[2]
    if not line.startswith(_MISSING_PREFIX):
        return None
    try:
        modules = json.loads(line[len(_MISSING_PREFIX) :])
    except ValueError:
        return None
    if (
        not isinstance(modules, list)
        or not modules
        or any(not isinstance(name, str) or name not in declared for name in modules)
    ):
        return None
    dependencies = ", ".join(sorted({declared[name] for name in modules}))
    return f"Pytest could not collect tests because the offline runner lacks: {dependencies}."
