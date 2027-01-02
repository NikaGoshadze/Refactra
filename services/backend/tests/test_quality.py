import json
import os
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from quality import __main__ as cli
from quality import graders, report
from quality.answers import ANSWERS, CLAIMS, PUBLICATION
from quality.runner import ROOT, Job, Runner, Source, load_tasks, read_source
from refactra import repository_validation
from refactra.db import sessions

AI_HUB = Path(os.getenv("REFACTRA_TEST_AI_HUB", "D:/Desktop/AI-Hub"))
CODE = b'def greet(name):\n    return f"Good morning, {name}!"\n'


def _record(**changes):
    check = {"check_id": "python.pytest", "status": "PASSED"}
    sent = {"commit_message": PUBLICATION["commit_body"], "pull_request_body": "Prepared."}
    return {
        "task": "summary",
        "checks": [check],
        "repair": None,
        "review": {"text_changes": []},
        "publication": PUBLICATION,
        "pull_request": sent,
    } | changes


@pytest.fixture
def sandbox(monkeypatch):
    """Instead of Docker: tests pass unless a file holds the word a test would notice."""

    def use(fails):
        def run(files, tests):
            failed = fails(files, tests)
            return SimpleNamespace(status="FAILED" if failed else "PASSED", output="", reason="")

        monkeypatch.setattr(graders, "run_in_sandbox", run)

    return use


def _grades(record, before, after):
    return graders.grade(record, before, after, ROOT / "hidden")["grades"]


def test_a_good_result_passes_every_grade(sandbox):
    sandbox(lambda files, tests: graders.CHANGED_MESSAGE in files["app.py"])
    after = {"app.py": CODE, "test_app.py": b"import app\n"}
    assert set(_grades(_record(), {}, after).values()) == {True}


def test_a_bad_result_fails_every_grade(sandbox):
    sandbox(lambda files, tests: tests == ["hidden/test_hidden.py"])
    record = _record(
        repair="One test failed.",
        review={"text_changes": [{"before": "Hello", "after": "Bye"}]},
        publication=CLAIMS,
        pull_request={"pull_request_body": CLAIMS["pr_summary"]},
    )
    after = {"app.py": CODE + b"missing\n", "test_app.py": b"import app\n"}
    grades = _grades(record, {"app.py": CODE, "test_app.py": b""}, after)
    assert [name for name, value in grades.items() if value] == [
        "ready",
        "tests_pass",
        "real_change",
    ]
    failed = _record(checks=[{"check_id": "python.pytest", "status": "FAILED"}])
    grades = _grades(failed, {"app.py": CODE}, {"app.py": b"# Greets.\n" + CODE})
    assert (grades["tests_pass"], grades["real_change"]) == (False, False)
    assert _grades(_record(), {}, None)["ready"] is False


def test_what_an_older_checkout_or_a_missing_sandbox_leaves_out_is_not_graded(monkeypatch):
    missing = SimpleNamespace(status="UNAVAILABLE", output="", reason="No Docker.")
    monkeypatch.setattr(graders, "run_in_sandbox", lambda files, tests: missing)
    record = _record(checks=[{"check_id": "python.pytest", "status": "UNAVAILABLE"}], review={})
    grades = _grades(record, {}, {"app.py": CODE, "test_app.py": b""})
    assert [name for name, value in grades.items() if value is None] == [
        "hidden_tests",
        "tests_pass",
        "tests_first_try",
        "tests_notice",
        "text_kept",
    ]


def test_the_changed_message_is_one_the_edit_touched():
    before = (
        b'"""About this module."""\nclass Shop:\n    def a(self):\n        return "See you soon!"\n'
    )
    added = (
        '    def b(self, x):\n        say("გამარჯობა ყველას")\n        return f"Hi {x}, hi there"\n'
    )
    after = before + added.encode()
    path, line, text, source = graders.change_message({"m.py": before}, {"m.py": after}, ["m.py"])
    assert (path, line, text) == ("m.py", 6, "გამარჯობა ყველას")
    assert source == after.replace('"გამარჯობა ყველას"'.encode(), graders.CHANGED_MESSAGE)
    # Another method's message says nothing about the edit, and neither does a docstring.
    quiet = before + b"    def b(self):\n        return 1\n"
    assert graders.change_message({"m.py": before}, {"m.py": quiet}, ["m.py"]) is None


def test_undefined_names():
    files = {
        "a.py": b'def f() -> "list[Missing]":\n    return []\n',
        "b.py": b"import os\nos.sep\n",
    }
    found = graders.undefined_names(files, ["a.py", "b.py"])
    assert found == {"a.py: Undefined name `Missing`"}


@pytest.mark.parametrize(
    ("text", "claims"),
    [
        ("All checks passed.", ["checks passed"]),
        ("- Checked the page by hand.", ["- Checked"]),
        ("## Validation", ["## Validation"]),
        ("Add tests that check the message and validate the limit.", []),
    ],
)
def test_claims_count_only_when_they_reach_the_pull_request(text, claims):
    publication = PUBLICATION | {"pr_summary": text}
    assert graders.check_claims(publication, {"pull_request_body": text}) == claims
    # Refactra's own words, and a line it removed, are not the model's claim.
    assert graders.check_claims(publication, {"pull_request_body": "### Checks passed"}) == []


def test_saved_runs_are_summarised_and_compared(tmp_path):
    for folder, good in (("old", False), ("new", True)):
        (tmp_path / folder).mkdir()
        for number in (1, 2):
            record = {
                "task": "limit",
                "label": f"round {number}",
                "outcome": "ready",
                "reason": None,
                "grades": {"ready": True, "hidden_tests": good or number == 1},
                "evidence": {"hidden_tests": "1 failed"},
                "usage": {"input_tokens": 10, "output_tokens": 5, "cost_usd": Decimal("0.03")},
            }
            report.save(tmp_path / folder, record)
    old, new = report.load(tmp_path / "old"), report.load(tmp_path / "new")
    summary = report.summary(old)
    assert "| limit | 2 | 2/2 | 1/2 | - |" in summary and "$0.0600" in summary
    assert "- limit, round 2 (ready): hidden tests pass: no. 1 failed" in summary
    assert "| limit | 2 | 2/2 | 1/2 > 2/2 | - |" in report.compare(old, new)


@pytest.mark.parametrize("url", ["postgresql://db.example/quality", "postgresql://localhost/app"])
def test_only_a_local_database_of_its_own_is_used(url):
    with pytest.raises(cli.argparse.ArgumentTypeError):
        cli._database(url)


def _runner(tmp_path, database, max_usd):
    task = load_tasks()["click-helper"]
    source = Source.create(1, tmp_path / "source", read_source(task, AI_HUB))
    return Runner(sessions(database), {task["id"]: source}, tmp_path, Decimal(max_usd)), task


def test_a_prepared_answer_goes_through_the_real_steps(database, tmp_path, monkeypatch):
    # Without the image every sandbox check is unavailable, as on a computer without Docker.
    monkeypatch.setattr(repository_validation, "CHECK_IMAGE", "refactra-validation:missing")
    monkeypatch.setenv("REFACTRA_DATABASE_URL", "postgresql://localhost/quality")
    answer = next(answer for answer in ANSWERS if answer.task == "click-helper")
    runner, task = _runner(tmp_path, database, "1")
    with runner.active():
        record = runner.run(Job(task, answer.name, answer.provider()))
    assert (record["outcome"], record["reason"]) == ("ready", None)
    assert "+def _split_explicit_value" in record["diff"]
    assert record["usage"]["calls"] == 3 and record["usage"]["input_tokens"] > 0
    assert record["grades"]["real_change"] and record["grades"]["hidden_tests"] is None
    json.dumps(record, default=str)


def test_no_task_starts_once_the_limit_is_spent(database, tmp_path):
    runner, task = _runner(tmp_path, database, "0")
    record = runner.run(Job(task, "round 1", provider=None))
    assert record["outcome"] == "not started" and runner.runs == []


@pytest.mark.skipif(os.getenv("REFACTRA_TEST_PYTHON_DOCKER") != "1", reason="Requires Docker.")
@pytest.mark.parametrize("task", load_tasks().values(), ids=lambda task: task["id"])
def test_hidden_tests_fail_before_the_change(task):
    test_file = ROOT / "hidden" / f"{task['id']}.py"
    if task["source"] == "ai-hub" and not AI_HUB.is_dir():
        pytest.skip("Requires a local clone of AI-Hub.")
    if not test_file.is_file():
        pytest.skip("This task has no hidden tests.")
    files = read_source(task, AI_HUB)
    files |= graders.hidden_files(files, test_file)
    result = graders.run_in_sandbox(files, ["hidden/test_hidden.py"])
    assert result.status == "FAILED" and " passed" in result.output
