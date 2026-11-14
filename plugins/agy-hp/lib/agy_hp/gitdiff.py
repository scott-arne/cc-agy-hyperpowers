"""Build review diffs without letting repository config run programs.

The wrapper runs git outside Claude's sandbox on repositories it does not
control, so every call disables the pager and fsmonitor, and every diff
disables external diff drivers, textconv and every configured filter
driver.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from agy_hp import guards

if TYPE_CHECKING:
    from collections.abc import Sequence

GIT: tuple[str, ...] = ("git", "--no-pager", "-c", "core.fsmonitor=false")
# --no-renames lists both sides of a rename or copy as separate paths, so a
# restricted source path is excluded on its own instead of hiding behind the
# destination name.
SAFE_DIFF: tuple[str, ...] = ("--no-ext-diff", "--no-textconv", "--no-renames")
# Subsection names may contain dots ("filter.a.b.clean"), so the driver name
# is everything between "filter." and the last dot.
# Named so the status strings are not bare literals in raise statements.
_USAGE = "usage-error"
_ERROR = "error"
# Named so the status strings are not bare literals in raise statements.
_USAGE = "usage-error"
_ERROR = "error"
FILTER_KEYS_RE = r"^filter\..+\.(clean|smudge|process|required)$"


class DiffError(Exception):
    """The review diff cannot be built.

    :param status: Contract status (``usage-error`` or ``error``).
    :param reason: Human-readable cause.
    """

    def __init__(self, status: str, reason: str) -> None:  # noqa: D107 - documented on the class
        super().__init__(reason)
        self.status = status
        self.reason = reason


@dataclass(frozen=True)
class ReviewDiff:
    """The diff text and the paths excluded by Claude Read rules."""

    text: str
    excluded: tuple[str, ...]


def _run(root: Path, *args: str, config: Sequence[str] = ()) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [*GIT, *config, *args],
        cwd=root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
    )


def _git(root: Path, *args: str, ok: tuple[int, ...] = (0,), config: Sequence[str] = ()) -> bytes:
    proc = _run(root, *args, config=config)
    if proc.returncode not in ok:
        detail = proc.stderr.decode("utf-8", "replace").strip()
        msg = f"git {args[0]} failed: {detail}"
        raise DiffError(_ERROR, msg)
    return proc.stdout


def _split_z(raw: bytes) -> list[str]:
    return [p for p in raw.decode("utf-8", "surrogateescape").split("\0") if p]


def filter_overrides(root: Path) -> list[str]:
    """Return ``-c`` options that disable every configured filter driver.

    A clean or process filter runs whenever git reads a working-tree file
    for a diff; empty values disable the driver (verified against git with a
    hostile ``.gitattributes``).

    :param root: Repository root.
    :returns: Options to place before the git subcommand.
    """
    # `config --get-regexp` exits 1 when nothing matches.
    raw = _git(root, "config", "--name-only", "--get-regexp", FILTER_KEYS_RE, ok=(0, 1))
    # fullmatch, not match: "$" would accept a key with a trailing newline.
    # Splitting on "\n" only keeps odd Unicode line breaks inside one key.
    keys = [
        key
        for key in raw.decode("utf-8", "surrogateescape").split("\n")
        if re.fullmatch(FILTER_KEYS_RE, key)
    ]
    names = dict.fromkeys(key[len("filter.") : key.rindex(".")] for key in keys)
    options: list[str] = []
    for name in names:
        options += [
            "-c",
            f"filter.{name}.clean=",
            "-c",
            f"filter.{name}.smudge=",
            "-c",
            f"filter.{name}.process=",
            "-c",
            f"filter.{name}.required=false",
        ]
    return options


def repo_root(start: Path) -> Optional[Path]:
    """Return the repository top level containing ``start``, if any.

    :param start: Directory to start from.
    :returns: The top level, or ``None`` outside a repository.
    """
    try:
        proc = _run(start, "rev-parse", "--show-toplevel")
    except OSError:
        return None
    top = proc.stdout.decode("utf-8", "replace").strip()
    return Path(top) if proc.returncode == 0 and top else None


def build_review_diff(
    root: Path, base: Optional[str], patterns: Optional[Sequence[str]]
) -> ReviewDiff:
    """Build the diff ``review`` sends to agy.

    With ``base``: changes since the merge base (committed and uncommitted).
    Without it: ``git diff HEAD``. Untracked, non-ignored files are appended
    as new-file diffs without touching the index. Paths matching a Claude
    Read rule are excluded.

    :param root: Repository root.
    :param base: Base ref, or ``None``.
    :param patterns: Patterns from :func:`guards.read_patterns`.
    :returns: The diff.
    :raises guards.Blocked: When a Claude Read rule is malformed.
    :raises DiffError: Not a repository, bad base, empty diff, or git failure.
    """
    if patterns is None:
        msg = "a Claude Read rule is malformed, so review diffs are refused"
        raise guards.Blocked(msg)
    if repo_root(root) is None:
        msg = f"{root} is not a git repository"
        raise DiffError(_USAGE, msg)
    target = "HEAD"
    if base is not None:
        if base.startswith("-"):
            msg = "--base must not start with '-'"
            raise DiffError(_USAGE, msg)
        proc = _run(root, "merge-base", base, "HEAD")
        if proc.returncode != 0:
            msg = f"cannot find a merge base between {base} and HEAD"
            raise DiffError(_USAGE, msg)
        target = proc.stdout.decode().strip()
    neutral = filter_overrides(root)
    tracked = _split_z(
        _git(root, "diff", "--name-only", "-z", *SAFE_DIFF, target, "--", config=neutral)
    )
    untracked = _split_z(_git(root, "ls-files", "--others", "--exclude-standard", "-z"))
    excluded = tuple(
        p for p in [*tracked, *untracked] if guards.path_matches(str(root / p), patterns)
    )
    exclude_specs = [f":(exclude,literal){p}" for p in tracked if p in excluded]
    parts = [_git(root, "diff", *SAFE_DIFF, target, "--", ".", *exclude_specs, config=neutral)]
    for path in untracked:
        if path in excluded:
            continue
        # --no-index exits 1 when the files differ, which is the normal case here.
        parts.append(
            _git(
                root,
                "diff",
                "--no-index",
                *SAFE_DIFF,
                "--",
                "/dev/null",
                path,
                ok=(0, 1),
                config=neutral,
            )
        )
    text = b"".join(parts).decode("utf-8", "replace")
    if not text.strip():
        msg = "there is nothing to review: the diff is empty"
        raise DiffError(_USAGE, msg)
    return ReviewDiff(text, excluded)
