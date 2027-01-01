"""Internal structured input checkpoint. Callers authorize access before fetching source."""

import json
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import PurePosixPath
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from refactra.models import Run, RunAnalysisContext, RunEvent
from refactra.python_symbols import inspect_python_symbols
from refactra.repository_content import retrieve_selected_content
from refactra.repository_inventory import inventory_snapshot
from refactra.repository_selection import select_task_files
from refactra.repository_snapshot import SourceSnapshot

FORMAT = "analysis-context-v1"
MAX_CONTEXT_BYTES = 2 * 1024 * 1024
COMPACT_SOURCE_CHARS = 2400
# For larger repositories, whose function index and file list alone can pass the request limit:
# characters kept of each file, of all function names and of all paths.
_CONDENSED = ((6000, 6000, 8000), (COMPACT_SOURCE_CHARS, 6000, 8000), (1200, 2000, 2000))


@dataclass(frozen=True)
class PreparedAnalysisContext:
    run_id: UUID
    document: bytes = field(repr=False)


def _encode(payload: dict) -> bytes:
    document = json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False).encode(
        "utf-8"
    )
    if len(document) > MAX_CONTEXT_BYTES:
        raise ValueError("Analysis context exceeds the 2 MiB storage limit.")
    return document


def _require_run(run: Run | None, run_id: UUID, payload: dict) -> None:
    if (
        run is None
        or not isinstance(run_id, UUID)
        or not isinstance(payload, dict)
        or run.workflow_version != "repository-v0.1"
        or payload.get("schema_version") != FORMAT
        or payload.get("run_id") != str(run_id)
        or payload.get("repository_id") != run.github_repository_id
        or payload.get("base_sha") != run.base_sha
        or payload.get("task_text") != run.task_text
    ):
        raise ValueError("Analysis context must match the persisted repository run.")


def prepare_analysis_context(run: Run, snapshot: SourceSnapshot) -> PreparedAnalysisContext:
    """Compute outside the write transaction; source stays in bounded, policy-checked data."""
    identity = {
        "schema_version": FORMAT,
        "run_id": str(run.id),
        "repository_id": snapshot.repository_id,
        "base_sha": snapshot.commit_sha,
        "task_text": run.task_text,
    }
    _require_run(run, run.id, identity)
    inventory = inventory_snapshot(snapshot)
    selection = select_task_files(snapshot, inventory, run.task_text)
    content = retrieve_selected_content(snapshot, selection)
    payload = identity | {
        "inventory": asdict(inventory),
        "selection": asdict(selection),
        "content": asdict(content),
        "python": asdict(inspect_python_symbols(content)),
    }
    return PreparedAnalysisContext(run.id, _encode(payload))


def save_analysis_context(session: Session, context: PreparedAnalysisContext) -> None:
    """Caller commits/rolls back context and event together; identical retries add no event."""
    if len(context.document) > MAX_CONTEXT_BYTES:
        raise ValueError("Analysis context exceeds the 2 MiB storage limit.")
    payload = json.loads(context.document)
    run = session.scalar(select(Run).where(Run.id == context.run_id).with_for_update())
    _require_run(run, context.run_id, payload)
    existing = session.get(RunAnalysisContext, context.run_id)
    if existing is not None:
        if existing.payload != payload:
            raise ValueError("A different analysis context is already saved for this run.")
        return
    session.add(RunAnalysisContext(run_id=context.run_id, payload=payload))
    session.add(
        RunEvent(
            run_id=context.run_id,
            event_type="ANALYSIS_CONTEXT_SAVED",
            payload={"schema_version": FORMAT, "size_bytes": len(context.document)},
        )
    )
    session.flush()


def load_analysis_context(session: Session, run_id: UUID) -> PreparedAnalysisContext | None:
    """Resume from saved data without fetching GitHub or recomputing inspection."""
    stored = session.get(RunAnalysisContext, run_id)
    if stored is None:
        return None
    _require_run(session.get(Run, run_id), run_id, stored.payload)
    return PreparedAnalysisContext(run_id, _encode(stored.payload))


def smaller_contexts(context: PreparedAnalysisContext) -> Iterator[PreparedAnalysisContext]:
    """Ever shorter versions of a context that is over a limit. They depend on the context alone,
    so a reservation can tell that the one sent belongs to the saved context."""
    last = context.document
    for condense in (None, *_CONDENSED):
        payload = json.loads(context.document)
        _shorten_sources(payload, condense[0] if condense else COMPACT_SOURCE_CHARS)
        if condense:
            _outline_python(payload, condense[1])
            _keep_nearest_paths(payload, condense[2])
        document = _encode(payload)
        if len(document) < len(last):
            last = document
            yield PreparedAnalysisContext(context.run_id, document)


def _outline_python(payload: dict, limit: int) -> None:
    """Name only what the shortened files no longer show, one short line for each function."""
    indexes = {index["path"]: index for index in payload["python"]["files"]}
    outline = {}
    for source in payload["content"]["files"]:
        if not source.get("excerpt") or source["path"] not in indexes:
            continue
        lines = []
        for symbol in indexes[source["path"]]["symbols"]:
            line = f"{symbol['qualified_name']} {symbol['start_line']}-{symbol['end_line']}"
            if symbol["end_line"] > source["end_line"] and len(line) <= limit:
                lines.append(line)
                limit -= len(line)
        outline[source["path"]] = lines
    payload["python"] = {"functions_and_classes_after_the_excerpts": outline}


def _keep_nearest_paths(payload: dict, limit: int) -> None:
    """List the files the request names and those nearest to the selected ones."""
    inventory = payload["inventory"]
    selected = {source["path"] for source in payload["selection"]["files"]}
    folders = [PurePosixPath(path).parent.parts for path in sorted(selected)]
    words = json.dumps(
        [payload.get(key) for key in ("task_text", "original_request", "reviewer_feedback")],
        ensure_ascii=False,
    )
    settings = {*inventory["manifest_paths"], *inventory["configuration_paths"]}

    def distance(path: str):
        file = PurePosixPath(path)
        if path in selected or file.name in words:
            return (0, path not in selected, path)
        steps = []
        for folder in folders:
            shared = 0
            for ours, theirs in zip(file.parent.parts, folder, strict=False):
                if ours != theirs:
                    break
                shared += 1
            steps.append(len(file.parent.parts) + len(folder) - 2 * shared)
        return (1 if path in settings else 2, min(steps, default=len(file.parts)), path)

    kept = set()
    for path in sorted(inventory["file_paths"], key=distance):
        if len(path) > limit:
            break
        kept.add(path)
        limit -= len(path)
    inventory.pop("text_paths")  # The same files again, apart from images and the like.
    omitted = len(inventory["file_paths"]) - len(kept)
    for name, value in inventory.items():
        if name == "manifests":
            inventory[name] = [item for item in value if item["path"] in kept]
        elif name == "file_paths" or name.endswith(("_paths", "_candidates")):
            inventory[name] = [path for path in value if path in kept]
    if omitted:
        inventory["unlisted"] = f"{omitted} more files exist that are not listed here."


def _shorten_sources(payload: dict, limit: int) -> None:
    """Keep the start of each file, without dropping requests or pinned file identities."""
    for source in payload["content"]["files"]:
        original = source["text"]
        if len(original) <= limit:
            continue
        prefix = original[:limit]
        last_break = prefix.rfind("\n")
        if last_break > 0:
            prefix = prefix[: last_break + 1]
        source.update(
            text=prefix,
            end_line=source["start_line"] + len(prefix.splitlines()) - 1,
            size_bytes=len(prefix.encode("utf-8")),
            excerpt=True,
        )
    payload["content"]["total_bytes"] = sum(f["size_bytes"] for f in payload["content"]["files"])
    if len(payload.get("saved_analysis", "")) > COMPACT_SOURCE_CHARS:
        payload["saved_analysis"] = payload["saved_analysis"][:COMPACT_SOURCE_CHARS] + "\n[Excerpt]"
