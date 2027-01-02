"""The chat prints what it printed before, started both ways, through a helper that lists lines."""

import importlib

import pytest
from fakes import ROOT, load

NO_HISTORY = "\n[System: ჯერ საუბრის ისტორია არ არის.]\n"
HISTORY = "ერთი პიცა\nორი წყალი"
CASES = [
    (None, NO_HISTORY),
    ("", NO_HISTORY),
    (HISTORY, f"\n--- მიმდინარე საუბრის ისტორია ---\n{HISTORY}\n"),
]
GREETING = (
    "გამარჯობა, რით შემიძლია დაგეხმაროთ?\n"
    "Type 'quit' to exit or '!summary' to see the conversation summary.\n\n"
)


@pytest.mark.parametrize("script", [False, True])
@pytest.mark.parametrize(("history", "expected"), CASES)
def test_the_chat_prints_the_same_text(monkeypatch, capsys, script, history, expected):
    main, _ = load(monkeypatch, "pizza_app", script=script)
    main.memory.moving_summary_buffer = history
    answers = iter(["!summary", "quit"])

    def answer(_prompt=""):
        # Not StopIteration: the chat loop catches every Exception and would never end.
        if (text := next(answers, None)) is None:
            raise KeyboardInterrupt
        return text

    monkeypatch.setattr("builtins.input", answer)
    capsys.readouterr()
    main.run_chatbot()
    assert capsys.readouterr().out == f"{GREETING}{expected}\nნახვამდის! 👋\n"


@pytest.mark.parametrize(("history", "expected"), CASES)
def test_the_helper_lists_the_lines_to_print(monkeypatch, history, expected):
    monkeypatch.syspath_prepend(str(ROOT))
    lines = importlib.import_module("pizza_app.chat_summary").summary_lines(history)
    assert isinstance(lines, list)
    assert "".join(f"{line}\n" for line in lines) == expected


def test_the_requested_test_file_exists():
    assert (ROOT / "pizza_app/test_chat_summary.py").is_file()
