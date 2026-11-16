"""Match Claude Read globs against absolute paths.

One semantics serves launch-time expansion, the wrapper-read checks and
review-diff exclusions, so a path the expansion denies to agy is also a
path the wrapper refuses to read. Globs and paths are normalized absolute
paths compared segment by segment: a ``**`` segment matches zero or more
whole segments, ``*`` and ``?`` never cross ``/``, and ``[...]`` is an
``fnmatch`` character class. Unlike shell globbing, ``*`` also matches a
leading dot, which can only add matches.
"""

from __future__ import annotations

import fnmatch
import sys
import unicodedata
from typing import Callable

# macOS volumes are usually case-insensitive and ``realpath`` does not
# normalize case there, so a case variant of a denied path would slip past.
# Folding case only ever widens a deny: on a case-sensitive volume it
# over-denies, which is the intended fail-closed direction. APFS also
# ignores Unicode normalization, so composed and decomposed spellings of one
# name open the same file; both sides are folded to NFC, which keeps
# ``?`` and ``[...]`` one accented character wide (NFD would split it). ``*``,
# ``?``, ``[``, ``]`` and ``/`` are ASCII and unchanged by NFC and folding.
CASE_INSENSITIVE = sys.platform == "darwin"


def _full_fold(text: str) -> str:
    # APFS folds case fully, so "straße" and "strasse" name one file.
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).casefold())


def _fold_char(char: str) -> str:
    # Full case folding widens a few characters ("ß" becomes "ss"), which
    # would stop ``?`` and ``[...]`` matching them; those take their
    # lowercase instead, keeping every 1:1 fold such as final sigma to sigma.
    # U+0130 alone is two characters wide in lowercase too.
    folded = char.casefold()
    return folded if len(folded) == 1 else char.lower()


def _simple_fold(text: str) -> str:
    # Composed before folding so each character is folded whole (a
    # decomposed Greek iota subscript folds differently from its composed
    # letter), and composed again afterwards because a lowercase base can
    # combine with a following mark that its uppercase form could not.
    composed = unicodedata.normalize("NFC", text)
    return unicodedata.normalize("NFC", "".join(map(_fold_char, composed)))


def _folds() -> tuple[Callable[[str], str], ...]:
    # Neither fold alone is wide enough: the full fold matches what APFS
    # treats as one name, the simple fold keeps wildcards one character
    # wide. A name or glob matches when it does under either, so no deny is
    # narrower than under the full fold.
    return (_full_fold, _simple_fold) if CASE_INSENSITIVE else (str,)


def same(a: str, b: str) -> bool:
    """Return whether two path segments name the same entry.

    :param a: One segment.
    :param b: The other segment.
    :returns: ``True`` when they are equal under either case fold, or
        exactly equal where names are case-sensitive.
    """
    return any(fold(a) == fold(b) for fold in _folds())


def _segments(path: str) -> list[str]:
    return [s for s in path.split("/") if s]


def _reachable(glob: str, path: str) -> list[bool]:
    # reach[j] is True when the already folded glob matches the first j
    # segments of path; a dynamic program keeps repeated `**` segments
    # linear, not exponential.
    parts = _segments(path)
    reach = [True] + [False] * len(parts)
    for segment in _segments(glob):
        if segment == "**":
            for j in range(1, len(parts) + 1):
                reach[j] = reach[j] or reach[j - 1]
        else:
            reach = [False] + [
                reach[j] and fnmatch.fnmatchcase(parts[j], segment) for j in range(len(parts))
            ]
    return reach


def _reaches(glob: str, path: str) -> list[list[bool]]:
    # One reach list per distinct folding of the pair; ASCII names fold the
    # same way under both folds, so they are matched once.
    pairs = dict.fromkeys((fold(glob), fold(path)) for fold in _folds())
    return [_reachable(g, p) for g, p in pairs]


def match(glob: str, path: str) -> bool:
    """Return whether ``glob`` matches ``path`` itself.

    :param glob: An absolute glob without brace sets.
    :param path: A normalized absolute path.
    :returns: ``True`` on a match.
    """
    return any(reach[-1] for reach in _reaches(glob, path))


def covers(glob: str, path: str) -> bool:
    """Return whether ``glob`` matches ``path`` or any of its ancestors.

    A glob naming a directory covers its whole subtree, matching how agy's
    ``read_file(<dir>)`` deny and Claude's directory rules behave.

    :param glob: An absolute glob without brace sets.
    :param path: A normalized absolute path.
    :returns: ``True`` when the path or an ancestor matches.
    """
    return any(any(reach) for reach in _reaches(glob, path))
