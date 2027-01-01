"""Remove what a killed worker left behind: Git containers and temporary source folders.

A worker removes both itself, unless it is killed first: by a power cut, a lack of memory or the
end of systemd's stop timeout. The folders then still hold repository source, and the settings of
a Git container hold a GitHub token that is valid for up to an hour.
"""

import os
import re
import shutil
from pathlib import Path
from tempfile import gettempdir
from time import time

from refactra.archive_isolation import INSTANCE_LABEL, isolation_mode
from refactra.diagnostics import workflow_log
from refactra.repository_validation import (
    RepositoryValidationError,
    _docker,
    validation_instance,
)

# The TemporaryDirectory prefixes this code uses in each folder, with the eight characters that
# tempfile adds. Prepared commits (<run id>-r1) and everything else never match.
_IN_TEMP = re.compile(r"refactra-(?:workspace|push|python-cache)-[a-z0-9_]{8}")
_IN_ARTIFACTS = re.compile(r"refactra-(?:commit|rebuild)-[a-z0-9_]{8}")
# Well past the longest job (worker_health.MAX_JOB_SECONDS). The one-worker lock is per database,
# so a worker of another database could be using the same folder.
LEFTOVER_AGE_SECONDS = 2 * 3600


def remove_leftover_containers() -> int:
    """Remove this database's Git and archive containers. Only for a starting worker that holds
    the one-worker lock, when none of them can be in use."""
    if isolation_mode() != "docker":
        return 0
    try:
        listing = _docker(
            "ps", "--all", "--quiet", "--filter", f"label={INSTANCE_LABEL}={validation_instance()}"
        )
    except RepositoryValidationError:
        workflow_log("leftover_containers_skipped", warning=True, reason="docker_unavailable")
        return 0
    removed = 0
    for container in listing.split():
        try:
            _docker("rm", "-f", container)
            removed += 1
        except RepositoryValidationError:
            workflow_log("container_cleanup_failed", warning=True, container=container)
    if removed:
        workflow_log("leftover_containers_removed", removed=removed)
    return removed


def remove_leftover_folders(artifacts: Path) -> int:
    """Remove old temporary source folders from the worker's temp and artifact folders."""
    removed = 0
    for folder, names in ((Path(gettempdir()), _IN_TEMP), (artifacts, _IN_ARTIFACTS)):
        if _only_for_the_worker(folder):
            removed += _remove_old_folders(folder, names)
    if removed:
        workflow_log("leftover_folders_removed", removed=removed)
    return removed


def _only_for_the_worker(folder: Path) -> bool:
    """Whether systemd made this folder for the worker's unit. A developer's temp folder is shared
    with other programs, so nothing is removed there. systemd lists the unit's StateDirectory
    folders in STATE_DIRECTORY."""
    owned = filter(None, os.getenv("STATE_DIRECTORY", "").split(os.pathsep))
    return any(folder.resolve().is_relative_to(Path(item).resolve()) for item in owned)


def _remove_old_folders(folder: Path, names: re.Pattern[str]) -> int:
    removed = 0
    for item in folder.iterdir():
        # A link is never followed or removed: it could lead anywhere.
        if not names.fullmatch(item.name) or item.is_symlink() or item.is_junction():
            continue
        try:
            if item.is_dir() and item.stat().st_mtime < time() - LEFTOVER_AGE_SECONDS:
                shutil.rmtree(item)
                removed += 1
        except OSError as error:
            workflow_log(
                "leftover_folder_cleanup_failed", warning=True, error_type=type(error).__name__
            )
    return removed
