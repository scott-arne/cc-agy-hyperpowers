"""Filesystem helpers that refuse symlinks and foreign ownership.

The wrapper runs outside Claude's sandbox and writes repository content to
disk, so every directory it writes into must be a real directory owned by
the current user, and every file it creates is private.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import shutil
import stat
from pathlib import Path
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    import re


class UnsafePathError(Exception):
    """Raised when a path is a symlink, not owned by the user, or too open."""


def cache_root() -> Path:
    """Return the cache root ``~/.cache/agy-hp`` without creating it.

    :returns: The cache root path.
    """
    return Path.home() / ".cache" / "agy-hp"


def ensure_private_dir(path: Path) -> Path:
    """Create ``path`` with mode 0700 if missing, then verify it is safe.

    :param path: Directory to create or check.
    :returns: ``path``.
    :raises UnsafePathError: If ``path`` is a symlink, not a directory, or
        owned by another user, or grants any group or other permission.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(FileExistsError):
        path.mkdir(mode=0o700)
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        msg = f"{path} is not a real directory"
        raise UnsafePathError(msg)
    if st.st_uid != os.getuid():
        msg = f"{path} is not owned by the current user"
        raise UnsafePathError(msg)
    # Refuse rather than chmod: a pre-existing open directory may already
    # have exposed its contents, and the spec says unsafe roots are refused.
    if st.st_mode & 0o077:
        msg = f"{path} is accessible to group or others"
        raise UnsafePathError(msg)
    return path


def write_new_file(path: Path, data: bytes) -> None:
    """Create ``path`` exclusively with mode 0600 and write ``data``.

    :param path: File to create; must not exist, not even as a symlink.
    :param data: Content to write.
    :raises FileExistsError: If ``path`` already exists.
    """
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


def atomic_write(path: Path, data: bytes) -> None:
    """Write ``data`` to a private temporary file and rename it over ``path``.

    :param path: Destination file.
    :param data: Content to write.
    """
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    write_new_file(tmp, data)
    tmp.replace(path)


def read_private_file(path: Path, max_bytes: Optional[int] = None) -> Optional[bytes]:
    """Read a regular, user-owned file whose mode grants nothing to others.

    :param path: File to read.
    :param max_bytes: When set, refuse a file larger than this many bytes.
    :returns: The content, or ``None`` if the file does not exist.
    :raises UnsafePathError: If the file is a symlink, not regular, owned by
        another user, readable or writable by group or others, or too large.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as exc:
        msg = f"{path} is a symlink or cannot be opened"
        raise UnsafePathError(msg) from exc
    too_large = f"{path} is larger than {max_bytes} bytes"
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            msg = f"{path} is not a private regular file"
            raise UnsafePathError(msg)
        if max_bytes is None:
            return fh.read()
        if st.st_size > max_bytes:
            raise UnsafePathError(too_large)
        # Read one byte past the limit: the file may have grown since fstat.
        data = fh.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise UnsafePathError(too_large)
        return data


def remove_tree(path: Path) -> bool:
    """Remove a directory tree a command may have changed.

    A command in a ``commands`` run can set a directory in its copy to mode
    000 or 500, which makes ``shutil.rmtree`` fail. When rmtree fails, owner
    ``rwx`` is restored on every directory and rmtree is retried once
    (removal spec "Removal restores owner permissions and retries once").
    Every chmod goes through a directory descriptor with nofollow, so a link
    a still-running process swaps in cannot redirect it outside the tree.

    :param path: The tree to remove; its parent must be a directory agy-hp
        created and owns.
    :returns: True when ``path`` no longer exists. False when it remains,
        and always False, without touching anything, when ``shutil.rmtree``
        does not resist symlink attacks on this platform.
    """
    if not shutil.rmtree.avoids_symlink_attacks:
        return False
    try:
        shutil.rmtree(path)
    except OSError:
        pass
    else:
        return True
    _restore_owner_permissions(path)
    shutil.rmtree(path, ignore_errors=True)
    return _gone(path)


def _gone(path: Path) -> bool:
    # os.path.lexists reports False on any OSError, which would count a
    # tree behind an unreadable parent as removed.
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _chmod_owner_rwx(name: str, dir_fd: int) -> bool:
    try:
        os.chmod(name, 0o700, dir_fd=dir_fd, follow_symlinks=False)
    except (OSError, ValueError, NotImplementedError):
        # Where fchmodat cannot honour AT_SYMLINK_NOFOLLOW (glibc before
        # 2.32, or any glibc for a symlink), CPython raises ValueError
        # because dir_fd is set; NotImplementedError covers platforms that
        # lack the option altogether.
        return False
    return True


def _ignore_walk_error(_exc: OSError) -> None:
    return None


def _restore_owner_permissions(path: Path) -> None:
    try:
        st = os.lstat(path)
    except OSError:
        return
    if not stat.S_ISDIR(st.st_mode):
        return
    try:
        parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return
    try:
        root_done = _chmod_owner_rwx(path.name, parent_fd)
    finally:
        with contextlib.suppress(OSError):
            os.close(parent_fd)
    if not root_done:
        return
    # remove_tree promises callers no OSError, ValueError or
    # NotImplementedError, so the walk itself is guarded as well as each
    # chmod.
    with contextlib.suppress(OSError, ValueError, NotImplementedError):
        # topdown: each level's directories are opened up before fwalk
        # descends into them.
        for _root, dirs, _files, root_fd in os.fwalk(
            path, topdown=True, follow_symlinks=False, onerror=_ignore_walk_error
        ):
            for name in dirs:
                _chmod_owner_rwx(name, root_fd)


def prunable_cache() -> bool:
    """Report whether directories under the cache root may be pruned.

    :returns: False when ``shutil.rmtree`` does not resist symlink attacks
        on this platform, when the cache root is absent, or when it is not
        a private real directory owned by the user; True otherwise.
    :raises OSError: If the cache root cannot be inspected.
    """
    if not shutil.rmtree.avoids_symlink_attacks:
        return False
    cache = cache_root()
    if not cache.exists() and not cache.is_symlink():
        return False
    try:
        # Same check the run path applies; it never creates an existing dir.
        ensure_private_dir(cache)
    except UnsafePathError:
        return False
    return True


def prune_dirs(root: Path, name_re: re.Pattern[str], max_age_s: float, now: float) -> int:
    """Remove old directories directly under ``root``.

    Only real, user-owned directories whose names match ``name_re`` and
    whose modification time is more than ``max_age_s`` before ``now`` are
    removed, each with :func:`remove_tree`, and only under a real,
    user-owned ``root``. One entry that is not removed does not stop the
    others.

    :param root: Directory whose entries are pruned.
    :param name_re: Pattern an entry's whole name must match.
    :param max_age_s: Age in seconds beyond which an entry is removed.
    :param now: Current time, as from ``time.time()``.
    :returns: Number of directories removed.
    :raises OSError: If ``root`` exists but cannot be inspected.
    """
    try:
        root_stat = os.lstat(root)
    except FileNotFoundError:
        return 0
    if not stat.S_ISDIR(root_stat.st_mode) or root_stat.st_uid != os.getuid():
        return 0
    removed = 0
    with os.scandir(root) as entries:
        for entry in entries:
            if not name_re.fullmatch(entry.name):
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                # Removed or changed by a concurrent prune; the rest still go.
                continue
            if (
                stat.S_ISDIR(st.st_mode)
                and st.st_uid == os.getuid()
                and now - st.st_mtime > max_age_s
                and remove_tree(Path(entry.path))
            ):
                removed += 1
    return removed
