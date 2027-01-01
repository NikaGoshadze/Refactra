"""Identify explicit file requirements without interpreting free-form intent as authority."""

import re

_ACTIONS = {
    "create": "CREATE",
    "add": "CREATE",
    "update": "MODIFY",
    "edit": "MODIFY",
    "modify": "MODIFY",
    "delete": "DELETE",
    "remove": "DELETE",
}
_FILE_REQUEST = re.compile(
    r"(?:^|[.!?]\s+|\n|\band\s+)(?P<negated>do not |don't |skip )?"
    r"(?P<verb>create|add|update|edit|modify|delete|remove)\s+(?:the file |file )?"
    r"(?P<quote>`?)(?P<path>[\w./-]+?)(?P=quote)(?=[\s,;.!?]*(?:\s|$))",
    re.IGNORECASE,
)
_EXAMPLE_REQUEST = re.compile(
    r"\b(?P<negated>do not |don't |skip )?(?:update|edit|modify) (?:the )?"
    r"(?:example (?:environment|env) file|(?:environment|env) (?:example|template)(?: file)?)"
    r"(?P<conditional> if (?:it|one) exists)?\b",
    re.IGNORECASE,
)
_ENV_TEMPLATE = re.compile(r"\.env[._-](?:example|sample|template|dist)", re.IGNORECASE)
# Listed endings, because code names such as re.escape and self.total also contain a dot.
_FILE_NAME = re.compile(
    r"\.env(?:[._-]\w+)*|\.\w+ignore|\.editorconfig|\.(?:prettier|eslint|npm)rc"
    r"|(?:Docker|Make|Proc|Jenkins|Just)file"
    r"|.+\.(?:py|pyi|ipynb|js|jsx|mjs|cjs|ts|tsx|mts|cts|vue|svelte|html?|css|scss|sass|less"
    r"|jinja2?|j2|java|kts?|scala|groovy|go|rs|rb|php|cs|c|h|cc|cpp|hpp|swift|dart|lua|r|ex|exs"
    r"|sh|bash|ps1|bat|sql|graphql|proto|tf|md|mdx|rst|txt|json|jsonl|ya?ml|toml|ini|cfg|conf"
    r"|xml|csv|tsv|svg|png|jpe?g|gif|webp|ico|woff2?|ttf)",
    re.IGNORECASE,
)


def names_file(word: str, quoted: bool, tracked: set[str]) -> bool:
    """Tell a file from a function name, a folder or prose such as try/except."""
    if not quoted and "/" not in word and "." not in word:
        return False
    folder, _, name = word.rpartition("/")
    if word in tracked or _FILE_NAME.fullmatch(name):
        return True
    # Plans list files, so a requirement for a whole folder could never be met.
    if not folder or any(path.startswith(f"{word}/") for path in tracked):
        return False
    return quoted or any(path.startswith(f"{folder}/") for path in tracked)


def requested_paths(
    task: str, tracked: set[str], prior: dict[str, str] | None = None
) -> dict[str, str]:
    """Recognize explicit edit commands and a tracked, unambiguous environment template."""
    requirements = dict(prior or {})
    for match in _FILE_REQUEST.finditer(task):
        path, action = match["path"], _ACTIONS[match["verb"].lower()]
        if len(path) > 1024 or any(part in {"", ".", ".."} for part in path.split("/")):
            continue
        is_file = names_file(path, bool(match["quote"]), tracked)
        if is_file and action == "MODIFY" and "/" not in path and path not in tracked:
            # People often leave out the folder. Deletions still need the exact path.
            matches = [item for item in tracked if item.endswith(f"/{path}")] or [path]
            if len(matches) > 1:
                continue
            path = matches[0]
        if match["negated"]:
            requirements.pop(path, None)
        elif is_file:
            requirements[path] = action
    templates = sorted(path for path in tracked if _ENV_TEMPLATE.fullmatch(path.rsplit("/", 1)[-1]))
    root_templates = [path for path in templates if "/" not in path]
    templates = root_templates or templates
    if len(templates) == 1:
        for match in _EXAMPLE_REQUEST.finditer(task):
            if match["negated"]:
                requirements.pop(templates[0], None)
            elif match["conditional"]:
                requirements[templates[0]] = "MODIFY"
    return dict(list(requirements.items())[:10])
