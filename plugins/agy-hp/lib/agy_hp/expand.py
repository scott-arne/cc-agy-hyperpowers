"""Expand Read globs into exact-path agy denies at launch.

agy 1.5.8 ignores ``read_file(regex:...)`` rules (spec fact 13) but honours
``read_file(<path>)``, which denies that path and everything below it. A
glob such as ``.env`` or ``src/**/secret`` therefore becomes one exact deny
per matching workspace entry. This is sound because neither profile lets
agy create, rename or write files, so the set of workspace paths it can
read is fixed when the run starts.

agy 1.5.8 also lets reads under temporary directories through despite
``allowNonWorkspaceAccess: false`` (spec fact 14), so :func:`complement`
lists every entry beside the path from ``/`` to the workspace root and the
``read-only`` profile denies each one by its exact path.

agy compares deny rules case-sensitively while APFS does not (spec fact 15),
so :func:`launch_denies` also denies every ASCII case spelling of each
in-workspace exact path.
"""

# ruff: noqa: PTH100, PTH114, PTH116
# The os.path forms are deliberate: Path.resolve() follows symlinks, and these
# checks need both the spelled and the resolved path.
from __future__ import annotations

import os
import posixpath
import stat
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

from agy_hp import globmatch

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

ENTRY_CAP = 200_000


@dataclass(frozen=True)
class Expansion:
    """Exact paths to deny, or the reason the listing failed."""

    paths: tuple[str, ...]
    failure: Optional[str] = None
    # Entries counted toward the cap, so the walk continues the complement's
    # count instead of starting its own.
    visited: int = 0
    # (st_dev, st_ino) of denied files, for the post-run read check. Excluded
    # from equality so the path list stays the comparable part.
    inodes: frozenset[tuple[int, int]] = field(default=frozenset(), compare=False)

    @property
    def deny_paths(self) -> tuple[str, ...]:
        """Paths for ``read_file`` denies; ``/`` alone when the walk failed.

        :returns: The paths.
        """
        # A failed walk cannot list what to deny, so the category fails closed.
        return ("/",) if self.failure is not None else self.paths

    @property
    def restricted(self) -> tuple[tuple[str, str], ...]:
        """The ``read_file`` restriction a failed walk adds to the result.

        :returns: ``(category, reason)`` pairs.
        """
        return () if self.failure is None else (("read_file", self.failure),)


def _below(path: str, base: str) -> Optional[str]:
    # The part of `path` below `base`, matching the root under the guards'
    # case folding, or None when `path` is not inside `base`.
    parts, head = path.split("/"), base.rstrip("/").split("/")
    if len(parts) < len(head) or any(not globmatch.same(a, b) for a, b in zip(parts, head)):
        return None
    return "/".join(parts[len(head) :])


def _note_inode(inodes: set[tuple[int, int]], path: str) -> None:
    # A denied file that cannot be stat'ed is skipped: the post-run check's
    # path and workspace rules still apply to it. Directories are not read.
    try:
        info = os.stat(path)
    except OSError:
        return
    if not stat.S_ISDIR(info.st_mode):
        inodes.add((info.st_dev, info.st_ino))


@dataclass(frozen=True)
class _Scope:
    # Globs may be resolved against either spelling of a symlinked root, so
    # every entry is matched under each spelling in `bases`.
    bases: tuple[str, ...]
    real: str
    expand_globs: tuple[str, ...]
    read_globs: tuple[str, ...]

    def spellings(self, rel: str) -> tuple[str, ...]:
        return tuple(posixpath.join(b, rel) if rel else b for b in self.bases)

    def matched(self, paths: Sequence[str]) -> bool:
        return any(globmatch.match(g, p) for g in self.expand_globs for p in paths)

    def covered(self, paths: Sequence[str]) -> bool:
        return any(globmatch.covers(g, p) for g in self.read_globs for p in paths)

    def denies(self, rel: str, inodes: set[tuple[int, int]]) -> tuple[tuple[str, ...], bool]:
        # Returns the paths to deny for one entry and whether to prune it;
        # the inode of a denied entry (or its link target) goes into `inodes`.
        own = self.spellings(rel)
        entry = posixpath.join(self.real, rel)
        if not os.path.islink(entry):
            hit = self.matched(own)
            if hit:
                _note_inode(inodes, entry)
            return (own if hit else ()), hit
        target = os.path.realpath(entry)
        out: list[str] = []
        if self.matched(own) or self.covered(own) or self.covered((target,)):
            out += own
        # The target may spell the root in another case on APFS; matching the
        # root under the guards' folding only ever adds denies.
        inner = _below(target, self.real) if self.matched(own) else None
        if inner is not None:
            out += self.spellings(inner)
        if out:
            _note_inode(inodes, entry)
        return tuple(out), False


def expand(
    root: Path,
    expand_globs: Sequence[str],
    read_globs: Sequence[str],
    *,
    cap: int = ENTRY_CAP,
    counted: int = 0,
) -> Expansion:
    """Walk the workspace once and list every entry a Read glob denies.

    Every file, directory and symlink is visited, including dot entries and
    git-ignored files. An entry an expansion glob matches is denied by its
    absolute path, and a matched directory is not descended into because
    the path deny already covers its subtree. Symlinks are never followed:
    one is denied by its own path when that path or its real path is
    covered by any Read glob, and a matched symlink also denies its real
    path when that lies inside the workspace.

    :param root: Workspace root.
    :param expand_globs: Globs from :attr:`translate.Translated.expand`.
    :param read_globs: Every effective Read glob (:func:`guards.read_patterns`).
    :param cap: Maximum entries to visit before failing closed.
    :param counted: Entries already counted toward ``cap``.
    :returns: Sorted, distinct paths, or a failure reason.
    """
    lexical = os.path.normpath(os.path.abspath(root))
    real = os.path.realpath(root)
    scope = _Scope(
        tuple(dict.fromkeys((lexical, real))), real, tuple(expand_globs), tuple(read_globs)
    )
    if scope.matched(scope.spellings("")):
        return Expansion(scope.spellings(""), None, counted)
    errors: list[OSError] = []
    found: set[str] = set()
    inodes: set[tuple[int, int]] = set()
    visited = counted
    for top, dirs, files in os.walk(real, onerror=errors.append):
        rel_top = os.path.relpath(top, real)
        pruned: set[str] = set()
        for name in [*dirs, *files]:
            visited += 1
            if visited > cap:
                msg = f"glob expansion: more than {cap} entries under {lexical}"
                return Expansion((), msg, visited)
            paths, prune = scope.denies(
                name if rel_top == "." else posixpath.join(rel_top, name), inodes
            )
            found.update(paths)
            if prune:
                pruned.add(name)
        dirs[:] = [d for d in dirs if d not in pruned]
    if errors:
        err = errors[0]
        msg = f"glob expansion: cannot read {err.filename}: {err.strerror}"
        return Expansion((), msg, visited)
    return Expansion(tuple(sorted(found)), None, visited, frozenset(inodes))


def _lineage(path: str) -> list[str]:
    # "/a/b" -> ["/", "/a", "/a/b"]
    out = ["/"]
    for part in path.split("/"):
        if part:
            out.append(posixpath.join(out[-1], part))
    return out


def complement(root: Path, *, cap: int = ENTRY_CAP) -> Expansion:
    """List every entry beside the path from ``/`` to the workspace root.

    For each ancestor of the root, from ``/`` down to the root's parent,
    every entry that is not itself on the path is returned: files,
    directories and symlinks alike, none followed. When the root as spelled
    differs from its real path (``/tmp/x`` and ``/private/tmp/x``), the
    ancestors of both spellings are listed and an entry on either path is
    kept, so every sibling is denied under both spellings while neither
    spelling of the workspace is.

    :param root: Workspace root.
    :param cap: Maximum entries to count before failing closed.
    :returns: Sorted, distinct paths, or a failure reason.
    """
    # Path.resolve() would follow symlinks; the spelled path is needed as is.
    lexical = os.path.normpath(os.path.abspath(root))
    spellings = tuple(dict.fromkeys((lexical, os.path.realpath(root))))
    on_path = {p for s in spellings for p in _lineage(s)}
    found: set[str] = set()
    listed: set[str] = set()
    visited = 0
    for spelled in spellings:
        for parent in _lineage(spelled)[:-1]:
            if parent in listed:
                continue
            listed.add(parent)
            try:
                with os.scandir(parent) as entries:
                    names = [entry.name for entry in entries]
            except OSError as exc:
                msg = f"workspace complement: cannot read {parent}: {exc.strerror}"
                return Expansion((), msg, visited)
            visited += len(names)
            if visited > cap:
                return Expansion((), f"workspace complement: more than {cap} entries", visited)
            found.update(
                path for path in (posixpath.join(parent, n) for n in names) if path not in on_path
            )
    return Expansion(tuple(sorted(found)), None, visited)


def literal_paths(deny: Sequence[str]) -> tuple[str, ...]:
    """Pick the exact-path ``read_file`` denies out of translated agy denies.

    :param deny: :attr:`translate.Translated.deny`.
    :returns: The absolute paths, excluding ``read_file(/)`` and regex rules.
    """
    prefix = "read_file("
    return tuple(
        d[len(prefix) : -1]
        for d in deny
        if d.startswith(prefix + "/") and d.endswith(")") and d != "read_file(/)"
    )


def _case_spellings(rel: str) -> list[str]:
    # Every ASCII case spelling of `rel` except `rel` itself.
    letters = [i for i, c in enumerate(rel) if c.isascii() and c.isalpha()]
    out = []
    for mask in range(1, 1 << len(letters)):
        chars = list(rel)
        for bit, i in enumerate(letters):
            if mask >> bit & 1:
                chars[i] = chars[i].swapcase()
        out.append("".join(chars))
    return out


def case_variants(
    root: Path, paths: Sequence[str], *, cap: int = ENTRY_CAP, counted: int = 0
) -> Expansion:
    """Spell each in-workspace path in every other ASCII case.

    Only the part below the workspace root varies, and each variant is
    emitted under every spelling of the root (spelled and real). The count
    of ``2**k`` spellings for ``k`` letters is checked against ``cap``
    before any spelling is generated. Paths outside the workspace get none.

    :param root: Workspace root.
    :param paths: Exact paths already denied.
    :param cap: Maximum entries to count before failing closed.
    :param counted: Entries already counted toward ``cap``.
    :returns: The new paths only, or a failure reason.
    """
    lexical = os.path.normpath(os.path.abspath(root))
    roots = tuple(dict.fromkeys((lexical, os.path.realpath(root))))
    known = set(paths)
    rels: dict[str, None] = {}
    for path in paths:
        rel = next((below for r in roots if (below := _below(path, r))), None)
        if rel is not None:
            rels[rel.lstrip("/")] = None
    total = counted
    for rel in rels:
        letters = sum(c.isascii() and c.isalpha() for c in rel)
        emitted = sum(posixpath.join(r, rel) in known for r in roots)
        total += (1 << letters) * len(roots) - emitted
        if total > cap:
            return Expansion((), f"case variants: more than {cap} entries", total)
    found = {
        posixpath.join(r, spelling)
        for rel in rels
        for spelling in _case_spellings(rel)
        for r in roots
    }
    # Under a root spelling no rule emitted, the original spelling is still new.
    found.update(posixpath.join(r, rel) for rel in rels for r in roots)
    return Expansion(tuple(sorted(found - known)), None, total)


def launch_denies(
    root: Path,
    expand_globs: Sequence[str],
    read_globs: Sequence[str],
    *,
    cap: int = ENTRY_CAP,
    literal: Sequence[str] = (),
) -> Expansion:
    """Return every exact-path ``read_file`` deny a ``read-only`` run needs.

    The workspace complement is always listed; the workspace walk runs only
    when an expansion glob exists. Where file names are case-insensitive,
    every in-workspace exact path (from the walk or ``literal``) also gets
    one deny per other ASCII case spelling. All of it counts toward one
    ``cap``, and a failure in any part fails the ``read_file`` category
    closed.

    :param root: Workspace root.
    :param expand_globs: Globs from :attr:`translate.Translated.expand`.
    :param read_globs: Every effective Read glob (:func:`guards.read_patterns`).
    :param cap: Maximum entries to count before failing closed.
    :param literal: Exact paths from literal Read rules
        (:func:`literal_paths`); they are already denied, so only their case
        variants and inodes are added here.
    :returns: Sorted, distinct paths, or a failure reason.
    """
    outside = complement(root, cap=cap)
    if outside.failure is not None:
        return outside
    inside = Expansion((), None, outside.visited)
    if expand_globs:
        inside = expand(root, expand_globs, read_globs, cap=cap, counted=outside.visited)
        if inside.failure is not None:
            return inside
    inodes = set(inside.inodes)
    for path in literal:
        _note_inode(inodes, path)
    paths = tuple(sorted({*outside.paths, *inside.paths}))
    visited = inside.visited
    if globmatch.CASE_INSENSITIVE:
        extra = case_variants(root, [*inside.paths, *literal], cap=cap, counted=visited)
        if extra.failure is not None:
            return extra
        paths = tuple(sorted({*paths, *extra.paths}))
        visited = extra.visited
    return Expansion(paths, None, visited, frozenset(inodes))
