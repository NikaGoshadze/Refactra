"""Bounded source data for analysis, never trusted instructions or executable commands."""

import math
import re
from dataclasses import dataclass, field

from refactra.repository_inventory import inventory_snapshot
from refactra.repository_selection import (
    MAX_FILE_BYTES,
    MAX_FILES,
    MAX_TOTAL_BYTES,
    FileSelection,
    eligible_file_role,
)
from refactra.repository_snapshot import SourceSnapshot

# Conservative markers; contains_secret below adds known token formats and random strings.
SECRET_MARKERS = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----"
    r"|https?://[^/\s:@]+:[^/\s@]+@"
    r"|\b(?:[a-z0-9]+_)*(?:password|passwd|api[_-]?key|client[_-]?secret|access[_-]?token|private[_-]?key|token|secret)"
    r"\b[\"']?\s*(?::\s*(?:str|string)\s*)?[:=]\s*[\"'][^\"'\r\n]+[\"']",
    re.IGNORECASE,
)
# Credentials with a recognisable format, whatever the variable is called.
KNOWN_TOKENS = re.compile(
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"  # AWS access key ID
    r"|\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{60,}"  # GitHub
    r"|\bsk-(?:proj-|svcacct-|admin-|ant-)?[A-Za-z0-9_-]{20,}"  # OpenAI, Anthropic
    r"|\b[rs]k_(?:live|test)_[A-Za-z0-9]{16,}\b"  # Stripe
    r"|\bxox[abposr]-[A-Za-z0-9-]{10,}|hooks\.slack\.com/services/T[A-Za-z0-9/]+"  # Slack
    r"|\bAIza[0-9A-Za-z_-]{35}\b"  # Google API key
    r"|\bhf_[A-Za-z0-9]{30,}\b|\bnpm_[A-Za-z0-9]{36}\b|\bpypi-AgEIcHlwaS5vcmc[A-Za-z0-9_-]{50,}"
    r"|\b\d{8,10}:AA[A-Za-z0-9_-]{33}\b"  # Telegram bot token
    r"|\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"  # JWT
    r"|[\"']Bearer\s+[A-Za-z0-9._~+/=-]{20,}[\"']",  # A literal bearer token
)
# Quoted strings that look random: long, no spaces, mixed letters and digits. Pure hex (hashes,
# commit SHAs) and UUIDs are ordinary in source and excluded.
_QUOTED = re.compile(r"[\"']([A-Za-z0-9+/=_-]{32,200})[\"']")
_HEX_OR_UUID = re.compile(r"[0-9a-fA-F-]+")
RANDOM_STRING_BITS = 4.5  # Random base64 is about 5-6 bits per character; words are far lower.


def _looks_random(value: str) -> bool:
    if _HEX_OR_UUID.fullmatch(value):
        return False
    if not (re.search(r"[a-z]", value) and re.search(r"[A-Z]", value) and re.search(r"\d", value)):
        return False
    counts = {char: value.count(char) for char in set(value)}
    bits = -sum(n / len(value) * math.log2(n / len(value)) for n in counts.values())
    return bits >= RANDOM_STRING_BITS


def contains_secret(text: str) -> bool:
    """Whether text may hold a credential; callers withhold the whole file when it does.

    Conservative by design: a missed secret would reach the model provider, while a false match
    only leaves one file out of the model's context.
    """
    return bool(
        SECRET_MARKERS.search(text)
        or KNOWN_TOKENS.search(text)
        or any(_looks_random(match) for match in _QUOTED.findall(text))
    )


@dataclass(frozen=True)
class RetrievedFile:
    path: str
    role: str
    start_line: int
    end_line: int
    size_bytes: int
    text: str = field(repr=False)


@dataclass(frozen=True)
class SkippedFile:
    path: str
    reason: str


@dataclass(frozen=True)
class RetrievedContent:
    repository_id: int
    commit_sha: str
    files: tuple[RetrievedFile, ...]
    skipped: tuple[SkippedFile, ...]
    total_bytes: int


def retrieve_selected_content(
    snapshot: SourceSnapshot, selection: FileSelection
) -> RetrievedContent:
    """Read only pinned in-memory bytes, rechecking eligibility, sizes and text each time.

    No disk/network access, repository execution or model calls occur. The caller must
    apply the model's token budget before using this untrusted data in a prompt.
    """
    if (snapshot.repository_id, snapshot.commit_sha) != (
        selection.repository_id,
        selection.commit_sha,
    ):
        raise ValueError("Snapshot and selection must describe the same revision.")
    if len(selection.files) > MAX_FILES or len({item.path for item in selection.files}) != len(
        selection.files
    ):
        raise ValueError("Selection must contain at most eight unique file references.")
    inventory = inventory_snapshot(snapshot)
    sources = {source.path: source for source in snapshot.files}
    files, skipped, total = [], [], 0
    for reference in selection.files:
        source = sources.get(reference.path)
        role = eligible_file_role(reference.path, inventory)
        reason = None
        if source is None:
            reason = "missing_file"
        elif role is None:
            reason = "ineligible_path"
        elif reference.role != role:
            reason = "role_mismatch"
        elif reference.size_bytes != len(source.content):
            reason = "size_mismatch"
        elif len(source.content) > MAX_FILE_BYTES:
            reason = "file_byte_limit"
        else:
            try:
                text = source.content.decode("utf-8-sig")
                if any(ord(char) < 32 and char not in "\t\r\n" for char in text):
                    raise ValueError("Unsupported text")
                if not text:
                    reason = "empty_file"
                elif contains_secret(text):
                    reason = "possible_secret"
                elif total + len(source.content) > MAX_TOTAL_BYTES:
                    reason = "total_byte_limit"
            except (UnicodeError, ValueError):
                reason = "unsupported_text"
        if reason:
            skipped.append(SkippedFile(reference.path, reason))
            continue
        line_count = len(re.split(r"\r\n|\r|\n", text)) - int(text.endswith(("\r", "\n")))
        files.append(RetrievedFile(reference.path, role, 1, line_count, len(source.content), text))
        total += len(source.content)
    return RetrievedContent(
        snapshot.repository_id, snapshot.commit_sha, tuple(files), tuple(skipped), total
    )
