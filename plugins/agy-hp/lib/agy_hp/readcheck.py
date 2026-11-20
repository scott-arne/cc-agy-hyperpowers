"""Check, after agy exits, that no completed read reached a denied file.

agy compares ``read_file`` deny rules as text, so a spelling no rule covers
(a Unicode variant, or a case variant outside the workspace) can still open
a denied file (spec fact 15). The wrapper cannot recall what such a read
sent to the model provider, but it can withhold the answer and the files
that carry the content.
"""

# ruff: noqa: PTH116, PTH118, PTH120
# The os.path forms are deliberate: the checks need the spelled path, the
# real path, and the device and inode of every directory on the way.
from __future__ import annotations

import os
from typing import TYPE_CHECKING, Optional

from agy_hp import guards, locate

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from pathlib import Path

    from agy_hp.events import Stream

READ_CLASS = "governed:read_file"
# agy 1.5.8 and 1.5.9 name the read step's parameter "Path". Any other shape
# counts as a missing path, which is a violation.
PATH_KEY = "Path"
NO_PATH = "<read_file step without a path>"


def _is_read_tool(tool: str) -> bool:
    return locate.MODEL_FACING_TOOLS.get(tool) == READ_CLASS or any(
        inventory.get(tool) == READ_CLASS for inventory in locate.TOOL_INVENTORY.values()
    )


def _stat_id(path: str) -> Optional[tuple[int, int]]:
    try:
        info = os.stat(path)
    except OSError:
        return None
    return info.st_dev, info.st_ino


def _violates(
    path: str,
    root: str,
    root_id: Optional[tuple[int, int]],
    denied: Collection[tuple[int, int]],
    patterns: Optional[Sequence[str]],
) -> bool:
    # agy resolves a relative path against its workdir, not the wrapper's cwd.
    path = os.path.join(root, path)
    ident = _stat_id(path)
    # A rule list the wrapper could not parse cannot clear any read.
    if ident is None or patterns is None or root_id is None or ident in denied:
        return True
    # path_matches tries the real path as well as the normalized one.
    if guards.path_matches(path, patterns):
        return True
    # Every directory on the real path, the file included, is tried against
    # the root's identity, so a symlink or ``..`` out of the workspace fails.
    current = os.path.realpath(path)
    while True:
        if _stat_id(current) == root_id:
            return False
        parent = os.path.dirname(current)
        if parent == current:
            return True
        current = parent


def violations(
    stream: Stream,
    *,
    profile: str,
    root: Path,
    denied: Collection[tuple[int, int]],
    patterns: Optional[Sequence[str]],
) -> list[str]:
    """List the completed reads that policy forbids.

    :param stream: The parsed agy stream.
    :param profile: The run's profile; any read violates ``sealed``. For
        ``read-only`` and ``commands`` a read is judged against ``root``,
        ``denied`` and ``patterns``; the commands profile passes its copy as
        ``root`` and no ``denied`` files.
    :param root: Workspace root.
    :param denied: ``(st_dev, st_ino)`` of files denied at launch.
    :param patterns: Claude Read globs (:func:`guards.read_patterns`), or
        ``None`` when a rule was malformed.
    :returns: The distinct violating paths in step order; a step with no
        path parameter is listed as :data:`NO_PATH`.
    """
    root_id = _stat_id(str(root))
    found: dict[str, None] = {}
    for step in stream.steps:
        if step.state != "DONE" or not _is_read_tool(step.tool):
            continue
        value = step.parameters.get(PATH_KEY)
        path = value if isinstance(value, str) and value else None
        if path is None:
            found[NO_PATH] = None
        elif profile == "sealed" or _violates(path, str(root), root_id, denied, patterns):
            found[path] = None
    return list(found)
