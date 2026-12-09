"""Advance main to the signed merge of a narrowly scoped, tested Dependabot PR."""

import base64
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

BOT = "dependabot[bot]"
LOCKFILE = "services/backend/uv.lock"
PATCH_PACKAGES = {"fastapi", "pytest", "ruff"}
CI_JOBS = {
    "Detect website-only changes",
    "Backend lint and tests",
    "Web lint, build and proxy tests",
    "Docker validation and full-stack smoke",
}


class ReviewRequired(Exception):
    """The PR needs a human decision or a fresh CI run."""


def require(condition, reason):
    if not condition:
        raise ReviewRequired(reason)


def api(path, method="GET", **fields):
    cmd = ["gh", "api", "--method", method, path]
    for key, value in fields.items():
        cmd.extend(["-F", f"{key}={value}"])
    result = subprocess.check_output(cmd, text=True, encoding="utf-8")
    return json.loads(result) if result else None


def same_release_series(before, after):
    version = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
    if not (version.fullmatch(before) and version.fullmatch(after)):
        return False
    old, new = (tuple(map(int, value.split("."))) for value in (before, after))
    return old[:2] == new[:2] and new[2] > old[2]


def check_lockfile(before, after):
    old_packages, new_packages = before["package"], after["package"]
    require(
        {k: v for k, v in before.items() if k != "package"}
        == {k: v for k, v in after.items() if k != "package"}
        and len(old_packages) == len(new_packages),
        "lockfile scope changed",
    )
    changed = [
        (old, new) for old, new in zip(old_packages, new_packages, strict=True) if old != new
    ]
    require(len(changed) == 1, "the lockfile update must change exactly one package")
    old, new = changed[0]
    require(old["name"] in PATCH_PACKAGES, "package is outside the patch allowlist")
    release_fields = {"version", "sdist", "wheels"}
    require(
        {k: v for k, v in old.items() if k not in release_fields}
        == {k: v for k, v in new.items() if k not in release_fields},
        "package source, dependency metadata, or identity changed",
    )
    require(
        same_release_series(old["version"], new["version"]), "update is outside one patch series"
    )
    require(new["source"] == {"registry": "https://pypi.org/simple"}, "unexpected registry")
    for artifact in [new["sdist"], *new["wheels"]]:
        url = urlsplit(artifact["url"])
        require(
            url.scheme == "https"
            and url.netloc == "files.pythonhosted.org"
            and re.fullmatch(r"sha256:[0-9a-f]{64}", artifact["hash"]),
            "unexpected package download URL or hash",
        )


def lock_at(repo, sha):
    data = api(f"{repo}/contents/{LOCKFILE}?ref={sha}")
    require(data.get("encoding") == "base64", "GitHub did not return a readable lockfile")
    return tomllib.loads(base64.b64decode(data["content"]).decode())


def merge(event):
    repository = event["repository"]
    repo = f"repos/{repository['full_name']}"
    run = event["workflow_run"]
    require(
        run["event"] == "pull_request"
        and run["path"] == ".github/workflows/ci.yml"
        and run["conclusion"] == "success"
        and run["actor"]["login"] == BOT,
        "a successful Dependabot CI run is required",
    )
    linked = run["pull_requests"]
    require(len(linked) == 1, "CI did not identify exactly one PR")
    relation = linked[0]
    number = int(relation["number"])
    base, head = relation["base"]["sha"], run["head_sha"]
    require(
        all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (base, head))
        and relation["head"]["sha"] == head,
        "CI did not identify the tested commits",
    )
    pr = api(f"{repo}/pulls/{number}")
    require(
        pr["state"] == "open"
        and not pr["draft"]
        and pr["mergeable_state"] == "clean"
        and pr["user"]["login"] == BOT
        and pr["commits"] == 1
        and pr["head"]["ref"].startswith("dependabot/uv/")
        and pr["head"]["sha"] == head
        and pr["base"]["ref"] == "main"
        and pr["head"]["repo"]["id"] == pr["base"]["repo"]["id"] == repository["id"],
        "the PR is not a clean, current same-repository Dependabot update",
    )
    labels = {label["name"] for label in pr["labels"]}
    require(labels <= {"dependencies", "python:uv"}, "the PR has a manual-review label")
    reviews = api(f"{repo}/pulls/{number}/reviews")
    require(
        not any(review["state"] == "CHANGES_REQUESTED" for review in reviews),
        "a reviewer requested changes",
    )
    jobs = api(f"{repo}/actions/runs/{int(run['id'])}/attempts/{int(run['run_attempt'])}/jobs")
    passed = {job["name"] for job in jobs["jobs"] if job["conclusion"] == "success"}
    require(CI_JOBS <= passed, "the full PR CI did not pass")
    commit = api(f"{repo}/commits/{head}")
    require(
        commit["author"]["login"] == BOT and commit["commit"]["verification"]["verified"],
        "the PR head is not a verified Dependabot commit",
    )
    require(
        [(file["filename"], file["status"]) for file in commit["files"]]
        == [(LOCKFILE, "modified")],
        "the commit changes files outside the Python lockfile",
    )
    tested_merge = pr["merge_commit_sha"]
    require(tested_merge and re.fullmatch(r"[0-9a-f]{40}", tested_merge), "merge is unavailable")
    commit = api(f"{repo}/commits/{tested_merge}")
    require(
        [parent["sha"] for parent in commit["parents"]] == [base, head]
        and commit["committer"]["login"] == "web-flow"
        and commit["commit"]["verification"]["verified"],
        "GitHub did not provide a signed merge for the tested base and head",
    )
    check_lockfile(lock_at(repo, base), lock_at(repo, tested_merge))
    require(api(f"{repo}/git/ref/heads/main")["object"]["sha"] == base, "main needs fresh PR CI")
    # The non-forced ref update rejects an intervening, divergent push to main.
    api(f"{repo}/git/refs/heads/main", "PATCH", sha=tested_merge, force="false")
    # Push events from GITHUB_TOKEN do not start CI. Dispatch it explicitly for main.
    api(f"{repo}/dispatches", "POST", event_type="dependabot-merged")
    print(f"Merged Dependabot PR #{number} as {tested_merge}.")


if __name__ == "__main__":
    try:
        merge(json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8")))
    except ReviewRequired as error:
        print(f"Left for review: {error}")
