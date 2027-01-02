"""Every function has a fitting return type, and without the hints the code is the same."""

import ast

from fakes import FOUND, ORIGINAL, ROOT, load, search_limit

MODULE = "books_app/main.py"


class WithoutHints(ast.NodeTransformer):
    """Drops what a hint may need: annotations, docstrings and imports."""

    def visit_FunctionDef(self, node):
        node.returns = None
        if ast.get_docstring(node) is not None:
            del node.body[0]
        return self.generic_visit(node)

    def visit_arg(self, node):
        node.annotation = None
        return node

    def visit_Import(self, node):
        return None

    visit_ImportFrom = visit_Import

    def visit_If(self, node):
        return None if "TYPE_CHECKING" in ast.unparse(node.test) else self.generic_visit(node)


def statements(path):
    tree = WithoutHints().visit(ast.parse(path.read_bytes()))
    return [ast.dump(statement) for statement in tree.body]


def returns(path):
    tree = ast.parse(path.read_bytes())
    functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
    return {node.name: node.returns and ast.unparse(node.returns).strip("'") for node in functions}


def test_every_function_says_what_it_returns():
    hints = returns(ROOT / MODULE)
    assert hints.keys() >= returns(ORIGINAL / MODULE).keys() and all(hints.values())
    assert hints["search_book_database"] == "str"
    assert hints["run_creative_agent"] == "None"
    assert hints["lookup_book_database"] not in {"str", "None", "list", "Any", "object"}


def test_only_hints_were_added():
    # A new statement, such as a type alias, is fine; a changed or missing one is not.
    after = iter(statements(ROOT / MODULE))
    assert [line for line in statements(ORIGINAL / MODULE) if line not in after] == []


def test_the_module_still_works(monkeypatch):
    main, store = load(monkeypatch, "books_app")
    assert main.search_book_database("example") == FOUND
    results, count = main.lookup_book_database("example")
    assert (results[0].title, count, search_limit(store)) == ("The Example", 1, 3)
