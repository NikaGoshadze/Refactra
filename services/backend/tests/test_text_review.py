import time

import pytest

from refactra.text_review import find_text_changes

PROMPT = (
    "Be encouraging, collaborative, and inspiring. "
    "Ask clarifying questions to better understand the user's vision."
)


def changes(before, after, goals="", **others):
    return [
        (item.path, item.line, item.kind, item.before, item.after)
        for item in find_text_changes({"app.py": before}, {"app.py": after, **others}, goals)
    ]


def test_a_reworded_line_of_a_prompt_is_reported_alone():
    before = f'MUSE = """\nYou are Muse, a creative assistant.\n{PROMPT}\n"""\n'
    reworded = PROMPT.replace("the user's", "your")
    assert changes(before, "import re\n\n" + before.replace(PROMPT, reworded)) == [
        ("app.py", 5, "text", PROMPT, reworded)
    ]


def test_a_deleted_comment_is_reported_with_its_original_line():
    before = "def run():\n    # Manually save the context for the next turn\n    return 1\n"
    assert changes(before, "def run():\n    return 1\n") == [
        ("app.py", 2, "comment", "Manually save the context for the next turn", None)
    ]


def test_text_damaged_while_moving_to_another_file_names_the_source_not_its_test():
    before = "def show():\n    print('[System: there is no history yet.]')\n"
    moved = "def lines():\n    return ['[System: there is no history yet.']\n"
    test = "def test_lines():\n    assert lines() == ['[System: there is no history yet.']\n"
    plan = "Keep printing [System: there is no history yet.] when there is none."
    found = changes(
        before, "from view import lines\n", plan, **{"test_view.py": test, "view.py": moved}
    )
    assert found == [
        (
            "view.py",
            2,
            "text",
            "[System: there is no history yet.]",
            "[System: there is no history yet.",
        )
    ]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        # Moved within the file, with new code around it.
        ("A = 'Welcome to the shop'\nB = 1\n", "B = 2\n\n\nA = 'Welcome to the shop'\n"),
        # A new formatting style.
        ("print('Total for %s is %d' % (name, n))\n", "print(f'Total for {name} is {n}')\n"),
        ("print('Total for {} is {}'.format(a, b))\n", "print(f'Total for {a} is {b}')\n"),
        # Reflowed comments and strings split over lines.
        (
            "# Keep the newest entry because\n# the cache is small.\nx = 1\n",
            "# Keep the newest entry because the cache is small.\nx = 1\n",
        ),
        ("x = 'one sentence in two parts'\n", "x = ('one sentence '\n     'in two parts')\n"),
        # Identifiers, keys and short text.
        ("x = data['customer_identifier']\n", "x = data.customer\n"),
        ("x = 'No items'\n", "x = 'None'\n"),
        # Files that cannot be parsed are left to the checks.
        ("def broken(:\n    'Some text that was here'\n", "x = 1\n"),
        ("x = 'Some text that was here'\n", "def broken(:\n"),
    ],
)
def test_text_that_reads_the_same_is_not_reported(before, after):
    assert changes(before, after) == []


def test_text_moved_to_another_file_is_not_reported():
    before = "PROMPT = 'You are a careful assistant'\n# Loaded once at startup\n"
    found = changes(
        before,
        "from prompts import PROMPT\n",
        **{"prompts.py": "# Loaded once at startup\nPROMPT = 'You are a careful assistant'\n"},
    )
    assert found == []
    assert changes(before, "", **{"prompt.txt": "You are a careful assistant\n"}) == [
        ("app.py", 2, "comment", "Loaded once at startup", None)
    ]


def test_wording_given_by_the_plan_is_not_reported():
    before, after = "x = 'Welcome to the shop'\n", "x = 'Welcome to our shop'\n"
    assert changes(before, after, "Say 'Welcome to our shop' on the first page.") == []
    both = "Replace 'Welcome to the shop' with 'Welcome to our shop'."
    assert changes(before, after, both) == []
    assert len(changes(before, after, "Keep 'Welcome to the shop' as it is.")) == 1


def test_long_lines_show_the_part_that_differs():
    before = "x = '" + "same words " * 40 + "the first ending'\n"
    ((_, _, _, old, new),) = changes(before, before.replace("first", "second"))
    assert "the first ending" in old and "the second ending" in new
    assert len(old) < 170 and old.startswith("…")
    ((_, _, _, old, new),) = changes(before, before.replace("first ending", "first"))
    assert old.endswith("the first ending") and new.endswith("the first")


def test_large_rewrites_stay_fast_and_bounded():
    def source(word):
        padding = "abcdefgh " * 25
        return "\n".join(f"x{i} = '{word} number {i} {padding}{word}'" for i in range(500))

    started = time.perf_counter()
    assert len(find_text_changes({"a.py": source("old")}, {"a.py": source("new")}, "")) == 30
    assert time.perf_counter() - started < 20


def test_a_long_run_of_zeros_after_a_percent_sign_stays_fast():
    before = {"a.py": "message = 'Total %" + "0" * 60_000 + "'\n"}
    started = time.perf_counter()
    assert len(find_text_changes(before, {"a.py": "message = 'Something else'\n"}, "")) == 1
    assert time.perf_counter() - started < 5
