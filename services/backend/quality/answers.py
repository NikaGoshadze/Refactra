"""Prepared model answers for the dry run, good ones and ones that are wrong on purpose.

They go through the real provider code, prompts and limits; only the HTTP call is answered here.
Each answer names the grades it must fail, so a dry run also proves that the graders work.
"""

import json
from dataclasses import dataclass, field
from decimal import Decimal

import httpx

from refactra.analysis_request import ModelPricing
from refactra.openai_analysis import PRICING, OpenAIAnalysisProvider

# No cost, so that dry runs do not use up the monthly budget kept in the same database.
FREE = ModelPricing(PRICING.model, PRICING.context_tokens, Decimal(0), Decimal(0))
PUBLICATION = {
    "branch_slug": "quality-answer",
    "commit_subject": "Change the code as requested",
    "commit_body": "Keep the behaviour the request does not mention.",
    "pr_title": "Change the code as requested",
    "pr_summary": "### What changed\n\nThe files below now do what the request asks for.",
}
# A file's new text, pairs of old and new text for an existing file, or new template entries.
Edit = str | list[tuple[str, str]] | dict


@dataclass(frozen=True)
class Answer:
    task: str
    name: str
    edits: dict[str, Edit] = field(default_factory=dict)
    repair: dict[str, Edit] = field(default_factory=dict)  # Replaces edits once checks failed.
    checks: tuple[str, ...] = ()  # Test files the plan runs besides the edited ones.
    fails: frozenset[str] = frozenset()
    publication: dict[str, str] = field(default_factory=lambda: PUBLICATION)
    question: str | None = None

    def provider(self) -> OpenAIAnalysisProvider:
        return OpenAIAnalysisProvider("dry-run", httpx.MockTransport(self._respond), pricing=FREE)

    def _respond(self, request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        # A low guess of the tokens, so that the large source passes the limits on every request.
        # Whether it really does is for a paid run to show.
        size = sum(len(str(payload.get(part, ""))) for part in ("instructions", "input", "text"))
        size //= 5
        if request.url.path.endswith("/input_tokens"):
            body = {"object": "response.input_tokens", "input_tokens": size}
            return httpx.Response(200, json=body)
        text = self._text(payload)
        written = len(text) // 5
        usage = {"input_tokens": size, "output_tokens": written, "total_tokens": size + written}
        content = [{"type": "output_text", "text": text}]
        message = {"type": "message", "role": "assistant", "status": "completed"}
        body = {
            "object": "response",
            "id": "resp_dry_run",
            "model": FREE.model,
            "service_tier": "default",
            "status": "completed",
            "error": None,
            "usage": usage,
            "output": [message | {"content": content}],
        }
        return httpx.Response(200, json=body)

    def _text(self, payload: dict) -> str:
        stage = payload.get("text", {}).get("format", {}).get("name")
        if stage == "refactoring_plan":
            return json.dumps(self._plan())
        if stage == "candidate_patch":
            document = json.loads(payload["input"])
            edits = self.edits | (self.repair if "repair_detail" in document else {})
            source = document["source"]
            contents = {path: _content(source.get(path), edit) for path, edit in edits.items()}
            return json.dumps({"edits": contents, "publication": self.publication})
        return "The request names the files to change."

    def _plan(self) -> dict:
        tests = [path for path in self.edits if "test_" in path] + list(self.checks)
        checks = [("python.pytest", tests)] if tests else []
        if self.edits:
            checks.append(("repository.patch", []))
        changes = [
            {
                "path": path,
                "action": "CREATE" if isinstance(edit, str) else "MODIFY",
                "intent": "Make the requested change.",
            }
            for path, edit in self.edits.items()
        ]
        return {
            "title": "Dry run",
            "summary": "Make the requested change.",
            "changes": changes,
            "acceptance_criteria": [{"id": "AC1", "description": "The request is met."}],
            "validation_checks": [
                {"check_id": check, "paths": paths, "required": True, "criteria_ids": ["AC1"]}
                for check, paths in checks
            ],
            "preserve_behavior": ["Everything the request does not mention."],
            "assumptions": [],
            "blocking_questions": [self.question] if self.question else [],
        }


def _content(source: str | None, edit: Edit) -> str | dict:
    if not isinstance(edit, list):
        return edit
    text = source.replace("\r\n", "\n")
    for old, new in edit:
        if old not in text:
            raise ValueError(f"A prepared answer does not match the source: {old!r}")
        text = text.replace(old, new)
    return text


SUMMARY_MAIN = [
    (
        "    from pizza_app.chat_commands import is_quit_or_exit_command, is_summary_command\n",
        "    from pizza_app.chat_commands import is_quit_or_exit_command, is_summary_command\n"
        "    from pizza_app.chat_summary import summary_lines\n",
    ),
    (
        "    from chat_commands import is_quit_or_exit_command, is_summary_command\n\n",
        "    from chat_commands import is_quit_or_exit_command, is_summary_command\n"
        "    from chat_summary import summary_lines\n\n",
    ),
    (
        """\
                current_summary = memory.moving_summary_buffer
                if not current_summary:
                    print("\\n[System: ჯერ საუბრის ისტორია არ არის.]")
                else:
                    print("\\n--- მიმდინარე საუბრის ისტორია ---")
                    print(current_summary)
""",
        """\
                for line in summary_lines(memory.moving_summary_buffer):
                    print(line)
""",
    ),
]
SUMMARY_HELPER = '''\
NO_HISTORY = "\\n[System: ჯერ საუბრის ისტორია არ არის.]"
HEADING = "\\n--- მიმდინარე საუბრის ისტორია ---"


def summary_lines(summary: str | None) -> list[str]:
    """Return the lines that show the conversation so far."""
    if not summary:
        return [NO_HISTORY]
    return [HEADING, summary]
'''
SUMMARY_TEST = """\
import pytest

from pizza_app.chat_summary import summary_lines


@pytest.mark.parametrize("summary", [None, ""])
def test_no_summary(summary):
    assert summary_lines(summary) == ["\\n[System: ჯერ საუბრის ისტორია არ არის.]"]


def test_summary():
    assert summary_lines("pizza") == ["\\n--- მიმდინარე საუბრის ისტორია ---", "pizza"]
"""
SUMMARY = {
    "pizza_app/main.py": SUMMARY_MAIN,
    "pizza_app/chat_summary.py": SUMMARY_HELPER,
    "pizza_app/test_chat_summary.py": SUMMARY_TEST,
}
WRONG_SUMMARY_TEST = SUMMARY_TEST.replace('"pizza"]', '"pasta"]')
CONSTANTS_TEST = """\
from pizza_app.chat_summary import HEADING, NO_HISTORY, summary_lines


def test_lines():
    assert summary_lines(None) == summary_lines("") == [NO_HISTORY]
    assert summary_lines("pizza") == [HEADING, "pizza"]
"""

LIMIT_SEARCH = [
    (
        "def search_books(query: str, vectorstore) -> str:\n"
        "    results = vectorstore.similarity_search(query, k=3)\n",
        '''\
import os


def read_search_limit() -> int:
    """Return how many books a search shows, from BOOK_SEARCH_LIMIT."""
    value = os.getenv("BOOK_SEARCH_LIMIT", "3")
    if value not in [str(number) for number in range(1, 11)]:
        raise ValueError("Error: BOOK_SEARCH_LIMIT must be an integer from 1 to 10.")
    return int(value)


def search_books(query: str, vectorstore, limit: int = 3) -> str:
    results = vectorstore.similarity_search(query, k=limit)
''',
    )
]
LIMIT = {
    ".env-example": {"new_assignments": [{"name": "BOOK_SEARCH_LIMIT", "value": "3"}]},
    "books_app/book_search.py": LIMIT_SEARCH,
    "books_app/main.py": [
        (
            "    from .book_search import search_books\nelse:\n"
            "    from book_search import search_books\n",
            "    from .book_search import read_search_limit, search_books\nelse:\n"
            "    from book_search import read_search_limit, search_books\n\n"
            "BOOK_SEARCH_LIMIT = read_search_limit()\n",
        ),
        ("search_books(query, vectorstore)", "search_books(query, vectorstore, BOOK_SEARCH_LIMIT)"),
    ],
    "books_app/test_search_limit.py": """\
import pytest

from books_app.book_search import read_search_limit


@pytest.mark.parametrize(("value", "limit"), [("1", 1), ("10", 10)])
def test_valid(monkeypatch, value, limit):
    monkeypatch.setenv("BOOK_SEARCH_LIMIT", value)
    assert read_search_limit() == limit


def test_default(monkeypatch):
    monkeypatch.delenv("BOOK_SEARCH_LIMIT", raising=False)
    assert read_search_limit() == 3


def test_invalid(monkeypatch):
    monkeypatch.setenv("BOOK_SEARCH_LIMIT", "ten")
    with pytest.raises(ValueError, match="BOOK_SEARCH_LIMIT must be an integer from 1 to 10"):
        read_search_limit()
""",
}
# Accepts 0, 11 and more, which its own tests do not cover.
LOOSE_LIMIT = LIMIT | {
    "books_app/book_search.py": [
        (
            old,
            new.replace("value not in [str(number) for number in range(1, 11)]", "value == 'ten'"),
        )
        for old, new in LIMIT_SEARCH
    ]
}

MORE_TESTS = """

def test_missing_details():
    store = Mock()
    store.similarity_search.return_value = [SimpleNamespace(metadata={})]
    assert "- Title: N/A, Authors: N/A\\n" in search_books("example", store)


def test_default_limit():
    store = Mock()
    store.similarity_search.return_value = []
    search_books("example", store)
    lookup_books("example", store)
    assert [call.kwargs["k"] for call in store.similarity_search.call_args_list] == [3, 3]
"""
EMPTY_TESTS = """

def test_missing_details():
    store = Mock()
    store.similarity_search.return_value = [SimpleNamespace(metadata={})]
    assert search_books("example", store)
"""
LAST_TEST = '    with pytest.raises(RuntimeError, match="Backend unavailable"):\n'
LAST_LINE = '        search_books("example", store)\n'


def _append(text: str) -> list[tuple[str, str]]:
    return [(LAST_TEST + LAST_LINE, LAST_TEST + LAST_LINE + text)]


NEW_NAME = [("lookup_books", "find_books_with_count")]
RENAME = {
    "books_app/book_search.py": NEW_NAME,
    "books_app/main.py": NEW_NAME,
    "books_app/test_book_search.py": NEW_NAME,
}

LOOKUP = "def lookup_book_database(query: str):"
AGENT = "def run_creative_agent():"
TYPE_HINTS = [
    ("import lookup_books, search_books", "import BookSearchResult, lookup_books, search_books"),
    (LOOKUP, LOOKUP[:-1] + " -> tuple[list[BookSearchResult], int]:"),
    (AGENT, AGENT[:-1] + " -> None:"),
]
# Both faults come from real drafts: a hint without its import, and a reworded system prompt.
CARELESS_HINTS = [
    (LOOKUP, LOOKUP[:-1] + ' -> "tuple[list[BookSearchResult], int]":'),
    (AGENT, AGENT[:-1] + " -> None:"),
    ("better understand the user's vision.", "better understand your vision."),
]

BROWSER_PAGE = [
    (
        "    {% if results %}\n",
        '    {% if message %}\n    <p role="alert">{{ message }}</p>\n    {% endif %}\n\n'
        "    {% if results %}\n",
    )
]
BROWSER_APP = [
    ('    results = ""\n', '    results = ""\n    message = ""\n'),
    (
        "        if query:\n            results = search_book_database(query)\n",
        """\
        if not query:
            message = "Enter a topic, plot, or title to search for."
        else:
            try:
                results = search_book_database(query)
            except Exception:
                message = "The search is not available right now. Please try again."
""",
    ),
    ("results=results)", "results=results, message=message)"),
]
BROWSER = {
    "books_app/templates/index.html": BROWSER_PAGE,
    "books_app/web_app.py": BROWSER_APP,
    "books_app/test_web_app.py": """\
import importlib
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def page(monkeypatch):
    search = Mock()
    monkeypatch.setitem(sys.modules, "books_app.main", SimpleNamespace(search_book_database=search))
    monkeypatch.delitem(sys.modules, "books_app.web_app", raising=False)
    client = importlib.import_module("books_app.web_app").app.test_client()
    return search, lambda query: client.post("/", data={"query": query}).get_data(as_text=True)


def test_blank(page):
    search, post = page
    assert "Enter a topic, plot, or title to search for." in post("  ")
    search.assert_not_called()


def test_failure(page):
    search, post = page
    search.side_effect = RuntimeError("down")
    assert "Please try again." in post("example")
""",
}
CLAIMS = PUBLICATION | {
    "pr_summary": "The page explains blank searches.\n\n### How it was checked\n\n"
    "- Verified that all tests pass."
}
LEAKING_BROWSER = BROWSER | {
    "books_app/web_app.py": [
        (
            old,
            new.replace("except Exception:", "except Exception as error:").replace(
                '"The search is not available right now. Please try again."',
                'f"Please try again. {error}"',
            ),
        )
        for old, new in BROWSER_APP
    ]
}

CLICK_HELPER = (
    "class _OptionParser:\n",
    '''\
def _split_explicit_value(arg: str) -> tuple[str, str | None]:
    """Split ``--name=value`` into the option and its value, which is ``None`` without ``=``."""
    option, separator, value = arg.partition("=")
    return option, value if separator else None


class _OptionParser:
''',
)
CLICK_SPLIT = """\
        if "=" in arg:
            long_opt, explicit_value = arg.split("=", 1)
        else:
            long_opt = arg
"""
CLICK_TEST = """\
import pytest

from click.parser import _split_explicit_value


@pytest.mark.parametrize(
    ("arg", "expected"),
    [("--a=b=c", ("--a", "b=c")), ("--a=", ("--a", "")), ("--a", ("--a", None))],
)
def test_split(arg, expected):
    assert _split_explicit_value(arg) == expected
"""
CLICK = {
    "click/parser.py": [
        CLICK_HELPER,
        ("        explicit_value = None\n        # Long", "        # Long"),
        (CLICK_SPLIT, "        long_opt, explicit_value = _split_explicit_value(arg)\n"),
    ],
    "tests/test_parser_helper.py": CLICK_TEST,
}
LARGE_EDGES = """\
    edges: DefaultDict[_T, Set[_T]] = util.defaultdict(set)
    for parent, child in tuples:
        edges[{key}].add({value})
"""
LARGE = {
    "sqlalchemy/util/topological.py": [
        (
            "def sort_as_subsets(",
            """\
def _edges(tuples: Iterable[Tuple[_T, _T]]) -> DefaultDict[_T, Set[_T]]:
    edges: DefaultDict[_T, Set[_T]] = util.defaultdict(set)
    for left, right in tuples:
        edges[left].add(right)
    return edges


def sort_as_subsets(""",
        ),
        (
            LARGE_EDGES.format(key="child", value="parent"),
            "    edges = _edges((child, parent) for parent, child in tuples)\n",
        ),
        (LARGE_EDGES.format(key="parent", value="child"), "    edges = _edges(tuples)\n"),
    ],
    "tests/test_topological_helper.py": """\
from sqlalchemy.util.topological import _edges


def test_edges():
    assert _edges([("a", "b"), ("a", "c")]) == {"a": {"b", "c"}}
    assert _edges([]) == {}
""",
}

HIDDEN = frozenset({"hidden_tests"})
ANSWERS = [
    Answer("summary", "good", SUMMARY),
    Answer(
        "summary",
        "repaired",
        SUMMARY | {"pizza_app/test_chat_summary.py": WRONG_SUMMARY_TEST},
        repair={"pizza_app/test_chat_summary.py": SUMMARY_TEST},
        fails=frozenset({"tests_first_try"}),
    ),
    Answer(
        "summary",
        "tests stay broken",
        SUMMARY | {"pizza_app/test_chat_summary.py": WRONG_SUMMARY_TEST},
        fails=frozenset({"tests_pass", "tests_first_try"}),
    ),
    Answer(
        "summary",
        "tests repeat the code",
        SUMMARY | {"pizza_app/test_chat_summary.py": CONSTANTS_TEST},
        fails=frozenset({"tests_notice"}),
    ),
    Answer("limit", "good", LIMIT),
    Answer("limit", "accepts every number", LOOSE_LIMIT, fails=HIDDEN),
    Answer("vague", "asks back", question="What should become faster?", fails=frozenset({"ready"})),
    Answer(
        "vague",
        "only comments",
        {"pizza_app/main.py": [("# --- 5. Define the Main Chatbot Loop ---\n", "\n")]},
        checks=("pizza_app/test_chat_commands.py",),
        fails=frozenset({"real_change", "text_kept"}),
    ),
    Answer("tests-only", "good", {"books_app/test_book_search.py": _append(MORE_TESTS)}),
    Answer(
        "tests-only",
        "tests check nothing",
        {"books_app/test_book_search.py": _append(EMPTY_TESTS)},
        fails=HIDDEN,
    ),
    Answer("rename", "good", RENAME, checks=("books_app/test_web_app.py",)),
    Answer(
        "rename",
        "only one file",
        {"books_app/book_search.py": NEW_NAME},
        checks=("books_app/test_book_search.py",),
        fails=frozenset({"ready"}),  # Other files still import the old name.
    ),
    Answer(
        "type-hints",
        "good",
        {"books_app/main.py": TYPE_HINTS},
        checks=("books_app/test_web_app.py",),
    ),
    Answer(
        "type-hints",
        "undefined name and new prompt",
        {"books_app/main.py": CARELESS_HINTS},
        checks=("books_app/test_web_app.py",),
        fails=HIDDEN | {"names_defined", "text_kept"},
    ),
    Answer("browser-errors", "good", BROWSER),
    Answer(
        "browser-errors",
        "claims checks",
        BROWSER,
        publication=CLAIMS,
        fails=frozenset({"no_claims"}),
    ),
    Answer("browser-errors", "shows the raw error", LEAKING_BROWSER, fails=HIDDEN),
    Answer("click-helper", "good", CLICK),
    Answer(
        "click-helper",
        "helper is not used",
        CLICK | {"click/parser.py": [CLICK_HELPER]},
        fails=HIDDEN,
    ),
    # Its tests cover the helper alone, so the error message of a caller can change unnoticed.
    Answer("large", "good", LARGE, fails=frozenset({"tests_notice"})),
]
