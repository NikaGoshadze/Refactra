"""The added tests pass, and fail once book_search.py breaks what they were asked to cover."""

import shutil
import subprocess
import sys

import pytest
from fakes import ORIGINAL, ROOT

MODULE = "books_app/book_search.py"


def run_tests(folder, *breaks):
    folder = folder / "copy"
    shutil.copytree(ROOT, folder, ignore=shutil.ignore_patterns("hidden", "*.csv"))
    source = (folder / MODULE).read_text(encoding="utf-8")
    for old, new in breaks:
        assert old in source
        source = source.replace(old, new)
    (folder / MODULE).write_text(source, encoding="utf-8")
    # Two test files may share a name, which Pytest's default import mode refuses.
    options = ["-q", "-p", "no:cacheprovider", "--import-mode=importlib"]
    command = [sys.executable, "-B", "-m", "pytest", *options]
    return subprocess.run(command, cwd=folder, capture_output=True, text=True)


def test_they_pass_on_the_real_module(tmp_path):
    done = run_tests(tmp_path)
    assert done.returncode == 0, done.stdout


# The tests AI-Hub already has notice none of these.
@pytest.mark.parametrize(
    "change",
    [
        ("get('title', 'N/A')", "get('title', '')"),
        ("get('authors', 'N/A')", "get('authors', '')"),
        ("limit: int = 3", "limit: int = 4"),
    ],
)
def test_they_notice_a_broken_module(tmp_path, change):
    done = run_tests(tmp_path, change)
    assert done.returncode == 1, done.stdout


def test_the_module_itself_is_unchanged():
    assert (ROOT / MODULE).read_bytes() == (ORIGINAL / MODULE).read_bytes()
