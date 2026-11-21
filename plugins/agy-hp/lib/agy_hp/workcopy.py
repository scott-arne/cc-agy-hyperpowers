"""Copy the working tree into a commands run's private workspace.

The copy (commands spec "The copy") holds tracked files with their
working-tree content and untracked files that are not ignored, never
``.git`` and never a file a Claude Read rule covers. agy runs shell
commands inside it under its terminal sandbox, so nothing a command
changes reaches the user's repository, and the copy is removed once the
run is classified.
"""

# ruff: noqa: PTH102, PTH108, PTH112, PTH115, PTH117, PTH118, PTH120, PTH211
# The os.path forms are deliberate: the checks need the spelled and the real
# path side by side, and a symbolic link must never be followed by accident.
from __future__ import annotations

import os
import posixpath
import stat
from dataclasses import dataclass
from math import ceil
from typing import TYPE_CHECKING, Optional

from agy_hp import fsafe, gitdiff, guards, runner

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

ENTRY_CAP = 25_000
BYTE_CAP = 256 * 1024 * 1024
# Keeps a job's result far below its 1 MiB limit (companion spec "Job records").
RESTRICTED_LIST_CAP = 100
WORKSPACE = "workspace"
TMP_NAME = ".agy-hp-tmp"
_MIB = 1024 * 1024
_USAGE = "usage-error"
_ERROR = "error"


class CopyError(Exception):
    """The copy cannot be made.

    :param status: Contract status (``usage-error`` or ``error``).
    :param reason: Human-readable cause.
    """

    def __init__(self, status: str, reason: str) -> None:  # noqa: D107 - documented on the class
        super().__init__(reason)
        self.status = status
        self.reason = reason


@dataclass(frozen=True)
class Copy:
    """A finished copy and what Claude's Read rules kept out of it."""

    root: Path
    tmpdir: Path
    restricted: tuple[dict[str, str], ...]


@dataclass(frozen=True)
class _Entry:
    rel: str
    mode: int
    size: int
    # The link text for a symbolic link, None for a regular file.
    link: Optional[str]


def _inside(path: str, base: str) -> bool:
    return path == base or path.startswith(base.rstrip("/") + "/")


def _too_large(size: str) -> CopyError:
    return CopyError(
        _USAGE,
        f"the working tree has {size} MiB; the commands profile copies at most "
        f"{BYTE_CAP // _MIB} MiB",
    )


def _raced(rel: str) -> CopyError:
    return CopyError(_ERROR, f"a file changed while the copy was made: {rel}; try again")


def _cannot_read(rel: str, exc: OSError) -> CopyError:
    text = exc.strerror if exc.strerror is not None else str(exc)
    return CopyError(_ERROR, f"cannot read {rel}: {text}")


def _exists(real_root: str, rel: str) -> bool:
    try:
        os.lstat(os.path.join(real_root, rel))
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise _cannot_read(rel, exc) from exc
    return True


def _is_reserved(rel: str) -> bool:
    # Case-insensitive: on a case-insensitive file system a variant such as
    # ".AGY-HP-TMP" is the same entry as the temporary directory, and refusing
    # it everywhere keeps the outcome the same on every file system.
    first = rel.split("/", 1)[0]
    return first.casefold() == TMP_NAME.casefold()


def _reserved_name() -> CopyError:
    msg = f"the project has an entry named {TMP_NAME}, which the commands profile needs"
    return CopyError(_USAGE, msg)


def _entry(real_root: str, rel: str, patterns: Sequence[str]) -> tuple[Optional[_Entry], bool]:
    """Return the entry to copy for ``rel`` and whether a Read rule covers it."""
    src = os.path.join(real_root, rel)
    try:
        st = os.lstat(src)
    except (FileNotFoundError, NotADirectoryError):
        return None, False
    except OSError as exc:
        # A path git lists but agy-hp cannot look at (under a directory
        # without search permission) fails the run rather than being left out
        # silently; the scan runs before the workspace exists.
        raise _cannot_read(rel, exc) from exc
    # A tracked directory replaced by a link out of the repository must
    # contribute nothing.
    parent = os.path.realpath(os.path.dirname(src))
    if not _inside(parent, real_root) or not os.path.isdir(parent):
        return None, False
    link: Optional[str] = None
    if stat.S_ISLNK(st.st_mode):
        try:
            link = os.readlink(src)
        except OSError as exc:
            # Removed or replaced by another kind of entry after the lstat.
            raise _raced(rel) from exc
        if os.path.isabs(link) or not _inside(os.path.realpath(src), real_root):
            return None, False
    elif not stat.S_ISREG(st.st_mode):
        return None, False
    # path_matches tries the real path too, so a link to a Read-denied file
    # is covered and named in restricted like the file itself.
    if guards.path_matches(src, patterns):
        return None, True
    return _Entry(rel, st.st_mode, st.st_size, link), False


def _make_parents(root: Path, parent: str, created: set[str]) -> bool:
    """Create the copy's directories down to ``parent``.

    :returns: ``False`` when one exists as anything agy-hp did not create as
        a directory (an earlier entry's file or link), so nothing is written
        through it.
    """
    if parent in created:
        return True
    parts = parent.split("/")
    for i in range(1, len(parts) + 1):
        rel = "/".join(parts[:i])
        if rel in created:
            continue
        try:
            os.mkdir(os.path.join(root, rel), 0o700)
        except FileExistsError:
            return False
        created.add(rel)
    return True


def _read(src: str, rel: str, patterns: Sequence[str], real_root: str, budget: int) -> bytes:
    try:
        return guards.open_checked(src, patterns, max_bytes=budget, within=real_root)
    except guards.TooLarge as exc:
        size = f"more than {BYTE_CAP // _MIB}"
        raise _too_large(size) from exc
    except (guards.ReadRaced, guards.Blocked, guards.Unreadable, FileNotFoundError) as exc:
        # Replaced by another kind of file, by a link out of the project or
        # to a Read-denied file, or removed, after it was listed.
        raise _raced(rel) from exc
    except OSError as exc:
        # The guards exceptions are not OSError subclasses and
        # FileNotFoundError is caught above, so what reaches here is a file
        # that exists but cannot be read (no permission, an I/O error), which
        # trying again does not fix.
        raise _cannot_read(rel, exc) from exc


def _write(
    root: Path, real_root: str, entries: Sequence[_Entry], patterns: Sequence[str]
) -> list[str]:
    """Write the entries into the copy.

    :returns: The paths of the symbolic links written, for
        :func:`_drop_escaping_links`.
    """
    created = {""}
    budget = BYTE_CAP
    links: list[str] = []
    for entry in entries:
        if not _make_parents(root, posixpath.dirname(entry.rel), created):
            continue
        src = os.path.join(real_root, entry.rel)
        dest = os.path.join(root, entry.rel)
        if entry.link is not None:
            try:
                text = os.readlink(src)
            except OSError as exc:
                raise _raced(entry.rel) from exc
            if text != entry.link:
                raise _raced(entry.rel)
            length = len(os.fsencode(text))
            if length > budget:
                # Link text counts against the cap like file content, so a
                # file that grew after the listing cannot leave room for it.
                size = f"more than {BYTE_CAP // _MIB}"
                raise _too_large(size)
            try:
                os.symlink(text, dest)
            except FileExistsError:
                # A directory created for an earlier entry holds this name
                # (a tracked directory now replaced by an in-project link).
                continue
            links.append(dest)
            budget -= length
            continue
        data = _read(src, entry.rel, patterns, real_root, budget)
        mode = 0o700 if entry.mode & 0o111 else 0o600
        try:
            fd = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as fh:
            # The umask could narrow the mode; the copy's modes are fixed.
            os.fchmod(fh.fileno(), mode)
            fh.write(data)
        budget -= len(data)
    return links


def _drop_escaping_links(root: Path, links: Sequence[str]) -> None:
    """Remove copied links that resolve outside the copy.

    A link that resolved inside the repository can still leave the copy,
    because the copy resolves its text from a different place: with
    ``here -> .``, the link ``back -> here/../<repository name>/a.txt``
    re-enters the repository by its directory name, which the copy does not
    have. Removing one link changes where a link through it resolves, so
    the check repeats until a pass removes nothing. agy has not started, so
    nothing else writes to the copy during the check.
    """
    real_root = os.path.realpath(root)
    remaining = list(links)
    while remaining:
        escaping = {d for d in remaining if not _inside(os.path.realpath(d), real_root)}
        if not escaping:
            return
        for dest in escaping:
            os.unlink(dest)
        remaining = [d for d in remaining if d not in escaping]


def _restricted(covered: Sequence[str]) -> tuple[dict[str, str], ...]:
    shown = [{"category": "copy", "rule": rel} for rel in covered[:RESTRICTED_LIST_CAP]]
    rest = len(covered) - RESTRICTED_LIST_CAP
    if rest > 0:
        shown.append({"category": "copy", "rule": f"{rest} more files"})
    return tuple(shown)


def make_copy(project_root: Path, run_dir: Path, patterns: Optional[Sequence[str]]) -> Copy:
    """Copy the working tree of ``project_root`` into ``<run_dir>/workspace``.

    Entries are listed, filtered and counted before anything is written, so
    a cap or an all-denied tree fails without creating the copy.

    :param project_root: Repository top level.
    :param run_dir: The run directory; the copy goes in its ``workspace``.
    :param patterns: Claude Read globs (:func:`guards.read_patterns`), or
        ``None`` when a Read rule is unusable.
    :returns: The copy, its temporary directory and the Read-rule exclusions.
    :raises guards.Blocked: When ``patterns`` is ``None``.
    :raises CopyError: For the caps, an all-denied tree, a ``.agy-hp-tmp``
        entry, a file that changed while the copy was made, or a file the
        copy cannot read.
    :raises gitdiff.DiffError: When git cannot list the working tree.
    """
    if patterns is None:
        raise guards.Blocked(guards.READ_RULES_UNUSABLE)
    real_root = os.path.realpath(project_root)
    # A nested repository is listed as "<dir>/"; it is a directory and skipped.
    listed = list(dict.fromkeys(p.rstrip("/") for p in gitdiff.list_worktree(project_root)))
    # Only an entry that exists conflicts with the copy's temporary directory;
    # a tracked one deleted from the working tree is skipped like any other.
    present = (p for p in listed if _is_reserved(p))
    if any(_exists(real_root, p) for p in present):
        raise _reserved_name()
    entries: list[_Entry] = []
    covered: list[str] = []
    for rel in listed:
        entry, is_covered = _entry(real_root, rel, patterns)
        if is_covered:
            covered.append(rel)
        elif entry is not None:
            entries.append(entry)
    # The pre-check and the scan are separate looks at the file system, so a
    # reserved path that reappeared in between is caught here from the scan's
    # own lstat result, before the workspace exists.
    if any(_is_reserved(rel) for rel in (*covered, *(e.rel for e in entries))):
        raise _reserved_name()
    if covered and not entries:
        msg = "Claude Read rules deny every file in the project"
        raise CopyError(_USAGE, msg)
    if len(entries) > ENTRY_CAP:
        msg = (
            f"the working tree has {len(entries)} files; the commands profile copies at most "
            f"{ENTRY_CAP}"
        )
        raise CopyError(_USAGE, msg)
    total = sum(e.size for e in entries)
    if total > BYTE_CAP:
        raise _too_large(str(ceil(total / _MIB)))
    root = run_dir / WORKSPACE
    root.mkdir(mode=0o700)
    _drop_escaping_links(root, _write(root, real_root, entries, patterns))
    tmpdir = root / TMP_NAME
    tmpdir.mkdir(mode=0o700)
    return Copy(root, tmpdir, _restricted(covered))


def remove_copy(run_dir: Path) -> None:
    """Remove ``<run_dir>/workspace``, ignoring errors.

    Processes whose working directory is in the copy are terminated first
    (:func:`runner.terminate_processes_in`): a command can leave one running
    outside agy's process group and tree, and only its working directory
    still ties it to the run (commands spec "Leftover processes").

    The seven-day prune removes whatever is left. Removal goes through
    :func:`fsafe.remove_tree`, which needs rmtree's resistance to symlink
    attacks, because a process a command started may still be running and
    could swap a directory for a link, and which restores owner permissions
    a command removed (removal spec).

    :param run_dir: The run directory.
    """
    path = run_dir / WORKSPACE
    try:
        st = os.lstat(path)
    except OSError:
        return
    if not stat.S_ISDIR(st.st_mode):
        return
    runner.terminate_processes_in(path)
    fsafe.remove_tree(path)
