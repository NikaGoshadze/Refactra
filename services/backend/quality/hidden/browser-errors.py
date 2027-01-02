"""The page explains a blank search, a failure and no results differently; the CLI is as before."""

import importlib
import re
from html import unescape

import pytest
from fakes import FOUND, NOT_FOUND, load


@pytest.fixture
def books(monkeypatch):
    main, store = load(monkeypatch, "books_app")
    return main, store, importlib.import_module("books_app.web_app").app.test_client()


def message(client, query):
    """The text a search adds to the page, whatever its wording and place."""

    def lines(page):
        text = re.sub(r"(?s)<(script|style)\b.*?</\1>|<[^>]*>", "\n", page.get_data(as_text=True))
        return {line.strip() for line in unescape(text).splitlines() if line.strip()}

    page = client.post("/", data={"query": query})
    assert "<form" in page.get_data(as_text=True)  # Another try is possible.
    return " ".join(sorted(lines(page) - lines(client.get("/"))))


@pytest.mark.parametrize("query", ["", "  \t "])
def test_a_blank_search_is_explained_without_a_search(books, query):
    _, store, client = books
    assert message(client, query)
    store.similarity_search.assert_not_called()


def test_a_failure_shows_a_friendly_message(books):
    _, store, client = books
    store.similarity_search.side_effect = RuntimeError("vector store exploded")
    text = message(client, "example")
    assert text and "exploded" not in text and "Traceback" not in text


def test_the_three_messages_differ_and_results_still_show(books):
    _, store, client = books
    assert "The Example" in message(client, "example")
    store.similarity_search.return_value = []
    nothing = message(client, "example")
    store.similarity_search.side_effect = RuntimeError("vector store exploded")
    failure = message(client, "example")
    assert nothing and len({message(client, ""), failure, nothing}) == 3


def test_the_command_line_behaves_as_before(books):
    main, store, _ = books
    assert main.search_book_database("example") == FOUND
    store.similarity_search.return_value = []
    assert main.search_book_database("example") == NOT_FOUND
    store.similarity_search.side_effect = RuntimeError("vector store exploded")
    with pytest.raises(RuntimeError, match="exploded"):
        main.search_book_database("example")
