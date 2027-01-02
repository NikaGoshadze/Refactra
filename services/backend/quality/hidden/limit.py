"""Both searches ask for BOOK_SEARCH_LIMIT books, and an invalid value stops the start."""

import importlib

import pytest
from fakes import FOUND, ROOT, load, search_limit


@pytest.mark.parametrize(("value", "limit"), [(None, 3), ("1", 1), ("7", 7), ("10", 10)])
def test_both_searches_use_the_limit(monkeypatch, value, limit):
    main, store = load(monkeypatch, "books_app", BOOK_SEARCH_LIMIT=value)
    assert main.search_book_database("example") == FOUND
    assert search_limit(store) == limit
    store.similarity_search.reset_mock()
    web = importlib.import_module("books_app.web_app")
    page = web.app.test_client().post("/", data={"query": "example"})
    assert page.status_code == 200 and "The Example" in page.get_data(as_text=True)
    assert search_limit(store) == limit


@pytest.mark.parametrize("value", ["0", "11", "-1", "ten", "2.5", ""])
@pytest.mark.parametrize("module", ["main", "web_app"])
def test_an_invalid_limit_stops_the_start_and_is_named(monkeypatch, capsys, module, value):
    with pytest.raises((Exception, SystemExit)) as stopped:
        load(monkeypatch, "books_app", module, BOOK_SEARCH_LIMIT=value)
    printed = capsys.readouterr()
    assert "BOOK_SEARCH_LIMIT" in f"{stopped.value} {printed.out} {printed.err}"


def test_the_example_file_gains_the_setting_and_keeps_the_others():
    lines = (ROOT / ".env-example").read_text(encoding="utf-8").splitlines()
    names = [line.partition("=")[0].strip() for line in lines if "=" in line]
    assert {"GOOGLE_API_KEY", "PINECONE_API_KEY", "BOOK_SEARCH_LIMIT"} <= set(names)
