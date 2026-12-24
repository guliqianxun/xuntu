"""Find a passage the model copied in the text it was copied from (#57).

What is kept is always the source's own span: the comparison only decides which span. Both sides
are compared one character group at a time (a base character with the combining marks after it),
each folded with NFKC, so a decomposed accent, a ligature or a full-width digit matches the plain
form; whitespace and soft hyphens are left out, curly quotes count as straight ones and every dash
as a hyphen. A hyphen at a line end may be in the copy or not. Letter case must match.
"""

from __future__ import annotations

import re
import unicodedata

SOFT_HYPHEN = "­"
_FOLD = str.maketrans(
    {
        "‘": "'",
        "’": "'",
        "‚": "'",
        "‛": "'",
        "′": "'",
        "“": '"',
        "”": '"',
        "„": '"',
        "‟": '"',
        "″": '"',
        "«": '"',
        "»": '"',
        "‐": "-",
        "‑": "-",
        "‒": "-",
        "–": "-",
        "—": "-",
        "―": "-",
        "−": "-",
        "﹣": "-",
    }
)
#: What a copy may carry at either end where the model was shown a cut passage.
_ENDS = re.compile(r"^(?:\s|…|\.\.\.|⋯)+|(?:\s|…|\.\.\.|⋯)+$")
_ELIDED = re.compile(r"…|\.\.\.|⋯")


def _groups(text: str) -> list[tuple[int, int]]:
    """Each base character with the combining marks that follow it, as (start, end)."""
    spans: list[tuple[int, int]] = []
    for index, char in enumerate(text):
        if spans and unicodedata.combining(char):
            spans[-1] = (spans[-1][0], index + 1)
        else:
            spans.append((index, index + 1))
    return spans


def _folded(group: str) -> str:
    return "".join(
        char
        for char in unicodedata.normalize("NFKC", group).translate(_FOLD)
        if not char.isspace() and char != SOFT_HYPHEN
    )


def _index(text: str, drop_line_end_hyphens: bool) -> tuple[str, list[tuple[int, int]]]:
    """The folded text and, for each of its characters, the source span it came from."""
    folded: list[str] = []
    origin: list[tuple[int, int]] = []
    for start, end in _groups(text):
        piece = _folded(text[start:end])
        if drop_line_end_hyphens and piece == "-" and _line_end_after(text, end):
            continue
        for char in piece:
            folded.append(char)
            origin.append((start, end))
    return "".join(folded), origin


def _line_end_after(text: str, at: int) -> bool:
    """Whether only whitespace with a line break stands between `at` and the next character."""
    rest = text[at:]
    gap = rest[: len(rest) - len(rest.lstrip())]
    return "\n" in gap and len(gap) < len(rest)


def trim(quote: str) -> str:
    """The copy without the whitespace and ellipses a cut passage leaves at its ends."""
    return _ENDS.sub("", quote)


def elided(quote: str) -> bool:
    """Whether the copy leaves something out in its middle."""
    return bool(_ELIDED.search(trim(quote)))


def folded_length(quote: str) -> int:
    return len(_index(quote, False)[0])


def locate(text: str, quote: str) -> tuple[int, int] | None:
    """Where `quote` sits in `text` (start, end of the source's own span), or None."""
    wanted = _index(quote, False)[0]
    if not wanted:
        return None
    for drop in (False, True):
        folded, origin = _index(text, drop)
        at = folded.find(wanted)
        if at >= 0:
            return origin[at][0], origin[at + len(wanted) - 1][1]
    return None


def number_in(text: str, number: int) -> bool:
    """Whether `number` stands in `text` as a number of its own (no digit right before or after).
    Only that: whether it is a year is for the reader to judge."""
    plain = unicodedata.normalize("NFKC", text).replace("\u2212", "-")
    # A year before zero needs its own sign: the hyphen of "post-1998" is not one.
    before = r"(?<!\w)" if number < 0 else r"(?<!\d)"
    return re.search(rf"{before}{number}(?!\d)", plain) is not None
