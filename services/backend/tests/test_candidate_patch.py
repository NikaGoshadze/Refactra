import json
import os
from dataclasses import replace

import pytest
from pydantic import ValidationError

import refactra.candidate_patch as patching
from refactra.candidate_patch import (
    CandidatePatch,
    CandidatePatchError,
    apply_candidate_patch,
    read_candidate_patch,
)
from refactra.candidate_request import patch_from_contents
from refactra.refactoring_plan import ProposedChange
from refactra.repository_workspace import ApprovedWorkspace

BASE = "a" * 40
PLAN = "b" * 64


@pytest.fixture
def patch_fixture(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "cart.py").write_bytes(b"return 1")
    (root / "old.py").write_bytes(b"")
    (root / "unrelated.py").write_bytes(b"keep\n")
    edits = [
        {"path": "cart.py", "action": "MODIFY", "content": "return 2\n"},
        {"path": "tests/test_cart.py", "action": "CREATE", "content": "assert True\n"},
        {"path": "old.py", "action": "DELETE", "content": None},
    ]
    changes = tuple(
        ProposedChange(path=edit["path"], action=edit["action"], intent="Test action")
        for edit in edits
    )
    return ApprovedWorkspace(root, BASE, 2, PLAN, 3, changes), edits


def test_candidate_applies_exact_scope_and_reports_the_actual_diff(tmp_path, patch_fixture):
    workspace, edits = patch_fixture
    path = tmp_path / "candidate.json"
    path.write_text(CandidatePatch(base_sha=BASE, plan_sha256=PLAN, edits=edits).model_dump_json())
    diff = apply_candidate_patch(workspace, read_candidate_patch(path))
    assert (workspace.root / "cart.py").read_bytes() == b"return 2\n"
    assert (workspace.root / "tests/test_cart.py").read_bytes() == b"assert True\n"
    assert not (workspace.root / "old.py").exists()
    assert (workspace.root / "unrelated.py").read_bytes() == b"keep\n"
    assert b"-return 1\n\\ No newline at end of file\n+return 2\n" in diff
    assert b"--- /dev/null\n+++ b/tests/test_cart.py\n" in diff
    assert b"--- a/old.py\n+++ /dev/null\n" in diff
    assert b"unrelated.py" not in diff


@pytest.mark.parametrize(
    ("template_edit", "error", "message"),
    [
        ("EXISTING=\nBOOK_SEARCH_LIMIT=3\n", CandidatePatchError, "structured list"),
        ([{"name": "EXISTING", "value": ""}], CandidatePatchError, "preserve existing"),
        (
            [{"name": "BOOK_SEARCH_LIMIT", "value": "3"}] * 2,
            CandidatePatchError,
            "preserve existing",
        ),
        ([{"name": "BOOK_SEARCH_LIMIT", "value": "3\nINJECTED=1"}], ValidationError, "pattern"),
        ([], ValidationError, "at least 1 item"),
    ],
)
def test_invalid_template_response_leaves_all_files_untouched(
    patch_fixture, template_edit, error, message
):
    workspace, edits = patch_fixture
    path = ".env-example"
    source = b"EXISTING=\n"
    (workspace.root / path).write_bytes(source)
    change = ProposedChange(path=path, action="MODIFY", intent="Add a search limit.")
    workspace = replace(workspace, changes=(*workspace.changes, change))
    if isinstance(template_edit, list):
        template_edit = {"new_assignments": template_edit}
    contents = {edit["path"]: edit["content"] for edit in edits}
    contents[path] = template_edit
    with pytest.raises(error, match=message):
        apply_candidate_patch(
            workspace, patch_from_contents(workspace, json.dumps({"edits": contents}))
        )
    assert (workspace.root / path).read_bytes() == source
    assert (workspace.root / "cart.py").read_bytes() == b"return 1"
    assert (workspace.root / "old.py").exists()
    assert not (workspace.root / "tests").exists()


@pytest.mark.parametrize(
    "invalid",
    [
        "revision",
        "outside",
        "missing",
        "duplicate",
        "action",
        "delete_text",
        "file_limit",
        "diff_limit",
    ],
)
def test_invalid_candidates_leave_the_whole_workspace_untouched(
    patch_fixture, invalid, monkeypatch
):
    workspace, edits = patch_fixture
    if invalid == "outside":
        edits[1]["path"] = "unrelated.py"
    elif invalid == "missing":
        edits.pop()
    elif invalid == "duplicate":
        edits.append(edits[0])
    elif invalid == "action":
        edits[0]["action"] = "CREATE"
    elif invalid == "delete_text":
        edits[2]["content"] = "invalid deletion"
    elif invalid == "file_limit":
        edits[1]["content"] = "é" * (patching.MAX_EDIT_FILE_BYTES // 2 + 1)
    elif invalid == "diff_limit":
        monkeypatch.setattr(patching, "MAX_DIFF_BYTES", 100)
    candidate = CandidatePatch(
        base_sha=BASE, plan_sha256="c" * 64 if invalid == "revision" else PLAN, edits=edits
    )
    with pytest.raises(CandidatePatchError):
        apply_candidate_patch(workspace, candidate)
    assert (workspace.root / "cart.py").read_bytes() == b"return 1"
    assert (workspace.root / "old.py").exists()
    assert not (workspace.root / "tests").exists()


@pytest.mark.parametrize(
    ("path", "before", "after", "problem"),
    [
        ("data/items.json", '{"a": 1}', '{"a": 1,}', "data/items.json:1 is not valid JSON"),
        ("settings.toml", "a = 1\n", "a = \n", "settings.toml is not valid TOML"),
        ("app.py", "x = 1\n", "x = 1\ndef f(:\n", "app.py:2 is not valid Python"),
        ("new.py", None, "def f(:\n", "new.py:1 is not valid Python"),
        ("app.py", 'print "old"\n', 'print "new"\n', None),  # Another Python version.
        ("tsconfig.json", "{}", '{\n  // Comments are allowed here.\n  "strict": true\n}', None),
        ("README.md", "# A\n", "# {B\n", None),
        # Shown as text or a comment that goes on, but the code returns or runs at once.
        ("app.py", "x = 1\n", '"""a \u2067""" ;f()\n', r"app\.py:1 contains .* U\+2067"),
        ("app.py", "x = 1\n", "x = 1\n# a\rimport os\n", r"app\.py:2 contains .* U\+000D"),
        ("a.js", "f()\n", "f(\u3164)\n", r"a\.js:1 contains .* U\+3164"),
        ("a.js", "user\n", "user\u200d\n", r"a\.js:1 contains .* U\+200D"),
        ("a.js", "user\n", "user\ufe0f\n", r"a\.js:1 contains .* U\+FE0F"),
        ("new.js", None, "// a\u2028f()\n", r"new\.js:1 contains .* U\+2028"),
        # Ordinary: emoji, other alphabets, Windows lines, a byte order mark and old lines.
        ("a.md", "a\n", "👨\u200d💻 ⚠\ufe0f 1\ufe0f\u20e3 می\u200cخواهم გამარჯობა\n", None),
        ("a.md", "\ufeffa\r\nb\r\n", "\ufeffc\r\nb\r\n", None),
        ("a.md", "a\u200b\nb\n", "a\u200b\nc\n", None),
    ],
)
def test_a_file_that_cannot_be_read_is_rejected_before_it_is_checked(
    tmp_path, path, before, after, problem
):
    action = "CREATE" if before is None else "MODIFY"
    target = tmp_path / path
    target.parent.mkdir(exist_ok=True)
    if before is not None:
        target.write_bytes(before.encode())
    change = ProposedChange(path=path, action=action, intent="Test action")
    workspace = ApprovedWorkspace(tmp_path, BASE, 2, PLAN, 3, (change,))
    edits = [{"path": path, "action": action, "content": after}]
    candidate = CandidatePatch(base_sha=BASE, plan_sha256=PLAN, edits=edits)
    if problem is None:
        apply_candidate_patch(workspace, candidate)
        assert target.read_bytes().decode() == after
        return
    with pytest.raises(CandidatePatchError, match=problem):
        apply_candidate_patch(workspace, candidate)
    assert (target.read_bytes().decode() if target.exists() else None) == before


def test_candidate_rejects_a_linked_file(tmp_path, patch_fixture):
    workspace, edits = patch_fixture
    outside = tmp_path / "outside.py"
    outside.write_bytes(b"outside\n")
    destination = workspace.root / "cart.py"
    destination.unlink()
    os.link(outside, destination)
    candidate = CandidatePatch(base_sha=BASE, plan_sha256=PLAN, edits=edits)
    with pytest.raises(CandidatePatchError, match="non-regular file"):
        apply_candidate_patch(workspace, candidate)
    assert outside.read_bytes() == b"outside\n"


@pytest.mark.parametrize(
    ("code", "rejected"),
    [
        ("from books_app.main import search\nsearch('book', author='Writer')\n", True),
        ("from .main import search as lookup\nlookup()\n", True),
        ("from .main import search\nsearch('book')\n", False),
        ("from .main import search\nsearch(*args, **kwargs)\n", False),
        ("from .main import search\ndef f(search):\n    return search(k=3)\n", False),
    ],
)
def test_new_python_calls_respect_local_function_signatures(tmp_path, code, rejected):
    package = tmp_path / "books_app"
    package.mkdir()
    (package / "main.py").write_text(
        'raise RuntimeError("Never import this module during preflight")\ndef search(query): pass\n'
    )
    filepath = "books_app/web_app.py"
    change = ProposedChange(path=filepath, action="CREATE", intent="Add a search route.")
    candidate = CandidatePatch(
        base_sha=BASE,
        plan_sha256=PLAN,
        edits=[{"path": filepath, "action": "CREATE", "content": code}],
    )
    workspace = ApprovedWorkspace(tmp_path, BASE, 1, PLAN, 1, (change,))
    if rejected:
        with pytest.raises(CandidatePatchError, match=r"web_app\.py:2.*search\(query\)"):
            apply_candidate_patch(workspace, candidate)
        assert not (tmp_path / filepath).exists()
    else:
        apply_candidate_patch(workspace, candidate)
        assert (tmp_path / filepath).exists()


def test_existing_python_call_problem_does_not_block_an_unrelated_edit(tmp_path):
    (tmp_path / "backend.py").write_text("def search(query): pass\n")
    body = "from backend import search\nsearch('book', author='Writer')\n"
    (tmp_path / "web.py").write_text(body)
    change = ProposedChange(path="web.py", action="MODIFY", intent="Add a comment.")
    candidate = CandidatePatch(
        base_sha=BASE,
        plan_sha256=PLAN,
        edits=[{"path": "web.py", "action": "MODIFY", "content": "# Existing route\n" + body}],
    )
    workspace = ApprovedWorkspace(tmp_path, BASE, 1, PLAN, 2, (change,))
    assert b"+# Existing route" in apply_candidate_patch(workspace, candidate)


def test_a_reply_keeps_cleaned_publication_text_and_older_replies_still_parse(patch_fixture):
    workspace, edits = patch_fixture
    contents = {edit["path"]: edit["content"] for edit in edits}
    publication = {
        "branch_slug": "Cart Totals",
        "commit_subject": "Fix cart totals",
        "commit_body": "Body",
        "pr_title": "Fix cart totals for @team",
        "pr_summary": "Summary",
    }
    patch = patch_from_contents(
        workspace, json.dumps({"edits": contents, "publication": publication})
    )
    assert patch.publication.branch_slug == "cart-totals"
    assert patch.publication.pr_title == "Fix cart totals for @\u2060team"
    assert CandidatePatch.model_validate_json(patch.model_dump_json()) == patch
    assert patch_from_contents(workspace, json.dumps({"edits": contents})).publication is None
