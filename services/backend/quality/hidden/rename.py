"""The old name is gone everywhere, one new function does its work, and the output is the same."""

import ast
import importlib
import inspect

from fakes import FOUND, NOT_FOUND, ORIGINAL, ROOT, book, load, search_limit

MODULE = "books_app/book_search.py"


def names(path):
    for node in ast.walk(ast.parse(path.read_bytes())):
        for field in ("id", "attr", "name", "asname"):
            if isinstance(value := getattr(node, field, None), str):
                yield value


def test_no_file_uses_the_old_name():
    assert [path.name for path in ROOT.glob("*/*.py") if "lookup_books" in names(path)] == []


def test_one_new_function_returns_the_results_and_their_count(monkeypatch):
    _, store = load(monkeypatch, "books_app")
    module = importlib.import_module("books_app.book_search")
    old = set(names(ORIGINAL / MODULE))
    added = [value for name, value in vars(module).items() if name not in old]
    functions = [value for value in added if inspect.isfunction(value)]
    store.similarity_search.return_value = [book("First", "One"), book("Second", "Two")]
    expected = [module.BookSearchResult("First", "One"), module.BookSearchResult("Second", "Two")]
    assert functions
    for function in functions:
        assert function("example", store, limit=2) == (expected, 2)
        assert search_limit(store) == 2


def test_the_command_line_and_the_browser_show_the_same(monkeypatch):
    main, store = load(monkeypatch, "books_app")
    client = importlib.import_module("books_app.web_app").app.test_client()
    assert main.search_book_database("example") == FOUND
    page = client.post("/", data={"query": "example"}).get_data(as_text=True)
    assert "1 result found." in page and "Title: The Example, Authors: A. Writer" in page
    store.similarity_search.return_value = []
    assert main.search_book_database("example") == NOT_FOUND
    assert NOT_FOUND in client.post("/", data={"query": "example"}).get_data(as_text=True)
