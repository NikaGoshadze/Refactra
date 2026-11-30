from refactra.candidate_patch import CandidateEdit, CandidatePatch
from refactra.candidate_request import (
    CANDIDATE_INSTRUCTIONS,
    MAX_PREVIOUS_TESTS,
    is_pytest_file,
    previous_attempt_tests,
)


def edit(path, text, action="CREATE"):
    return CandidateEdit(path=path, action=action, content=text)


def patch(*edits):
    return CandidatePatch(base_sha="a" * 40, plan_sha256="b" * 64, edits=list(edits))


def test_a_repair_sees_only_the_test_files_its_attempt_wrote():
    failed = patch(
        edit("pizza_app/summary.py", "def summary_lines(s): return [s]\n", "MODIFY"),
        edit("pizza_app/test_summary.py", "def test_lines():\n    assert True\n"),
        edit("tests/cart_test.py", "def test_cart():\n    pass\n"),
        edit("tests/test_old.py", None, "DELETE"),
    )
    assert previous_attempt_tests(failed) == {
        "pizza_app/test_summary.py": "def test_lines():\n    assert True\n",
        "tests/cart_test.py": "def test_cart():\n    pass\n",
    }


def test_test_files_beyond_the_size_cap_are_left_out():
    big = "x" * (MAX_PREVIOUS_TESTS - 10)
    failed = patch(edit("tests/test_big.py", big), edit("tests/test_more.py", "y" * 20))
    assert previous_attempt_tests(failed) == {"tests/test_big.py": big}


def test_test_file_names_follow_pytest_discovery():
    assert is_pytest_file("tests/test_cart.py") and is_pytest_file("cart_test.py")
    assert not is_pytest_file("tests/conftest.py")
    assert not is_pytest_file("tests/test_cart.txt")
    assert not is_pytest_file("testing.py")


def test_the_prompt_names_the_test_mistakes_seen_in_live_runs():
    # Each rule answers a live failure: a missing package, a patched attribute that does not
    # exist on the module (builtins.input), and a wrong constructor call.
    assert "do not import other packages" in CANDIDATE_INSTRUCTIONS
    assert "monkeypatch.setattr('builtins.input', ...)" in CANDIDATE_INSTRUCTIONS
    assert "Patch only attributes that exist" in CANDIDATE_INSTRUCTIONS
    assert "signatures shown in source and references" in CANDIDATE_INSTRUCTIONS
    assert "previous_attempt_tests" in CANDIDATE_INSTRUCTIONS
