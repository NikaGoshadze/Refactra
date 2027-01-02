"""Save finished runs, and show one output folder or two side by side."""

import json
import re
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from .graders import GRADES

USAGE = ("calls", "input_tokens", "output_tokens", "cost_usd", "seconds")


def save(folder: Path, record: dict) -> None:
    name = re.sub(r"[^a-z0-9]+", "-", f"{record['task']} {record['label']}".lower())
    text = json.dumps(record, ensure_ascii=False, indent=2, default=str)
    (folder / f"{name}.json").write_text(text + "\n", encoding="utf-8")


def load(folder: Path) -> list[dict]:
    files = sorted(folder.glob("*.json"))
    if not files:
        raise SystemExit(f"{folder} holds no saved runs.")
    return [json.loads(file.read_text(encoding="utf-8")) for file in files]


def _table(header: list[str], rows: list[list[str]]) -> str:
    def line(cells):
        return "| " + " | ".join(str(cell).replace("|", "\\|") for cell in cells) + " |"

    return "\n".join([line(header), line(["---"] * len(header)), *map(line, rows)])


def _score(records: list[dict], grade: str) -> str:
    """How many of the runs with an answer are good, such as 2/3."""
    known = [record["grades"].get(grade) for record in records]
    known = [value for value in known if value is not None]
    return f"{sum(known)}/{len(known)}" if known else "-"


def _usage(records: list[dict]) -> dict[str, Decimal]:
    return {
        name: sum((Decimal(str(r.get("usage", {}).get(name, 0))) for r in records), Decimal(0))
        for name in USAGE
    }


def _by_task(records: list[dict]) -> dict[str, list[dict]]:
    tasks = defaultdict(list)
    for record in records:
        tasks[record["task"]].append(record)
    return tasks


def _details(record: dict) -> list[str]:
    """Why a run scored lower than it could, one line per reason."""
    lines = [" ".join(record["reason"].split())[:300]] if record["reason"] else []
    for grade, value in record["grades"].items():
        if value is False and (evidence := record["evidence"].get(grade)):
            text = (
                evidence if isinstance(evidence, str) else json.dumps(evidence, ensure_ascii=False)
            )
            # Pytest names the failed tests at the end.
            lines.append(f"{GRADES[grade]}: no. {' '.join(text.split())[-300:]}")
    return lines


def summary(records: list[dict]) -> str:
    header = ["task", "runs", *GRADES, "tokens in", "tokens out", "cost", "seconds"]
    rows = []
    for task, runs in [*_by_task(records).items(), ("**total**", records)]:
        usage = _usage(runs)
        rows.append(
            [
                task,
                len(runs),
                *(_score(runs, grade) for grade in GRADES),
                int(usage["input_tokens"]),
                int(usage["output_tokens"]),
                f"${usage['cost_usd']:.4f}",
                f"{usage['seconds']:.0f}",
            ]
        )
    parts = [
        "# AI quality test",
        "Each score is good runs / runs that could be graded; `-` means none could.",
        _table(header, rows),
        "\n".join(f"- `{name}`: {meaning}" for name, meaning in GRADES.items()),
    ]
    notes = [
        f"- {record['task']}, {record['label']} ({record['outcome']}): {line}"
        for record in records
        for line in _details(record)
    ]
    if notes:
        parts += ["## What went wrong", "\n".join(notes)]
    return "\n\n".join(parts) + "\n"


def compare(old: list[dict], new: list[dict]) -> str:
    """Old and new scores per task. Only differences are written as `old > new`."""

    def both(before, after):
        return str(after) if before == after else f"{before} > {after}"

    old_tasks, new_tasks = _by_task(old), _by_task(new)
    rows = []
    for task in [*dict.fromkeys([*old_tasks, *new_tasks]), "**total**"]:
        before, after = (
            (old, new)
            if task == "**total**"
            else (old_tasks.get(task, []), new_tasks.get(task, []))
        )
        used, uses = _usage(before), _usage(after)
        rows.append(
            [
                task,
                both(len(before), len(after)),
                *(both(_score(before, grade), _score(after, grade)) for grade in GRADES),
                both(int(used["input_tokens"]), int(uses["input_tokens"])),
                both(int(used["output_tokens"]), int(uses["output_tokens"])),
                both(f"${used['cost_usd']:.4f}", f"${uses['cost_usd']:.4f}"),
            ]
        )
    return _table(["task", "runs", *GRADES, "tokens in", "tokens out", "cost"], rows) + "\n"
