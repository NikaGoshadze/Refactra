"""Characters that make code look different from what it does.

The owner approves a change by reading it. Direction controls reorder a line on the screen,
invisible letters turn one name into another, and a lone carriage return starts a new line of code
that the page shows as part of a comment.
"""

import re

# Joiners and variation selectors inside an emoji or a word of another alphabet are ordinary text.
# After ASCII they are not, except in keycap emoji such as 1\ufe0f\u20e3.
HIDDEN = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180e"
    r"\u200b\u200e\u200f\u2028-\u202e\u2060-\u206f\u3164\ufeff\uffa0\ufff9-\ufffb"
    r"\U000e0000-\U000e01ef]|(?<=[\x00-\x7f])[\u200c\u200d\ufe00-\ufe0f](?!\u20e3)"
)


def _lines(text: str) -> list[str]:
    # A byte order mark at the start of a file and Windows line endings are ordinary.
    return [line.removesuffix("\r") for line in text.removeprefix("\ufeff").split("\n")]


def new_hidden_character(path: str, before: str | None, after: str) -> str | None:
    """Say where a change adds a line with a hidden character; None when there is none."""
    known = set(_lines(before or ""))
    for number, line in enumerate(_lines(after), 1):
        if line not in known and (match := HIDDEN.search(line)):
            return (
                f"{path}:{number} contains the hidden character U+{ord(match[0]):04X}. "
                "Leave it out or write it as an escape sequence."
            )
    return None
