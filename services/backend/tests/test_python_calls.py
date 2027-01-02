from pathlib import PurePosixPath

import pytest

from refactra.python_calls import new_python_call_issue


@pytest.mark.parametrize(
    "source, old_import, expected",
    [
        ("def available(): pass\n", "available", "imports missing"),
        ("def available(): pass\n", "missing", None),
        ("def __getattr__(name): return name\n", "available", None),
        ("from external_plugin import *\n", "available", None),
        ("missing = 'exported'\n", "available", None),
    ],
)
def test_only_new_statically_missing_module_exports_are_reported(
    tmp_path, source, old_import, expected
):
    root = tmp_path.resolve()
    (root / "helpers.py").write_text(source, encoding="utf-8")
    (root / "caller.py").write_text(f"from helpers import {old_import}\n", encoding="utf-8")
    result = new_python_call_issue(
        root, {PurePosixPath("caller.py"): b"from helpers import missing\n# Updated file.\n"}
    )
    if expected is None:
        assert result is None
    else:
        assert expected in result


SHOP = """\
if __package__:
    from .search import lookup_books
else:
    from search import lookup_books


def lookup_database(query):
    return lookup_books(query)
"""


@pytest.mark.parametrize(
    "after, expected",
    [
        # A rename that makes the function below call itself.
        (
            SHOP.replace("lookup_books", "lookup_database"),
            "app/shop.py:7 defines lookup_database, which replaces the lookup_database imported "
            "on line 2. Use another name.",
        ),
        (
            SHOP + "\n\ndef lookup_database(query, limit):\n    return query\n",
            "app/shop.py:11 defines lookup_database, which replaces the lookup_database defined "
            "on line 7. Use another name.",
        ),
        (SHOP.replace("lookup_books", "find_books"), None),
        (
            "import pytest\nfrom app.fixtures import store\n\n\n"
            "@pytest.fixture\ndef store(store):\n    return store\n",
            None,
        ),
    ],
)
def test_a_new_function_must_not_replace_an_earlier_name(tmp_path, after, expected):
    root = tmp_path.resolve()
    (root / "app").mkdir()
    path = PurePosixPath("app/shop.py")
    (root / path).write_text(SHOP, encoding="utf-8")
    assert new_python_call_issue(root, {path: after.encode()}) == expected
    # What the file did before is not the model's mistake.
    (root / path).write_text(after, encoding="utf-8")
    assert new_python_call_issue(root, {path: after.encode() + b"# Edited.\n"}) is None


@pytest.mark.parametrize(
    "caller, expected",
    [
        ("api/src/shop/web.py", True),
        ("api/tests/test_cart.py", True),
        # Another project in the same repository may have its own shop package.
        ("other/web.py", False),
    ],
)
def test_importers_are_found_in_projects_below_the_root(tmp_path, caller, expected):
    root = tmp_path.resolve()
    edited = PurePosixPath("api/src/shop/cart.py")
    for path, text in {
        edited: "def total(): pass\n",
        caller: "from shop.cart import total\n",
    }.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    assert new_python_call_issue(root, {edited: b"def total(): return 1\n"}) is None
    result = new_python_call_issue(root, {edited: b"def sum_up(): pass\n"})
    assert (result is not None) == expected


@pytest.mark.parametrize(
    "helper, expected",
    [
        ("def find_books(): pass\n", "app/web.py:1 imports lookup_books, which is not defined"),
        ("def lookup_books(limit): pass\n", "app/web.py:2 has an invalid call to lookup_books"),
        ("def find_books(): pass\nlookup_books = find_books\n", None),
        ("def lookup_books(limit=3): pass\n", None),
    ],
)
def test_files_that_import_an_edited_module_are_checked_too(tmp_path, helper, expected):
    root = tmp_path.resolve()
    files = {
        "app/search.py": "def lookup_books(): pass\n",
        "app/web.py": "from app.search import lookup_books\nlookup_books()\n",
        # Broken before the change, only mentioned in a comment, or installed packages.
        "app/old.py": "from app.search import gone\n",
        "app/notes.py": "# search\n",
        ".venv/lib/web.py": "from app.search import lookup_books\n",
    }
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text, encoding="utf-8")
    result = new_python_call_issue(root, {PurePosixPath("app/search.py"): helper.encode()})
    assert (result or "").startswith(expected or "") and bool(result) == bool(expected)
    # A change that also updates the caller is fine.
    fixed = {PurePosixPath("app/search.py"): helper.encode(), PurePosixPath("app/web.py"): b"\n"}
    assert new_python_call_issue(root, fixed) is None
