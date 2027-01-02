import time

import pytest

from refactra.candidate_validation_worker import _failed_check_detail
from refactra.repository_validation import ValidationResult


def failed(output: str, required: bool = True) -> ValidationResult:
    return ValidationResult(
        "python.pytest", ["tests/test_app.py"], required, "FAILED", 1, 5, output, None, "builtin"
    )


def test_the_repair_detail_names_the_first_error_without_raw_output():
    output = (
        "tests/test_app.py:3: in <module>\n"
        "    from books_app.main import lookup_book_database\n"
        "E   ImportError: cannot import name 'lookup_book_database' from 'books_app.main'\n"
        "synthetic-test-secret token=abc123\n"
        "FAILED tests/test_app.py::test_web_success - ImportError\n"
    )
    detail = _failed_check_detail([failed(output)])
    assert detail == (
        "python.pytest exited with code 1. Review test_web_success. First error: ImportError: "
        "cannot import name 'lookup_book_database' from 'books_app.main'"
    )
    # Lines other than the error itself never reach the model.
    assert "synthetic-test-secret" not in detail and "token" not in detail


def test_unsafe_characters_are_removed_and_the_message_is_capped():
    output = "E   AssertionError: assert `rm -rf /`; $(curl x) == {'a': 1}" + "x" * 400 + "\n"
    detail = _failed_check_detail([failed(output)])
    message = detail.split("First error: AssertionError: ", 1)[1]
    assert not set(message) & set("`;$&{}")
    assert len(message) <= 160


def test_operators_that_explain_the_error_are_kept():
    output = "E   TypeError: unsupported operand type(s) for |: '_FakeChain' and 'object'\n"
    assert _failed_check_detail([failed(output)]).endswith(
        "First error: TypeError: unsupported operand type(s) for |: '_FakeChain' and 'object'"
    )


def test_an_optional_check_that_fails_is_described_like_a_required_one():
    # From a live run: the plan marked the tests it asked for optional, so nothing repaired them.
    output = (
        "E       AttributeError: module 'pytest' has no attribute 'escape'\n"
        "FAILED books_app/test_search_limit.py::test_rejects_invalid_values[abc]\n"
    )
    detail = _failed_check_detail([failed(output, required=False)])
    assert detail == _failed_check_detail([failed(output)])
    assert detail.endswith("AttributeError: module 'pytest' has no attribute 'escape'")


def test_only_checks_that_ran_and_failed_ask_for_a_repair():
    passed = ValidationResult("python.pytest", [], False, "PASSED", 0, 5, "", None, "builtin")
    missing = ValidationResult(
        "typescript.tsc", [], False, "UNAVAILABLE", None, 0, "", "No runner.", ""
    )
    assert _failed_check_detail([passed, missing]) == ""


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        (
            "E       assert 4 == 3\nE        +  where 4 = total([1, 2])\n",
            "assert 4 == 3 + where 4 = total([1, 2])",
        ),
        ("E       Failed: DID NOT RAISE <class 'ValueError'>\n", "Failed: DID NOT RAISE <class"),
        ("E       fixture 'client' not found\n", "fixture 'client' not found"),
        ("E       SystemExit: 2\n", "SystemExit: 2"),
        # The type is at the end of the block, and a later failure does not replace it.
        (
            'E     File "/workspace/a.py", line 3\nE       def (\nE   SyntaxError: invalid syntax\n'
            "\nE   TypeError: later\n",
            "SyntaxError: invalid syntax",
        ),
    ],
)
def test_every_kind_of_failure_names_what_broke(output, expected):
    printed = "captured token=abc123\n"
    detail = _failed_check_detail([failed(printed + output + printed)])
    assert f"First error: {expected}" in detail
    assert "abc123" not in detail and "later" not in detail


def test_a_very_long_line_does_not_hold_up_the_worker():
    started = time.perf_counter()
    detail = _failed_check_detail([failed("E   a" + " " * 250_000 + "b\n")])
    assert time.perf_counter() - started < 2
    assert "First error: a" in detail
    # The type is still found behind a long start.
    detail = _failed_check_detail([failed("E   " + "x" * 3000 + "\nE   KeyError: 'total'\n")])
    assert "First error: KeyError: 'total'" in detail


def test_the_known_environment_hint_adds_no_error_line():
    detail = _failed_check_detail(
        [failed("E   ValueError: Error: GOOGLE_API_KEY environment variable not set.\n")]
    )
    assert "First error" not in detail and "Startup requires GOOGLE_API_KEY." in detail
