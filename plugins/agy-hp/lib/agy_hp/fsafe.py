"""Filesystem helpers that refuse symlinks and foreign ownership.

The wrapper runs outside Claude's sandbox and writes repository content to
disk, so every directory it writes into must be a real directory owned by
the current user, and every file it creates is private.
"""

from __future__ import annotations

import contextlib
import os
import secrets
import stat
from pathlib import Path
from typing import Optional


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
