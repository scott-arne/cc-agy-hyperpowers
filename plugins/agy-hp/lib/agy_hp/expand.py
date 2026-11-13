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
"""

# ruff: noqa: PTH100, PTH114
# The os.path forms are deliberate: Path.resolve() follows symlinks, and these
# checks need both the spelled and the resolved path.
from __future__ import annotations

import os
import posixpath
from dataclasses import dataclass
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


def _inside(path: str, base: str) -> bool:
    return path == base or path.startswith(base.rstrip("/") + "/")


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

    def denies(self, rel: str) -> tuple[tuple[str, ...], bool]:
        # Returns the paths to deny for one entry and whether to prune it.
        own = self.spellings(rel)
        entry = posixpath.join(self.real, rel)
        if not os.path.islink(entry):
            hit = self.matched(own)
            return (own if hit else ()), hit
        target = os.path.realpath(entry)
        out: list[str] = []
        if self.matched(own) or self.covered(own) or self.covered((target,)):
            out += own
        if self.matched(own) and _inside(target, self.real):
            out += self.spellings(os.path.relpath(target, self.real))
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
    visited = counted
    for top, dirs, files in os.walk(real, onerror=errors.append):
        rel_top = os.path.relpath(top, real)
        pruned: set[str] = set()
        for name in [*dirs, *files]:
            visited += 1
            if visited > cap:
                msg = f"glob expansion: more than {cap} entries under {lexical}"
                return Expansion((), msg, visited)
            paths, prune = scope.denies(name if rel_top == "." else posixpath.join(rel_top, name))
            found.update(paths)
            if prune:
                pruned.add(name)
        dirs[:] = [d for d in dirs if d not in pruned]
    if errors:
        err = errors[0]
        msg = f"glob expansion: cannot read {err.filename}: {err.strerror}"
        return Expansion((), msg, visited)
    return Expansion(tuple(sorted(found)), None, visited)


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


def launch_denies(
    root: Path, expand_globs: Sequence[str], read_globs: Sequence[str], *, cap: int = ENTRY_CAP
) -> Expansion:
    """Return every exact-path ``read_file`` deny a ``read-only`` run needs.

    The workspace complement is always listed; the workspace walk runs only
    when an expansion glob exists. Both count toward one ``cap``, and a
    failure in either fails the ``read_file`` category closed.

    :param root: Workspace root.
    :param expand_globs: Globs from :attr:`translate.Translated.expand`.
    :param read_globs: Every effective Read glob (:func:`guards.read_patterns`).
    :param cap: Maximum entries to count before failing closed.
    :returns: Sorted, distinct paths, or a failure reason.
    """
    outside = complement(root, cap=cap)
    if outside.failure is not None or not expand_globs:
        return outside
    inside = expand(root, expand_globs, read_globs, cap=cap, counted=outside.visited)
    if inside.failure is not None:
        return inside
    return Expansion(tuple(sorted({*outside.paths, *inside.paths})), None, inside.visited)
