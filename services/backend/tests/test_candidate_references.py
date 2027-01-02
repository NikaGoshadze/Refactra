import time

from refactra.candidate_references import (
    _named_files,
    collect_candidate_references,
    valid_candidate_references,
)

PLAN = {"summary": "Edit the page.", "changes": [{"path": "library/ui.py", "action": "MODIFY"}]}


def test_references_follow_local_dependencies_without_including_unrelated_files(tmp_path):
    package = tmp_path / "library"
    package.mkdir()
    source = {"library/ui.py": "from library.service import search\n"}
    references = {
        "library/service.py": "from .formatting import format_results\n",
        "library/formatting.py": "from . import service\ndef format_results(): return []\n",
    }
    unrelated = {"library/unrelated.py": "from . import formatting\n"}
    for path, content in (references | unrelated).items():
        (tmp_path / path).write_bytes(content.encode())

    editable = set(source)
    assert collect_candidate_references(tmp_path, source, editable, PLAN) == references
    assert valid_candidate_references(dict(reversed(references.items())), source, editable, PLAN)
    assert not valid_candidate_references(references | unrelated, source, editable, PLAN)
    assert not valid_candidate_references(
        {"library/formatting.py": references["library/formatting.py"]}, source, editable, PLAN
    )


def test_named_files_are_found_quickly_in_a_long_plan():
    plan = {"summary": "See a.b/utils.py, lib/cart.py and notes.pyc.", "changes": []}
    assert _named_files(plan) == {"a.b/utils.py", "lib/cart.py"}
    started = time.perf_counter()
    assert _named_files({"summary": "a." * 32_000, "changes": []}) == set()
    assert time.perf_counter() - started < 2


def write(root, files):
    for path, content in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(content.encode())


def test_new_tests_come_with_the_module_they_cover(tmp_path):
    cart = "from shop.tax import rate\n" + "def total(): return rate\n" * 300  # Over 4,800 bytes.
    files = {"shop/cart.py": cart, "shop/tax.py": "rate = 2\n", "shop/other.py": "x = 1\n"}
    write(tmp_path, files)
    for path in ("tests/test_cart.py", "shop/cart_test.py"):
        plan = {"summary": "Add tests.", "changes": [{"path": path, "action": "CREATE"}]}
        shown = collect_candidate_references(tmp_path, {}, {path}, plan)
        assert shown == {"shop/cart.py": cart, "shop/tax.py": "rate = 2\n"}
        assert valid_candidate_references(shown, {}, {path}, plan)
        assert not valid_candidate_references(files, {}, {path}, plan)


def test_a_path_in_the_plan_decides_between_files_with_the_same_name(tmp_path):
    files = {f"{folder}/main.py": f"name = '{folder}'\n" for folder in ("admin", "books", "pizza")}
    write(tmp_path, files | {".env.py": "x = 1\n", "secrets.py": "x = 1\n"})
    editable = {"pizza/test_start.py"}
    plan = {"summary": "Test main.py.", "changes": [{"path": "pizza/test_start.py"}]}
    shown = collect_candidate_references(tmp_path, {}, editable, plan)
    assert list(shown)[0] == "pizza/main.py" and len(shown) == 3  # The nearest comes first.
    plan["summary"] = "Test main.py like books/main.py, without secrets.py or .env.py."
    shown = collect_candidate_references(tmp_path, {}, editable, plan)
    assert list(shown) == ["books/main.py"]
