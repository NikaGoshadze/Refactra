"""Apply bounded, structured candidate edits to a freshly staged workspace."""

import ast
import json
import re
import tomllib
import warnings
from base64 import b64decode
from collections.abc import Iterator
from difflib import diff_bytes, unified_diff
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from refactra.environment_template import append_template_entries
from refactra.hidden_text import new_hidden_character
from refactra.publication_text import PublicationText
from refactra.python_calls import new_python_call_issue
from refactra.refactoring_plan import PlanPath, approved_file_operation, plan_edit_kind

if TYPE_CHECKING:
    from refactra.repository_workspace import ApprovedWorkspace


MAX_CANDIDATE_BYTES = 1024 * 1024
MAX_EDIT_FILE_BYTES = 64 * 1024
MAX_DIFF_BYTES = 200 * 1024


class CandidatePatchError(ValueError):
    """An operator-safe error without candidate contents."""


class CandidateEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)

    path: PlanPath
    action: Literal["CREATE", "MODIFY", "DELETE"]
    content: Annotated[str, Field(max_length=((MAX_EDIT_FILE_BYTES + 2) // 3) * 4)] | None


class CandidatePatch(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)

    base_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    plan_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    edits: list[CandidateEdit] = Field(min_length=1, max_length=10)
    # AI-written branch, commit and PR text; None for candidates saved before it existed.
    publication: PublicationText | None = None


def read_candidate_patch(path: Path) -> CandidatePatch:
    with path.open("rb") as candidate:
        raw = candidate.read(MAX_CANDIDATE_BYTES + 1)
    if len(raw) > MAX_CANDIDATE_BYTES:
        raise CandidatePatchError("The candidate JSON exceeds the 1 MiB limit.")
    try:
        return CandidatePatch.model_validate_json(raw)
    except ValidationError:
        raise CandidatePatchError("The candidate JSON does not match the patch format.") from None


def _diff_lines(path: str, before: bytes | None, after: bytes | None) -> Iterator[bytes]:
    old_name = b"/dev/null" if before is None else f"a/{path}".encode()
    new_name = b"/dev/null" if after is None else f"b/{path}".encode()
    if not before and not after:
        yield b"--- " + old_name + b"\n+++ " + new_name + b"\n"
        return
    for line in diff_bytes(
        unified_diff,
        (before or b"").splitlines(keepends=True),
        (after or b"").splitlines(keepends=True),
        fromfile=old_name,
        tofile=new_name,
    ):
        yield line if line.endswith(b"\n") else line + b"\n\\ No newline at end of file\n"


def syntax_problem(path: PurePosixPath, text: str) -> str | None:
    """Say where a JSON, TOML or Python file cannot be read; None for a valid or other file."""
    try:
        # TypeScript allows comments in its own configuration files.
        if path.suffix == ".json" and not path.name.startswith(("tsconfig", "jsconfig")):
            json.loads(text)
        elif path.suffix == ".toml":
            tomllib.loads(text)
        elif path.suffix == ".py":
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", SyntaxWarning)
                ast.parse(text)
    except SyntaxError as error:
        return f"{path}:{error.lineno} is not valid Python: {error.msg}."
    except json.JSONDecodeError as error:
        return f"{path}:{error.lineno} is not valid JSON: {error.msg}."
    except (ValueError, RecursionError):
        return f"{path} is not valid {path.suffix[1:].upper()}."
    return None


def apply_candidate_patch(workspace: "ApprovedWorkspace", candidate: CandidatePatch) -> bytes:
    """Preflight the complete patch, then write only inside the disposable workspace."""
    if (candidate.base_sha, candidate.plan_sha256) != (workspace.base_sha, workspace.sha256):
        raise CandidatePatchError(
            "The candidate must target the approved commit and plan checksum."
        )
    approved = {change.path: change.action for change in workspace.changes}
    proposed = {edit.path: edit.action for edit in candidate.edits}
    if len(proposed) != len(candidate.edits) or proposed != approved:
        raise CandidatePatchError(
            "The candidate must match the approved file paths and actions exactly."
        )

    root = workspace.root.resolve(strict=True)
    operation = approved_file_operation(workspace.changes, workspace.validation_checks)
    writes: list[tuple[Path, str, bytes | None]] = []
    diff = bytearray()
    for edit in sorted(candidate.edits, key=lambda item: item.path):
        kind = plan_edit_kind(edit.path, edit.action)
        destination = root.joinpath(*PurePosixPath(edit.path).parts)
        if (
            not destination.is_relative_to(root)
            or destination.is_symlink()
            or destination.resolve() != destination
        ):
            raise CandidatePatchError("The workspace contains a redirected path.")
        if (edit.action == "DELETE") != (edit.content is None):
            raise CandidatePatchError(
                "Create and modify require text content. Delete requires null."
            )

        before = None
        if edit.action == "CREATE":
            if destination.exists():
                raise CandidatePatchError("An approved create targets an existing path.")
        else:
            if not destination.is_file() or destination.stat().st_nlink != 1:
                raise CandidatePatchError(
                    "An approved edit targets a missing, linked, or non-regular file."
                )
            if kind == "env_delete":
                before = b""
            else:
                with destination.open("rb") as source:
                    before = source.read(MAX_EDIT_FILE_BYTES + 1)
        if operation == "asset_replace":
            try:
                after = b64decode(edit.content or "", validate=True)
            except ValueError:
                raise CandidatePatchError("The replacement asset is invalid.") from None
            if (
                not after
                or len(after) > MAX_EDIT_FILE_BYTES
                or len(before or b"") > MAX_EDIT_FILE_BYTES
            ):
                raise CandidatePatchError("Asset replacements must use bounded file contents.")
            if before == after:
                raise CandidatePatchError("The supplied asset must change the file.")
            diff.extend(
                f"Replace binary file {edit.path}\n"
                f"Before SHA-256 {sha256(before or b'').hexdigest()}\n"
                f"After SHA-256 {sha256(after).hexdigest()}\n".encode()
            )
            writes.append((destination, edit.action, after))
            continue
        try:
            after = edit.content.encode("utf-8") if edit.content is not None else None
            for content in (before, after):
                if content is not None:
                    if len(content) > MAX_EDIT_FILE_BYTES or b"\0" in content:
                        raise CandidatePatchError("Edited files must be text and at most 64 KiB.")
                    content.decode("utf-8")
        except UnicodeError:
            raise CandidatePatchError("Edited files must use UTF-8.") from None
        if kind == "env_template" and edit.action == "MODIFY":
            try:
                after = append_template_entries(before or b"", after or b"")
            except ValueError as error:
                raise CandidatePatchError(str(error)) from None
        elif kind == "env_template":
            entries = [line for line in (after or b"").splitlines() if line.strip()]
            if not entries or any(
                not re.fullmatch(rb"[A-Za-z_][A-Za-z0-9_]*=", line) for line in entries
            ):
                raise CandidatePatchError(
                    "Environment templates must contain names with empty values."
                )
        if before == after:
            continue
        for line in _diff_lines(edit.path, before, after):
            if len(diff) + len(line) > MAX_DIFF_BYTES:
                raise CandidatePatchError("The review diff exceeds the 200 KiB limit.")
            diff.extend(line)
        writes.append((destination, edit.action, after))
        old_text = before.decode() if before is not None else None
        if after is not None and (
            hidden := new_hidden_character(edit.path, old_text, after.decode())
        ):
            raise CandidatePatchError(hidden)
        path = PurePosixPath(edit.path)
        if after is not None and (problem := syntax_problem(path, after.decode())):
            # Code for another Python version may not have been readable before either.
            old = before is not None and path.suffix == ".py"
            if not (old and syntax_problem(path, before.decode())):
                raise CandidatePatchError(problem)

    if not writes:
        raise CandidatePatchError("The approved candidate made no changes.")

    python_edits = {
        PurePosixPath(destination.relative_to(root).as_posix()): data
        for destination, _, data in writes
        if destination.suffix == ".py"
    }
    if python_edits and (issue := new_python_call_issue(root, python_edits)):
        raise CandidatePatchError(issue)

    for destination, action, data in writes:
        if data is None:
            destination.unlink()
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            with destination.open("xb" if action == "CREATE" else "wb") as output:
                output.write(data)
    return bytes(diff)
