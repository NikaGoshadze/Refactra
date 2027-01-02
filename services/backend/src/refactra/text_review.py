"""Find existing text in Python files that a change rewords or deletes.

A model asked for a small refactor sometimes edits a prompt, message or comment nobody mentioned.
Tests rarely notice, so the owner sees each one before approving and in the draft pull request.
"""

import ast
import io
import re
import tokenize
import warnings
from collections.abc import Mapping
from difflib import SequenceMatcher
from itertools import islice
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Literal, NamedTuple

from pydantic import BaseModel

from refactra.candidate_references import is_pytest_file

if TYPE_CHECKING:
    from refactra.repository_workspace import ApprovedWorkspace

MAX_NODES_PER_FILE = 50_000
MAX_FINDINGS = 30
# Bounds on the pairwise comparison, which is the only slow part.
MAX_MISSING, MAX_ADDED, MAX_COMPARED = 100, 200, 300
MIN_LENGTH = 10
SIMILAR = 0.6
EXCERPT = 160
# %s, {name} and f-string values all read as "{}", so a new formatting style is not new wording.
# The flags keep every 0 they take (*+), or a long run of zeros would be split in every way.
_PLACEHOLDER = re.compile(r"%(?:\(\w+\))?[-#0 +]*+\d*(?:\.\d+)?[a-zA-Z]|\{[^{}]*\}")


class TextChange(BaseModel):
    path: str
    line: int  # In the new file when reworded, in the original when deleted.
    kind: Literal["text", "comment"]
    before: str
    after: str | None


def read_originals(workspace: "ApprovedWorkspace") -> dict[str, str]:
    """The Python files a change will modify, read before the patch is applied."""
    originals = {}
    for change in workspace.changes:
        file = workspace.root.joinpath(*PurePosixPath(change.path).parts)
        if change.action == "MODIFY" and file.suffix == ".py" and file.is_file():
            originals[change.path] = file.read_text(encoding="utf-8", errors="replace")
    return originals


class _Text(NamedTuple):
    line: int
    kind: Literal["text", "comment"]
    value: str  # As shown to the owner.

    @property
    def words(self) -> str:
        return _words(self.value)


def _words(text: str) -> str:
    """Text as compared: single spaces, and {} for every value filled in."""
    return " ".join(_PLACEHOLDER.sub("{}", text).split())


def _texts(source: str) -> list[_Text] | None:
    """Strings and comment blocks; None when the file cannot be parsed."""
    found: list[_Text] = []
    parts: set[int] = set()
    source = source.removeprefix("\ufeff")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(source)
        # Breadth first, so an f-string comes before the pieces it is made of.
        for node in islice(ast.walk(tree), MAX_NODES_PER_FILE):
            if isinstance(node, ast.JoinedStr):
                parts.update(id(part) for part in node.values)
                value = "".join(
                    str(part.value)
                    if isinstance(part, ast.Constant)
                    else f"{{{ast.unparse(part.value)}}}"
                    for part in node.values
                )
                found.append(_Text(node.lineno, "text", value))
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if id(node) not in parts:
                    found.append(_Text(node.lineno, "text", node.value))
        last = (0, -1)
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type != tokenize.COMMENT:
                continue
            (line, column), comment = token.start, token.string.lstrip("#! ")
            own_line = not token.line[:column].strip()
            if own_line and last == (line - 1, column):
                previous = found.pop()
                found.append(previous._replace(value=f"{previous.value}\n{comment}"))
            else:
                found.append(_Text(line, "comment", comment))
            last = (line, column) if own_line else (0, -1)
    except (SyntaxError, ValueError, RecursionError, MemoryError, tokenize.TokenError):
        return None
    return found


def _lines(texts: list[_Text]) -> list[_Text]:
    """Each text one line at a time, so a long prompt reports only the sentence that changed."""
    return [
        _Text(text.line + offset, text.kind, " ".join(line.split()))
        for text in texts
        for offset, line in enumerate(text.value.splitlines())
        if line.strip()
    ]


def _locate(source: str, text: _Text) -> int:
    """An escaped or joined string spans other lines than its value does; find the real one."""
    lines = source.splitlines()
    start = min(text.line, len(lines)) - 1
    for index in (*range(start, len(lines)), *range(start)):
        if text.value in " ".join(lines[index].split()):
            return index + 1
    return start + 1


def _excerpt(text: str, start: int) -> str:
    """The part of a long line around its first difference."""
    cut = text[start : start + EXCERPT]
    return ("…" if start else "") + cut + ("…" if start + EXCERPT < len(text) else "")


def find_text_changes(
    before: Mapping[str, str], after: Mapping[str, str | None], goals: str
) -> list[TextChange]:
    """Compare the original modified files with every file in the change.

    Text that only moved, to another place or file, was reflowed or got a new formatting style is
    left out, and so is new wording that the approved plan itself gives in `goals`.
    """
    sources = {path: text for path, text in after.items() if text is not None}
    new = {path: _texts(text) for path, text in sources.items() if path.endswith(".py")}
    old = {path: _texts(text) for path, text in before.items() if new.get(path) is not None}
    blocks = {text.words for texts in new.values() for text in texts or ()}
    new_lines = [(path, line) for path, texts in new.items() for line in _lines(texts or [])]
    whole = {line.words for _, line in new_lines} | blocks
    pieces = {piece.strip() for value in whole if "{}" in value for piece in value.split("{}")}
    elsewhere = _words("\n".join(text for path, text in sources.items() if path not in new))
    goals = _words(goals)

    def kept(text: str) -> bool:
        if text in whole or text in elsewhere:
            return True
        if "{}" not in text:
            return text in pieces
        return all(piece.strip() in whole for piece in text.split("{}") if piece.strip())

    existing = {line.words for texts in old.values() for line in _lines(texts or [])}
    added = [
        (path, line)
        for path, line in new_lines
        if line.words not in existing and len(line.words) >= MIN_LENGTH
    ][:MAX_ADDED]
    missing = [
        (path, line)
        for path, texts in old.items()
        for line in _lines([text for text in texts or () if text.words not in blocks])
        if len(line.words) >= MIN_LENGTH
        and any(character.isalpha() for character in line.words)
        and not kept(line.words)
    ][:MAX_MISSING]

    found: list[TextChange] = []
    for path, text in sorted(missing, key=lambda item: (item[0], item[1].line)):
        best, score = None, SIMILAR
        # Of equal matches, name the same file first and a test last.
        for place in sorted(added, key=lambda item: (item[0] != path, is_pytest_file(item[0]))):
            matcher = SequenceMatcher(
                None, text.words[:MAX_COMPARED], place[1].words[:MAX_COMPARED], autojunk=False
            )
            # The quick ratios are upper bounds, so most pairs stop there.
            if matcher.real_quick_ratio() >= score and matcher.quick_ratio() >= score:
                if (ratio := matcher.ratio()) > score or (best is None and ratio == score):
                    best, score = place, ratio
        if best is None:
            # A lone word is more likely a key or name than a message.
            if " " in text.value:
                line = _locate(before[path], text)
                excerpt = _excerpt(text.value, 0)
                found.append(
                    TextChange(path=path, line=line, kind=text.kind, before=excerpt, after=None)
                )
            continue
        place, line = best
        # A plan may also quote the text it wants kept, so the old wording does not count.
        if line.words in goals.replace(text.words, " "):
            continue
        pairs = zip(text.value, line.value, strict=False)
        shorter = min(len(text.value), len(line.value))  # Where they differ if one just ends.
        same = next((i for i, (a, b) in enumerate(pairs) if a != b), shorter)
        start = max(0, same - 60) if max(len(text.value), len(line.value)) > EXCERPT else 0
        found.append(
            TextChange(
                path=place,
                line=_locate(sources[place], line),
                kind=text.kind,
                before=_excerpt(text.value, start),
                after=_excerpt(line.value, start),
            )
        )
    return found[:MAX_FINDINGS]
