"""One new function splits the argument, the parser uses it, and commands parse as before."""

import ast
import inspect

import click
import pytest
from click import parser
from click.testing import CliRunner
from fakes import ORIGINAL, ROOT

MODULE = "click/parser.py"


def functions(path):
    tree = ast.parse(path.read_bytes())
    return {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}


def splits(function):
    examples = ["--name=value", "--name", "--name=", "--name=a=b", "-n"]
    expected = [
        ("--name", "value"),
        ("--name", None),
        ("--name", ""),
        ("--name", "a=b"),
        ("-n", None),
    ]
    try:
        return [tuple(function(example)) for example in examples] == expected
    except Exception:
        return False


def test_one_new_function_does_the_split():
    assert parser.__file__ == str(ROOT / MODULE)  # Not the sandbox's own copy of Click.
    new = functions(ROOT / MODULE).keys() - functions(ORIGINAL / MODULE).keys()
    helpers = [getattr(parser, name, None) for name in new]
    assert [helper for helper in helpers if inspect.isfunction(helper) and splits(helper)]


def test_the_parser_no_longer_splits_by_itself():
    method = functions(ROOT / MODULE)["_process_opts"]
    assert "=" not in [node.value for node in ast.walk(method) if isinstance(node, ast.Constant)]


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (["--name=value"], "value False ()"),
        (["--name", "value", "rest"], "value False ('rest',)"),
        (["--name=a=b", "--loud"], "a=b True ()"),
        (["--name="], " False ()"),
        (["-nvalue", "-l"], "value True ()"),
        (["-n=value"], "=value False ()"),
        (["--", "--name=value"], "None False ('--name=value',)"),
        (["--loud=yes"], "Option '--loud' does not take a value."),
        (["--nam=value"], "No such option"),
        (["--name"], "Option '--name' requires an argument."),
    ],
)
def test_commands_parse_as_before(arguments, expected):
    @click.command()
    @click.option("-n", "--name")
    @click.option("-l", "--loud", is_flag=True)
    @click.argument("rest", nargs=-1)
    def command(name, loud, rest):
        click.echo(f"{name} {loud} {rest}")

    assert expected in CliRunner().invoke(command, arguments).output


def test_the_requested_test_file_exists():
    assert (ROOT / "tests/test_parser_helper.py").is_file()
