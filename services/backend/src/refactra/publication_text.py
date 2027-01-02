"""AI-written branch name, commit message and pull request text for a candidate.

The model writes this text in the same call that produces the patch. It is untrusted: the
server caps lengths, strips control characters, reduces the branch name to safe characters,
neutralises @mentions so a draft PR cannot notify people, and reduces the PR summary to plain
Markdown: no links, images or HTML, so injected instructions cannot add phishing links or
tracking images under Refactra's name. The cleaned text is saved with the
candidate, so commit rebuilds reproduce the same commit, and it is copied into the publication
target, so the owner approves exactly what will be published. Candidates saved before this
feature have no text and keep the original names.
"""

import re
from collections.abc import Sequence
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

MAX_SLUG = 40
MAX_SUBJECT = 72
MAX_COMMIT_BODY = 2000
MAX_COMMIT_BODY_BYTES = 3000  # Leaves room for the pull request text in the publication target.
MAX_TITLE = 100
MAX_SUMMARY = 4000
MAX_TEXT_NOTES = 5
# refactoring_plan.PATCH_CHECK; that module imports this one.
_PATCH_CHECK = "repository.patch"
_RESULTS = {"PASSED": "passed", "FAILED": "**failed**", "UNAVAILABLE": "**did not run**"}

INSTRUCTIONS = (
    "Also fill publication: a short lowercase branch_slug of a few words joined by hyphens, a "
    "commit_subject in the imperative mood under 72 characters, a commit_body of a few plain "
    "lines explaining what changed and why, a pr_title without a Draft or WIP prefix (GitHub "
    "already marks the pull request as a draft), and a "
    "pr_summary in Markdown describing the change and the files touched. Nothing has been run "
    "yet, so never write that anything was checked, tested, verified or confirmed, and add no "
    "section about checks: the server adds the real results. "
    "Describe only this patch; do not mention people, credentials or tools, and do not "
    "include links, images or HTML."
)

SCHEMA = {
    "type": "object",
    "properties": {
        "branch_slug": {"type": "string"},
        "commit_subject": {"type": "string"},
        "commit_body": {"type": "string"},
        "pr_title": {"type": "string"},
        "pr_summary": {"type": "string"},
    },
    "required": ["branch_slug", "commit_subject", "commit_body", "pr_title", "pr_summary"],
    "additionalProperties": False,
}


class PublicationText(BaseModel):
    """Cleaned text saved with a candidate."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)

    branch_slug: str = Field(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$", max_length=MAX_SLUG)
    commit_subject: str = Field(min_length=1, max_length=MAX_SUBJECT, pattern=r"^[^\n]*$")
    commit_body: str = Field(max_length=MAX_COMMIT_BODY)
    pr_title: str = Field(min_length=1, max_length=MAX_TITLE, pattern=r"^[^\n]*$")
    pr_summary: str = Field(max_length=MAX_SUMMARY)


# Code blocks and code spans are kept as written; links and markup outside them are removed.
_CODE = re.compile(r"(```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)|`[^`\n]+`)", re.DOTALL)
_IMAGE = re.compile(r"!\[([^\]]*)\](?:\([^)]*\)|\[[^\]]*\])")
_LINK = re.compile(r"\[([^\]]+)\](?:\([^)]*\)|\[[^\]]*\])")
_LINK_DEFINITION = re.compile(r"^ {0,3}\[[^\]]+\]:.*(?:\n|$)", re.MULTILINE)
_AUTOLINK = re.compile(r"<((?:https?|ftp)://[^<>\s]+|www\.[^<>\s]+)>", re.IGNORECASE)
_HTML = re.compile(r"<!--.*?(?:-->|\Z)|</?[A-Za-z][A-Za-z0-9-]*(?:\s[^<>]*)?/?>", re.DOTALL)
_BARE_URL = re.compile(r"(?<![\w/`])((?:https?|ftp)://[^\s<>`]+|www\.[^\s<>`]+)", re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏ -‮⁦-⁩]")
_MENTION = re.compile(r"(?<![\w`])@(?=[A-Za-z0-9])")


def clean_title(value: object, limit: int = 80) -> str:
    """A run title: one line, no control or direction characters, mentions neutralised."""
    return _text(value, limit, single_line=True)


def _text(value, limit: int, *, single_line: bool = False) -> str:
    text = _CONTROL.sub("", str(value).replace("\r\n", "\n").replace("\t", " "))
    if single_line:
        text = " ".join(text.split())
    text = _MENTION.sub("@⁠", text).strip()  # A word joiner stops GitHub mention links.
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def plain_markdown(text: str) -> str:
    """Markdown without links, images or HTML; code spans and blocks are left as written.

    Images become their alt text and links their link text. Bare addresses are put in code
    spans, so a reader can still see them but GitHub does not make them clickable.
    """

    def clean(prose: str) -> str:
        prose = _IMAGE.sub(r"\1", prose)
        prose = _LINK.sub(r"\1", prose)
        prose = _LINK_DEFINITION.sub("", prose)
        prose = _AUTOLINK.sub(r"`\1`", prose)
        prose = _HTML.sub("", prose)
        return _BARE_URL.sub(r"`\1`", prose)

    parts = _CODE.split(text)
    # split() with one group alternates prose (even) and code (odd).
    return "".join(part if index % 2 else clean(part) for index, part in enumerate(parts))


def clean_publication_text(raw: object) -> PublicationText | None:
    """Clean the model's publication object; None when it is missing or unusable."""
    if not isinstance(raw, dict) or not all(
        isinstance(raw.get(key), str) for key in SCHEMA["required"]
    ):
        return None
    slug = re.sub(r"[^a-z0-9]+", "-", raw["branch_slug"].lower()).strip("-")[:MAX_SLUG].strip("-")
    subject = _text(raw["commit_subject"], MAX_SUBJECT, single_line=True)
    title = _text(raw["pr_title"], MAX_TITLE, single_line=True)
    if not slug or not subject or not title:
        return None
    return PublicationText(
        branch_slug=slug,
        commit_subject=subject,
        commit_body=_first_bytes(_text(raw["commit_body"], MAX_COMMIT_BODY), MAX_COMMIT_BODY_BYTES),
        pr_title=title,
        pr_summary=_text(plain_markdown(raw["pr_summary"]), MAX_SUMMARY),
    )


def _first_bytes(text: str, size: int) -> str:
    """At most `size` bytes of whole words, with a mark where the rest was left out."""
    raw = text.encode()
    if len(raw) <= size:
        return text
    words = raw[: max(0, size - 3)].decode(errors="ignore")
    kept = re.sub(r"(?<!\s)\s+\S*$", "", words)
    return f"{kept}…" if kept else ""


def shorter_summary(text: PublicationText, less: int) -> PublicationText:
    """The same text with a pull request summary at least `less` bytes shorter."""
    fence = "\n```"
    size = len(text.pr_summary.encode()) - less - len(fence) - 1
    summary = _first_bytes(text.pr_summary, size)
    if summary.count("```") % 2:
        summary += fence  # Otherwise the sections that follow would be part of the code.
    return text.model_copy(update={"pr_summary": summary})


def publication_from_candidate(candidate: dict) -> PublicationText | None:
    saved = candidate.get("publication")
    return PublicationText.model_validate(saved) if saved is not None else None


def head_branch(run_id: UUID, revision: int, text: PublicationText | None) -> str:
    if text is None:
        return f"refactra/{run_id}/r{revision}"
    # The run ID prefix keeps names unique; later result revisions get their own branch.
    suffix = str(run_id)[:8] + (f"-r{revision}" if revision > 1 else "")
    return f"refactra/{text.branch_slug}-{suffix}"


def commit_message(run_id: UUID, revision: int, text: PublicationText | None) -> str:
    if text is None:
        return f"Refactra candidate {run_id} r{revision}"
    body = text.commit_body
    return f"{text.commit_subject}\n\n{body}\n" if body else f"{text.commit_subject}\n"


def _code(value: str) -> str:
    return f"`{_CONTROL.sub('', value).replace('`', chr(39))}`"


def check_notes(validation: list[dict], review: dict | None) -> str:
    """Markdown with every saved check result and the criteria that no passing check covers."""
    lines = []
    for check in validation:
        if check["check_id"] == _PATCH_CHECK:
            name = "The patch applies to the pinned commit"
        else:
            name = ", ".join(map(_code, [check["check_id"], *check["paths"]]))
        reason = plain_markdown(_text(check["reason"] or "", 200, single_line=True))
        lines.append(f"- {name}: {_RESULTS[check['status']]}" + (f". {reason}" if reason else ""))
    unverified = [
        f"- {plain_markdown(_text(criterion['description'], 300, single_line=True))}"
        for criterion in (review or {}).get("criteria", [])
        if not criterion["passing_checks"]
    ]
    if unverified:
        lines += ["", "No passing check covers these, so review them yourself:", "", *unverified]
    return "\n".join(lines)


def text_change_notes(review: dict | None) -> list[str]:
    """Markdown lines for existing text the change reworded or deleted, as harmless code spans."""
    changes = (review or {}).get("text_changes", [])
    notes = [
        f"- {_code(change['path'])}: {_code(change['before'])} "
        + (f"is now {_code(change['after'])}" if change["after"] else "was deleted")
        for change in changes[:MAX_TEXT_NOTES]
    ]
    if len(changes) > MAX_TEXT_NOTES:
        notes.append(f"- and {len(changes) - MAX_TEXT_NOTES} more in the diff")
    return notes


def pull_request_text(
    text: PublicationText | None,
    *,
    commit: str,
    base_sha: str,
    checks: str,
    text_changes: Sequence[str] = (),
) -> dict[str, str]:
    """The draft PR's title and body; the fixed sections are written by Refactra, not the model."""
    sections = [text.pr_summary] if text and text.pr_summary else []
    if checks:
        sections.append(f"### Checks\n\n{checks}")
    if text_changes:
        sections.append("### Existing text changed\n\n" + "\n".join(text_changes))
    sections.append(
        f"---\nPrepared by Refactra from approved commit `{commit}` on pinned base `{base_sha}`."
    )
    title = text.pr_title if text else f"Refactra candidate {commit[:12]}"
    return {"title": title, "body": "\n\n".join(sections)}
