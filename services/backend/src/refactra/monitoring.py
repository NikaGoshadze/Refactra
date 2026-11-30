"""Server health check that pushes an alert when something needs the owner.

Run every few minutes by deploy/refactra-monitor.timer on the production server:

    python -m refactra.monitoring

It checks that the public site answers, the worker is alive and its queue moves, the disk has
room, this month's model spending is below 80% of REFACTRA_MONTHLY_USD, and the nightly backup
succeeded recently. It sends a push notification to REFACTRA_ALERT_URL (an ntfy topic URL such
as https://ntfy.sh/<private topic>) only when the set of problems changes, so a lasting problem
alerts once and its resolution sends "all clear". Messages name the problem, never secrets,
user data or repository content.
"""

import json
import os
import shutil
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import httpx

from refactra.config import Settings
from refactra.db import make_engine, sessions
from refactra.usage_limits import UsageLimits, _now, month_start, monthly_cost
from refactra.worker_health import worker_status

DISK_ALERT_FRACTION = 0.85
BUDGET_ALERT_FRACTIONS = (Decimal("0.8"), Decimal("1"))
BACKUP_MAX_AGE = timedelta(hours=26)  # Nightly, with room for a slow run.
DEFAULT_BACKUP_MARKER = Path("/var/backups/refactra.last-success")
DEFAULT_STATE = Path("/var/lib/refactra-monitor/state.json")


@dataclass(frozen=True)
class Problem:
    key: str  # Stable identity, so a lasting problem alerts once.
    message: str


def check_site(url: str, client: httpx.Client) -> list[Problem]:
    try:
        response = client.get(url, timeout=10.0, follow_redirects=False)
    except httpx.HTTPError as error:
        return [Problem("site", f"The website did not answer at {url} ({type(error).__name__}).")]
    if response.status_code != 200:
        return [Problem("site", f"The website answered {response.status_code} at {url}.")]
    return []


def check_database(session_factory) -> list[Problem]:
    """Worker heartbeat, queue and spending, all read from PostgreSQL."""
    try:
        with session_factory() as session:
            worker = worker_status(session)
            limits = UsageLimits.from_env()
            spent = monthly_cost(session, month_start(_now(session)))
    except Exception as error:  # Any failure here means the database is unusable for the app.
        return [Problem("database", f"The database could not be read ({type(error).__name__}).")]
    problems = []
    if worker.status != "running":
        age = worker.heartbeat_age_seconds
        since = f" (last heartbeat {age // 60} min ago)" if age is not None else ""
        problems.append(Problem("worker", f"The worker is not running{since}."))
    elif worker.stalled:
        minutes = (worker.oldest_pending_seconds or 0) // 60
        problems.append(
            Problem("queue", f"Queued work has waited {minutes} min; the worker may be stuck.")
        )
    if limits.monthly_usd > 0:
        share = spent / limits.monthly_usd
        reached = [fraction for fraction in BUDGET_ALERT_FRACTIONS if share >= fraction]
        if reached:
            percent = int(share * 100)
            problems.append(
                Problem(
                    f"budget-{int(reached[-1] * 100)}",
                    f"Model spending this month is ${spent:.2f} of ${limits.monthly_usd:.2f} "
                    f"({percent}%).",
                )
            )
    return problems


def check_disk(path: str = "/") -> list[Problem]:
    usage = shutil.disk_usage(path)
    used = (usage.total - usage.free) / usage.total
    if used < DISK_ALERT_FRACTION:
        return []
    free_gb = usage.free / 1024**3
    return [Problem("disk", f"The disk is {used:.0%} full ({free_gb:.1f} GB free).")]


def check_backup(marker: Path, now: datetime) -> list[Problem]:
    try:
        finished = datetime.fromtimestamp(marker.stat().st_mtime, UTC)
    except OSError:
        return [Problem("backup", "No successful database backup has been recorded.")]
    if now - finished > BACKUP_MAX_AGE:
        hours = int((now - finished).total_seconds() // 3600)
        return [Problem("backup", f"The last successful database backup was {hours} h ago.")]
    return []


def alert_for(previous: set[str], problems: list[Problem]) -> dict[str, str] | None:
    """The notification to send for a change in problems, or None when nothing changed."""
    current = {problem.key for problem in problems}
    if current == previous:
        return None
    if not problems:
        return {
            "title": "Refactra: all clear",
            "body": "Every check passes again.",
            "tags": "white_check_mark",
            "priority": "default",
        }
    count = len(problems)
    return {
        "title": f"Refactra: {count} problem{'s' if count > 1 else ''}",
        "body": "\n".join(f"- {problem.message}" for problem in problems),
        "tags": "warning",
        "priority": "high",
    }


def send_alert(url: str, alert: dict[str, str], client: httpx.Client) -> None:
    response = client.post(
        url,
        content=alert["body"].encode(),
        headers={"Title": alert["title"], "Tags": alert["tags"], "Priority": alert["priority"]},
        timeout=10.0,
    )
    response.raise_for_status()


def run(
    *,
    session_factory,
    site_url: str,
    alert_url: str | None,
    state_path: Path,
    backup_marker: Path,
    client: httpx.Client,
    now: datetime,
    disk_path: str = "/",
) -> list[Problem]:
    problems = [
        *check_site(site_url, client),
        *check_database(session_factory),
        *check_disk(disk_path),
        *check_backup(backup_marker, now),
    ]
    try:
        previous = set(json.loads(state_path.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        previous = set()
    alert = alert_for(previous, problems)
    if alert is not None and alert_url:
        send_alert(alert_url, alert, client)  # A failure leaves the state, so it retries.
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(sorted(p.key for p in problems)), encoding="utf-8")
    return problems


def main() -> None:
    domain = os.environ.get("REFACTRA_DOMAIN", "").strip()
    if not domain:
        raise SystemExit("REFACTRA_DOMAIN must be set.")
    alert_url = os.environ.get("REFACTRA_ALERT_URL", "").strip() or None
    if alert_url and not alert_url.startswith("https://"):
        raise SystemExit("REFACTRA_ALERT_URL must be an https:// URL.")
    engine = make_engine(Settings.from_env().database_url)
    try:
        with httpx.Client(trust_env=False) as client:
            problems = run(
                session_factory=sessions(engine),
                site_url=f"https://{domain}/sign-in",
                alert_url=alert_url,
                state_path=Path(os.environ.get("REFACTRA_MONITOR_STATE", DEFAULT_STATE)),
                backup_marker=Path(os.environ.get("REFACTRA_BACKUP_MARKER", DEFAULT_BACKUP_MARKER)),
                client=client,
                now=datetime.now(UTC),
            )
    except httpx.HTTPError as error:
        print(f"The alert could not be sent ({type(error).__name__}).", file=sys.stderr)
        raise SystemExit(1) from None
    finally:
        engine.dispose()
    for problem in problems:
        print(problem.message)
    if not problems:
        print("All checks pass.")


if __name__ == "__main__":
    main()
