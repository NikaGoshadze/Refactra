"""python -m quality run | compare. See README.md."""

import argparse
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url

from refactra.db import make_engine, sessions
from refactra.openai_analysis import OpenAIAnalysisProvider

from . import report
from .answers import ANSWERS
from .runner import Job, Runner, Source, load_tasks, read_source

BACKEND = Path(__file__).resolve().parents[1]


def main() -> int:
    tasks = load_tasks()
    parser = argparse.ArgumentParser(prog="python -m quality", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run the tasks and grade the results")
    run.add_argument("--database", type=_database, required=True, help="created when missing")
    run.add_argument("--tasks", nargs="+", choices=tasks, default=list(tasks), metavar="TASK")
    run.add_argument("--rounds", type=int, default=1, help="runs per task")
    run.add_argument("--parallel", type=int, choices=(1, 2, 3), default=2)
    run.add_argument("--max-usd", type=Decimal, default=Decimal("0.50"))
    run.add_argument("--output", type=Path, help="a new folder; default .runtime/quality/<time>")
    run.add_argument("--ai-hub", type=Path, default=Path("D:/Desktop/AI-Hub"))
    run.add_argument("--dry-run", action="store_true", help="use prepared answers, free")
    compare = commands.add_parser("compare", help="show two output folders side by side")
    compare.add_argument("old", type=Path)
    compare.add_argument("new", type=Path)
    options = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if options.command == "compare":
        print(report.compare(report.load(options.old), report.load(options.new)), end="")
        return 0
    return run_tasks(options, {name: tasks[name] for name in options.tasks})


def _database(value: str) -> URL:
    """A worker on the same database would take over the runs, so the name must say it is ours."""
    url = make_url(value)
    if url.host not in {"127.0.0.1", "localhost"} or "quality" not in (url.database or ""):
        raise argparse.ArgumentTypeError("use a local database with 'quality' in its name")
    return url


def prepare_database(url: URL):
    server = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        query = text("SELECT 1 FROM pg_database WHERE datname = :name")
        if not connection.scalar(query, {"name": url.database}):
            connection.execute(text(f'CREATE DATABASE "{url.database}"'))
    server.dispose()
    engine = make_engine(url.render_as_string(hide_password=False))
    config = Config(str(BACKEND / "alembic.ini"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
    return engine


def make_jobs(options, tasks: dict[str, dict]) -> list[Job]:
    if options.dry_run:
        return [
            Job(tasks[answer.task], answer.name, answer.provider())
            for answer in ANSWERS
            if answer.task in tasks
        ]
    key = os.getenv("REFACTRA_OPENAI_API_KEY", "").strip()  # As the worker reads it.
    if not key:
        raise SystemExit("Set REFACTRA_OPENAI_API_KEY, or use --dry-run.")
    provider = OpenAIAnalysisProvider(key)
    # Round by round, so that reaching --max-usd leaves complete rounds.
    return [
        Job(task, f"round {number}", provider)
        for number in range(1, options.rounds + 1)
        for task in tasks.values()
    ]


def run_tasks(options, tasks: dict[str, dict]) -> int:
    jobs = make_jobs(options, tasks)
    name = f"{datetime.now():%Y%m%d-%H%M%S}{'-dry-run' if options.dry_run else ''}"
    output = options.output or BACKEND.parents[1] / ".runtime/quality" / name
    output.mkdir(parents=True)
    url = options.database.render_as_string(hide_password=False)
    os.environ["REFACTRA_DATABASE_URL"] = url  # The sandbox labels its containers by database.
    logging.getLogger("refactra").addHandler(logging.NullHandler())  # Runner collects the log.
    engine = prepare_database(options.database)
    records = []
    # A Git process can hold a file a moment longer on Windows.
    with TemporaryDirectory(prefix="refactra-quality-", ignore_cleanup_errors=True) as work:
        folder = Path(work)
        sources = {
            task_id: Source.create(number, folder / task_id, read_source(task, options.ai_hub))
            for number, (task_id, task) in enumerate(tasks.items(), start=1)
        }
        (folder / "results").mkdir()
        runner = Runner(sessions(engine), sources, folder / "results", options.max_usd)
        with runner.active(), ThreadPoolExecutor(options.parallel) as pool:
            for record in pool.map(runner.run, jobs):
                report.save(output, record)
                records.append(record)
                reason = f" ({record['reason']})" if record["reason"] else ""
                print(
                    f"{record['task']}, {record['label']}: {record['outcome']}{reason}", flush=True
                )
    engine.dispose()
    summary = report.summary(records)
    (output / "summary.md").write_text(summary, encoding="utf-8")
    print(f"\n{summary}\nSaved in {output.resolve()}")
    if options.dry_run:
        return report_surprises(records)
    return int(any(record["outcome"] == "tool error" for record in records))


def report_surprises(records: list[dict]) -> int:
    """A prepared answer must fail exactly the grades it was written to fail."""
    expected = {(answer.task, answer.name): answer.fails for answer in ANSWERS}
    surprises = 0
    for record in records:
        failed = {grade for grade, value in record["grades"].items() if value is False}
        if record["outcome"] == "tool error" or failed != expected[record["task"], record["label"]]:
            surprises += 1
            print(f"Unexpected grades for {record['task']}, {record['label']}: {sorted(failed)}")
    print("Every prepared answer got the grades it should." if not surprises else "")
    return int(bool(surprises))


if __name__ == "__main__":
    raise SystemExit(main())
