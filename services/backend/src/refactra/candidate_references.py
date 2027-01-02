"""Bounded read-only Python source from the pinned candidate workspace: files the approved plan
names or tests without editing them, and files that the shown source imports."""

import ast
import json
import os
import re
import warnings
from collections import deque
from itertools import islice
from pathlib import Path, PurePosixPath

from refactra.python_symbols import MAX_NODES_PER_FILE, python_import_module
from refactra.repository_content import contains_secret
from refactra.repository_selection import is_excluded_source_path
from refactra.repository_snapshot import MAX_FILES

MAX_REFERENCE_FILES = 4
MAX_REFERENCE_BYTES = 4800
MAX_NAMED_BYTES = 16_000  # Tests need to see the whole module they cover.


def _import_paths(path: PurePosixPath, text: str):
    if path.suffix != ".py":
        return
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return
    for node in islice(ast.walk(tree), MAX_NODES_PER_FILE):
        if isinstance(node, ast.Import):
            yield from (PurePosixPath(*alias.name.split(".")) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = python_import_module(path, node)
            if module is not None and module.parts:
                yield module
                if node.module is None:
                    yield from (module / alias.name for alias in node.names if alias.name != "*")


def _eligible(path: str, editable: set[str]) -> bool:
    parts = path.split("/")
    ref = PurePosixPath(path)
    return (
        path not in editable
        and len(path) <= 1024
        and path.isprintable()
        and all(part and part not in {".", ".."} for part in parts)
        and not any(character in path for character in "\\:\0")
        and ref.suffix == ".py"
        and not is_excluded_source_path(ref)
    )


def _safe_text(text: str) -> bool:
    return bool(text and "\0" not in text and not contains_secret(text))


def is_pytest_file(path: str) -> bool:
    file = PurePosixPath(path)
    return file.suffix == ".py" and (file.stem.startswith("test_") or file.stem.endswith("_test"))


def _named_files(plan: dict) -> set[str]:
    """Python files the plan mentions, by path or name. A test_cart.py also stands for cart.py."""
    # Starting only where a name can begin keeps a long run without .py from being read again
    # from each of its characters.
    names = r"(?<![\w./-])[\w./-]+\.py\b"
    named = set(re.findall(names, json.dumps(plan, ensure_ascii=False)))
    for change in plan["changes"]:
        if is_pytest_file(change["path"]):
            stem = PurePosixPath(change["path"]).stem
            named.add(stem.removeprefix("test_").removesuffix("_test") + ".py")
    return named


def _find_named(root: Path, plan: dict, editable: set[str]) -> list[str]:
    """The repository's files that the plan names, those nearest to its edits first."""
    named = _named_files(plan)
    names = {PurePosixPath(path).name for path in named}
    found, seen = [], 0
    for folder, folders, files in os.walk(root):
        folders.sort()
        seen += len(files)
        if seen > MAX_FILES:
            break
        for name in names.intersection(files):
            path = Path(folder, name).relative_to(root).as_posix()
            if _eligible(path, editable):
                found.append(path)
    # A bare utils.py can match several files. A full path elsewhere in the plan settles it.
    exact = {PurePosixPath(path).name for path in found if path in named}
    found = [path for path in found if path in named or PurePosixPath(path).name not in exact]

    def order(path: str):
        shared = max(len(os.path.commonprefix([path, edited])) for edited in editable)
        return path not in named, -shared, path

    return sorted(found, key=order)


def _reference_paths(source: dict[str, str]):
    for path, text in source.items():
        for module in _import_paths(PurePosixPath(path), text):
            yield module / "__init__.py", module.with_suffix(".py")


def collect_candidate_references(
    root: Path, source: dict[str, str], editable: set[str], plan: dict
) -> dict[str, str]:
    result, seen = {}, set()
    remaining = {"named": MAX_NAMED_BYTES, "imported": MAX_REFERENCE_BYTES}
    pending = deque(((PurePosixPath(path),), "named") for path in _find_named(root, plan, editable))
    pending.extend((alternatives, "imported") for alternatives in _reference_paths(source))
    while pending:
        alternatives, why = pending.popleft()
        if alternatives in seen:
            continue
        seen.add(alternatives)
        for ref in alternatives:
            key = ref.as_posix()
            if key in result:
                break
            if not _eligible(key, editable):
                continue
            target = root / ref
            try:
                if not target.is_file() or target.resolve() != target:
                    continue
                with target.open("rb") as file:
                    raw = file.read(remaining[why] + 1)
                if len(raw) > remaining[why]:
                    break
                content = raw.decode("utf-8")
            except (OSError, UnicodeError):
                continue
            if _safe_text(content):
                result[key] = content
                remaining[why] -= len(raw)
                if len(result) == MAX_REFERENCE_FILES:
                    return result
                pending.extend((paths, "imported") for paths in _reference_paths({key: content}))
            break
    return result


def valid_candidate_references(
    value: object, source: dict[str, str], editable: set[str], plan: dict
) -> bool:
    if not (
        isinstance(value, dict)
        and len(value) <= MAX_REFERENCE_FILES
        and all(
            _eligible(path, editable) and isinstance(text, str) and _safe_text(text)
            for path, text in value.items()
        )
        and sum(len(text.encode("utf-8")) for text in value.values())
        <= MAX_NAMED_BYTES + MAX_REFERENCE_BYTES
    ):
        return False
    names = {PurePosixPath(path).name for path in _named_files(plan)}
    remaining = {
        path: text for path, text in value.items() if PurePosixPath(path).name not in names
    }
    named = {path: text for path, text in value.items() if path not in remaining}
    pending = deque(_reference_paths(source | named))
    while remaining and pending:
        for ref in pending.popleft():
            key = ref.as_posix()
            if key in remaining:
                pending.extend(_reference_paths({key: remaining.pop(key)}))
                break
    return not remaining
