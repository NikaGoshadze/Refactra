import copy
import unittest
from unittest.mock import patch

import dependabot_merge as gate


def lock(version="0.165.0"):
    return {
        "version": 1,
        "package": [
            {
                "name": "fastapi",
                "version": version,
                "source": {"registry": "https://pypi.org/simple"},
                "dependencies": [{"name": "starlette"}],
                "sdist": {
                    "url": f"https://files.pythonhosted.org/fastapi-{version}.tar.gz",
                    "hash": "sha256:" + "a" * 64,
                },
                "wheels": [],
            }
        ],
    }


class MergePolicyTests(unittest.TestCase):
    def test_single_stable_patch(self):
        gate.check_lockfile(lock(), lock("0.165.1"))

    def test_versions_that_require_review(self):
        for version in ["0.166.0", "1.0.0", "0.165.1rc1", "0.165.0", "0.164.9"]:
            with self.subTest(version=version), self.assertRaises(gate.ReviewRequired):
                gate.check_lockfile(lock(), lock(version))

    def test_source_and_dependency_changes_are_reviewed(self):
        for key, value in [
            ("source", {"registry": "https://example.org"}),
            ("dependencies", [{"name": "different"}]),
            ("sdist", {"url": "https://example.org/download", "hash": "sha256:" + "a" * 64}),
        ]:
            with self.subTest(key=key), self.assertRaises(gate.ReviewRequired):
                updated = lock("0.165.1")
                updated["package"][0][key] = value
                gate.check_lockfile(lock(), updated)

    def test_changed_package_set_and_unlisted_package_are_reviewed(self):
        updated = lock("0.165.1")
        updated["package"].append(copy.deepcopy(updated["package"][0]))
        with self.assertRaises(gate.ReviewRequired):
            gate.check_lockfile(lock(), updated)
        before, after = lock(), lock("0.165.1")
        for snapshot in (before, after):
            snapshot["package"][0]["name"] = "cryptography"
        with self.assertRaises(gate.ReviewRequired):
            gate.check_lockfile(before, after)

    def test_non_bot_run_cannot_use_the_write_path(self):
        event = {
            "repository": {"full_name": "owner/refactra"},
            "workflow_run": {
                "event": "pull_request",
                "path": ".github/workflows/ci.yml",
                "conclusion": "success",
                "actor": {"login": "someone"},
            },
        }
        with patch.object(gate, "api") as api, self.assertRaises(gate.ReviewRequired):
            gate.merge(event)
        api.assert_not_called()

    def test_the_write_uses_the_signed_test_merge_and_requires_the_tested_base(self):
        base, head, signed_merge = "a" * 40, "b" * 40, "c" * 40
        branch = {"repo": {"id": 1}}
        before, after = lock(), lock("0.165.1")
        event = {
            "repository": {"id": 1, "full_name": "owner/refactra"},
            "workflow_run": {
                "event": "pull_request",
                "path": ".github/workflows/ci.yml",
                "conclusion": "success",
                "actor": {"login": gate.BOT},
                "id": 20,
                "run_attempt": 1,
                "head_sha": head,
                "pull_requests": [{"number": 12, "base": {"sha": base}, "head": {"sha": head}}],
            },
        }
        prefix = "repos/owner/refactra"
        verified = {"verification": {"verified": True}}
        replies = {
            f"{prefix}/pulls/12": {
                "state": "open",
                "draft": False,
                "mergeable_state": "clean",
                "user": {"login": gate.BOT},
                "commits": 1,
                "merge_commit_sha": signed_merge,
                "head": {**branch, "sha": head, "ref": "dependabot/uv/patch"},
                "base": {**branch, "ref": "main"},
                "labels": [{"name": "dependencies"}],
            },
            f"{prefix}/pulls/12/reviews": [],
            f"{prefix}/actions/runs/20/attempts/1/jobs": {
                "jobs": [{"name": job, "conclusion": "success"} for job in gate.CI_JOBS],
            },
            f"{prefix}/commits/{head}": {
                "author": {"login": gate.BOT},
                "commit": verified,
                "files": [{"filename": gate.LOCKFILE, "status": "modified"}],
            },
            f"{prefix}/commits/{signed_merge}": {
                "parents": [{"sha": base}, {"sha": head}],
                "commit": verified,
                "committer": {"login": "web-flow"},
            },
        }
        writes = []

        def api(path, method="GET", **fields):
            if method == "GET":
                return replies[path]
            writes.append((path, method, fields))

        for current in (base, "f" * 40):
            with self.subTest(current=current):
                replies[f"{prefix}/git/ref/heads/main"] = {"object": {"sha": current}}
                writes.clear()

                with (
                    patch.object(gate, "api", api),
                    patch.object(
                        gate,
                        "lock_at",
                        side_effect=[before, after],
                    ),
                ):
                    if current == base:
                        gate.merge(event)
                        self.assertEqual(
                            writes,
                            [
                                (
                                    f"{prefix}/git/refs/heads/main",
                                    "PATCH",
                                    {"sha": signed_merge, "force": "false"},
                                ),
                                (
                                    f"{prefix}/dispatches",
                                    "POST",
                                    {"event_type": "dependabot-merged"},
                                ),
                            ],
                        )
                    else:
                        with self.assertRaises(gate.ReviewRequired):
                            gate.merge(event)
                        self.assertEqual(writes, [])
