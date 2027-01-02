"""Automatic grades for one finished run. Every grade reads the same way: True is good, False is
bad, and None means it could not be told, for example because the run stopped or Docker is off."""

import ast
import json
import re
import subprocess
import sys
from collections.abc import Iterator, Mapping
from difflib import SequenceMatcher
from pathlib import Path
from tempfile import TemporaryDirectory

from refactra.candidate_request import is_pytest_file
from refactra.refactoring_plan import ValidationCheck
from refactra.repository_validation import ValidationResult, validate_candidate
from refactra.repository_workspace import ApprovedWorkspace

Files = Mapping[str, bytes]
GRADES = {
    "ready": "reached a result to review",
    "hidden_tests": "hidden tests pass",
    "tests_pass": "the plan's tests pass in the end",
    "tests_first_try": "they passed without a repair",
    "tests_notice": "generated tests notice a changed message",
    "real_change": "the code changed, not only comments or spacing",
    "text_kept": "no existing text reworded or deleted",
    "names_defined": "no new undefined names",
    "no_claims": "the PR text does not claim checks",
}
# Statements about checks the model cannot have run, and headings that announce them.
CLAIM = re.compile(
    r"(?im)\b(?:verified|confirmed|tested|reviewed"
    r"|(?:tests?|checks?) (?:all |now )?pass(?:ed|es|ing)?|ran (?:all |the )?(?:tests?|checks?))\b"
    r"|^(?:[-*] )?checked\b|\bhow (?:it|this) was checked\b"
    r"|^#+ .*\b(?:check(?:s|ed)?|validation|verification|testing)\b.*$"
)
CHANGED_MESSAGE = b'"Changed by the quality test"'


def grade(record: dict, before: Files, after: Files | None, hidden: Path) -> dict:
    """Grades and their evidence. `after` is the tree of the prepared commit, if there is one."""
    grades = dict.fromkeys(GRADES)
    evidence = {}
    grades["ready"] = after is not None
    if record["repair"]:
        grades["tests_first_try"] = False
    if after is None:
        return {"grades": grades, "evidence": evidence}
    changed = [path for path in sorted({*before, *after}) if before.get(path) != after.get(path)]
    tests = [path for path in changed if path in after and is_pytest_file(path)]

    ran = [
        check["status"] == "PASSED"
        for check in record["checks"]
        if check["check_id"].startswith("python.") and check["status"] in {"PASSED", "FAILED"}
    ]
    if ran:
        grades["tests_pass"] = all(ran)
        grades["tests_first_try"] = all(ran) and not record["repair"]

    test_file = hidden / f"{record['task']}.py"
    if test_file.is_file():
        result = run_in_sandbox(after | hidden_files(before, test_file), ["hidden/test_hidden.py"])
        grades["hidden_tests"] = passed(result)
        if not grades["hidden_tests"]:
            evidence["hidden_tests"] = result.reason or result.output[-4000:]

    if grades["tests_pass"] and tests and (message := change_message(before, after, changed)):
        path, line, text, source = message
        result = passed(run_in_sandbox(after | {path: source}, tests))
        grades["tests_notice"] = None if result is None else not result
        evidence["tests_notice"] = f"{path}:{line} {text}"

    grades["real_change"] = any(
        parsed(path, before.get(path, b"")) != parsed(path, after.get(path, b""))
        for path in changed
    )
    if (rewordings := record["review"].get("text_changes")) is not None:
        grades["text_kept"] = not rewordings
        evidence["text_kept"] = rewordings
    undefined = undefined_names(after, changed) - undefined_names(before, changed)
    grades["names_defined"] = not undefined
    evidence["names_defined"] = sorted(undefined)
    claims = check_claims(record["publication"], record["pull_request"])
    grades["no_claims"] = None if claims is None else not claims
    evidence["no_claims"] = claims
    return {"grades": grades, "evidence": evidence}


def hidden_files(before: Files, test_file: Path) -> dict[str, bytes]:
    """The hidden tests beside the result, with the Python files as they were to compare with."""
    return {
        "hidden/test_hidden.py": test_file.read_bytes(),
        "hidden/fakes.py": (test_file.parent / "fakes.py").read_bytes(),
        **{f"hidden/original/{path}": before[path] for path in before if path.endswith(".py")},
    }


def run_in_sandbox(files: Files, tests: list[str]) -> ValidationResult:
    """Run pytest files over a source tree in the sandbox that runs the pipeline's checks."""
    with TemporaryDirectory(prefix="refactra-quality-") as directory:
        root = Path(directory) / "source"
        write_files(root, files)
        root.chmod(0o755)  # The sandbox user is not the owner.
        check = ValidationCheck(
            check_id="python.pytest", paths=tests, required=True, criteria_ids=["AC1"]
        )
        workspace = ApprovedWorkspace(root, "0" * 40, 1, "0" * 64, len(files), (), (check,))
        return validate_candidate(workspace)[0]


def write_files(root: Path, files: Files) -> None:
    for path, data in files.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)


def passed(result: ValidationResult) -> bool | None:
    return {"PASSED": True, "FAILED": False}.get(result.status)


def _without_docstrings(tree: ast.Module) -> ast.Module:
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if ast.get_docstring(node, clean=False) is not None:
                del node.body[0]
    return tree


def parsed(path: str, source: bytes) -> str | list[bytes]:
    """Python as parsed, without comments and docstrings; other text without its spacing."""
    if path.endswith(".py"):
        try:
            return ast.dump(_without_docstrings(ast.parse(source)))
        except (SyntaxError, ValueError):
            pass
    return source.split()


def _changed_lines(before: bytes, after: bytes) -> set[int]:
    matcher = SequenceMatcher(None, before.splitlines(), after.splitlines(), autojunk=False)
    return {
        line + 1
        for kind, _, _, start, end in matcher.get_opcodes()
        if kind in {"replace", "insert"}
        for line in range(start, end)
    }


def _blocks(statements: list[ast.stmt]) -> Iterator[ast.stmt]:
    """Functions, methods and other statements; a change in one method is not one in its class."""
    for statement in statements:
        if isinstance(statement, ast.ClassDef):
            yield from _blocks(statement.body)
        else:
            yield statement


def _strings(node: ast.AST) -> Iterator[ast.Constant | ast.JoinedStr]:
    """Constants and f-strings, without the pieces inside an f-string."""
    if isinstance(node, (ast.Constant, ast.JoinedStr)):
        yield node
    else:
        for child in ast.iter_child_nodes(node):
            yield from _strings(child)


def _message(node: ast.Constant | ast.JoinedStr) -> str | None:
    """The text of a string that reads like a message: some words, not a key or a name."""
    parts = node.values if isinstance(node, ast.JoinedStr) else [node]
    values = [part.value for part in parts if isinstance(part, ast.Constant)]
    text = "".join(value for value in values if isinstance(value, str))
    words = len(text) >= 10 and " " in text.strip() and any(map(str.isalpha, text))
    return text if words else None


def change_message(
    before: Files, after: Files, changed: list[str]
) -> tuple[str, int, str, bytes] | None:
    """One message in the edited code, and its module with other words in its place.

    Prefers a message on a changed line, then one in a function with a changed line. Every copy of
    the message in the module changes, since a test may reach any of them.
    """
    found = []
    for path in changed:
        if path not in after or not path.endswith(".py") or is_pytest_file(path):
            continue
        try:
            tree = _without_docstrings(ast.parse(after[path]))
        except (SyntaxError, ValueError):
            continue
        lines = _changed_lines(before.get(path, b""), after[path])
        for block in _blocks(tree.body):
            if lines.isdisjoint(range(block.lineno, block.end_lineno + 1)):
                continue
            for node in _strings(block):
                if _message(node):
                    untouched = lines.isdisjoint(range(node.lineno, node.end_lineno + 1))
                    found.append((untouched, path, node.lineno, node, tree))
    if not found:
        return None
    _, path, line, chosen, tree = min(found, key=lambda item: item[:3])
    # Columns count UTF-8 bytes, so the edit works on bytes, last place first.
    starts = [0]
    for row in after[path].splitlines(keepends=True):
        starts.append(starts[-1] + len(row))
    source = after[path]
    copies = [node for node in _strings(tree) if ast.dump(node) == ast.dump(chosen)]
    for node in sorted(copies, key=lambda node: (node.lineno, node.col_offset), reverse=True):
        start = starts[node.lineno - 1] + node.col_offset
        end = starts[node.end_lineno - 1] + node.end_col_offset
        source = source[:start] + CHANGED_MESSAGE + source[end:]
    return path, line, _message(chosen), source


def undefined_names(files: Files, changed: list[str]) -> set[str]:
    """Names Ruff cannot resolve (F821), and files it cannot parse."""
    python = {path: files[path] for path in changed if path in files and path.endswith(".py")}
    with TemporaryDirectory(prefix="refactra-quality-") as directory:
        root = Path(directory).resolve()
        write_files(root, python)
        options = ["--isolated", "--no-cache", "--target-version", "py312"]
        options += ["--select", "F821", "--output-format", "json"]
        done = subprocess.run(
            [sys.executable, "-m", "ruff", "check", *options, str(root)],
            capture_output=True,
            encoding="utf-8",
        )
        if done.returncode not in (0, 1):
            raise RuntimeError(f"Ruff could not check the changed files: {done.stderr[:500]}")
        return {
            f"{Path(item['filename']).relative_to(root).as_posix()}: {item['message']}"
            for item in json.loads(done.stdout)
        }


def check_claims(publication: dict | None, pull_request: dict | None) -> list[str] | None:
    """Phrases in the model's own PR text that claim checks.

    Only lines that reach the pull request count, so a claim Refactra removes is no longer one,
    and the sections Refactra writes itself never are.
    """
    if not publication or not pull_request:
        return None
    sent = "\n".join(str(text) for text in pull_request.values())
    written = [text for name, text in publication.items() if name != "branch_slug"]
    kept = [line for text in written for line in text.splitlines() if line in sent]
    return [match[0].strip() for match in CLAIM.finditer("\n".join(kept))]
