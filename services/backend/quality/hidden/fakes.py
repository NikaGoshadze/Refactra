"""Stand-ins for the services AI-Hub imports, so its real modules run offline in the sandbox."""

import importlib
import sys
import types
from importlib.abc import Loader, MetaPathFinder
from importlib.machinery import ModuleSpec
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
ORIGINAL = Path(__file__).resolve().parent / "original"  # The Python files before the change.
SERVICES = {
    "dotenv",
    "langchain",
    "langchain_core",
    "langchain_google_genai",
    "langchain_huggingface",
    "langchain_pinecone",
    "pinecone",
}


class _Service(types.ModuleType):
    __path__ = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        setattr(self, name, MagicMock(name=name))
        return self.__dict__[name]


class _Services(MetaPathFinder, Loader):
    def find_spec(self, name, path=None, target=None):
        if name.partition(".")[0] in SERVICES:
            return ModuleSpec(name, self, is_package=True)
        return None

    def create_module(self, spec):
        return _Service(spec.name)

    def exec_module(self, module):
        pass


sys.meta_path.insert(0, _Services())


def load(monkeypatch, app, module="main", *, script=False, **environment):
    """Import an app module afresh and return it with its fake vector store.

    With `script`, imports resolve as in `python <app>/main.py`: the app's folder is on the path
    and the repository root is not.
    """
    for name, loaded in list(sys.modules.items()):
        file = getattr(loaded, "__file__", None) or ""
        if name.partition(".")[0] in {*SERVICES, app} or file.startswith(str(ROOT / app)):
            monkeypatch.delitem(sys.modules, name)
    path = [entry for entry in sys.path if entry not in {"", str(ROOT), str(ROOT / app)}]
    monkeypatch.setattr(sys, "path", [str(ROOT / app if script else ROOT), *path])
    for name in ("GOOGLE_API_KEY", "PINECONE_API_KEY"):
        monkeypatch.setenv(name, "dummy")
    monkeypatch.delenv("BOOK_SEARCH_LIMIT", raising=False)
    for name, value in environment.items():
        if value is not None:
            monkeypatch.setenv(name, value)
    store = MagicMock()
    store.similarity_search.return_value = [book("The Example", "A. Writer")]
    pinecone = importlib.import_module("pinecone").Pinecone
    pinecone.return_value.list_indexes.return_value.names.return_value = ["langchain-books-pure-v1"]
    vectors = importlib.import_module("langchain_pinecone").PineconeVectorStore
    vectors.return_value = vectors.from_existing_index.return_value = store
    return importlib.import_module(module if script else f"{app}.{module}"), store


def book(title, authors):
    return types.SimpleNamespace(metadata={"title": title, "authors": authors})


def search_limit(store):
    """The number of books the last search asked the vector store for."""
    call = store.similarity_search.call_args
    return call.kwargs["k"] if "k" in call.kwargs else call.args[1]


HEADING = "Found the following relevant books in the database:"
FOUND = f"{HEADING}\n- Title: The Example, Authors: A. Writer\n"
NOT_FOUND = "No relevant books found in the database."
