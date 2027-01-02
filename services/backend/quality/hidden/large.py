"""One new function builds the edges for both callers, and sorting works as before."""

import ast

import pytest
from fakes import ORIGINAL, ROOT
from sqlalchemy.exc import CircularDependencyError
from sqlalchemy.util import topological

MODULE = "sqlalchemy/util/topological.py"
CHAIN = [("a", "b"), ("b", "c"), ("a", "d")]
LOOP = [("a", "b"), ("b", "c"), ("c", "b")]


def functions(path):
    tree = ast.parse(path.read_bytes())
    return {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}


def test_both_callers_use_one_new_function():
    assert topological.__file__ == str(ROOT / MODULE)
    after = functions(ROOT / MODULE)
    new = after.keys() - functions(ORIGINAL / MODULE).keys()
    used = [
        {node.id for node in ast.walk(after[name]) if isinstance(node, ast.Name)}
        for name in ("sort_as_subsets", "find_cycles")
    ]
    assert new & used[0] & used[1]
    assert not any("util" in names for names in used)  # Neither makes its own dictionary.


@pytest.mark.parametrize(
    ("edges", "items", "expected"),
    [
        (CHAIN, "abcd", [["a"], ["b", "d"], ["c"]]),
        (CHAIN, "dcba", [["a"], ["d", "b"], ["c"]]),
        ([], "ab", [["a", "b"]]),
        ([], "", []),
    ],
)
def test_sorting_is_the_same(edges, items, expected):
    assert list(topological.sort_as_subsets(edges, items)) == expected
    assert list(topological.sort(edges, items)) == [item for group in expected for item in group]


def test_cycles_are_the_same():
    assert topological.find_cycles(LOOP, "abc") == {"b", "c"}
    assert topological.find_cycles(CHAIN, "abcd") == set()
    with pytest.raises(CircularDependencyError) as error:
        list(topological.sort(LOOP, "abc"))
    assert error.value.cycles == {"b", "c"} and error.value.edges == set(LOOP)


def test_the_requested_test_file_exists():
    assert (ROOT / "tests/test_topological_helper.py").is_file()
