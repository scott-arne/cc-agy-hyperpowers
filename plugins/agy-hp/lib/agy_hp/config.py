"""The user-level agy-hp config: which triggers Claude runs agy at on its own.

Every trigger is off unless the file turns it on, and a file that cannot be
read turns them all off, so a damaged config never starts an agy run.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import stat
from pathlib import Path
from typing import TYPE_CHECKING

from agy_hp import fsafe

if TYPE_CHECKING:
    from collections.abc import Mapping

TRIGGERS: tuple[str, ...] = ("change-done", "commit", "stuck", "design", "ui")
SCHEMA = 1
MAX_BYTES = 64 * 1024
_USAGE = "usage-error"
_ERROR = "error"


class ConfigError(Exception):
    """The config cannot be read or written, or a trigger list is invalid.

    :param status: Contract status (``usage-error`` or ``error``).
    :param reason: Human-readable cause.
    """

    def __init__(self, status: str, reason: str) -> None:  # noqa: D107 - documented on the class
        super().__init__(reason)
        self.status = status
        self.reason = reason


class NotDurableError(ConfigError):
    """The new file replaced the old one, but the directory fsync after it failed.

    :param triggers: The settings written, which every reader now sees.
    :param cause: The failed fsync.
    """

    def __init__(self, triggers: dict[str, bool], cause: OSError) -> None:  # noqa: D107 - documented on the class
        super().__init__(
            _ERROR, f"the new settings are in place but may not survive a crash: {cause}"
        )
        self.triggers = triggers


def all_off() -> dict[str, bool]:
    """Return every trigger set to off.

    :returns: A new mapping from each trigger name to ``False``.
    """
    return dict.fromkeys(TRIGGERS, False)


def config_path() -> Path:
    """Return the config file path without touching the filesystem.

    :returns: ``$XDG_CONFIG_HOME/agy-hp/config.json`` when the variable is a
        non-empty absolute path, otherwise ``~/.config/agy-hp/config.json``.
    """
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    # The XDG spec says a relative value is invalid and must be ignored.
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".config"
    return base / "agy-hp" / "config.json"


def _remove_it(path: Path, what: str) -> ConfigError:
    # /agy-hp:setup looks for "remove it" to tell a refused entry from a
    # malformed file that a write would replace.
    return ConfigError(_ERROR, f"{path} is {what}; remove it, then run /agy-hp:setup again")


def _malformed(path: Path, detail: str) -> ConfigError:
    return ConfigError(_ERROR, f"{path} is not a valid agy-hp config: {detail}")


def _entry_exists(path: Path) -> bool:
    """Report whether ``path`` exists, refusing anything but a regular file."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        raise _remove_it(path, "a symlink")
    if not stat.S_ISREG(st.st_mode):
        raise _remove_it(path, "not a regular file")
    return True


def read_triggers(path: Path) -> dict[str, bool]:
    """Read the trigger settings.

    :param path: The config file, normally :func:`config_path`.
    :returns: Every trigger name mapped to whether it is on; all off when
        the file does not exist.
    :raises ConfigError: With status ``error`` when the file is a symlink,
        not a regular file, unreadable or malformed.
    """
    try:
        if not _entry_exists(path):
            return all_off()
        # O_NONBLOCK: an entry swapped for a FIFO after the check must not
        # hang the SessionStart hook until its timeout.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                raise _remove_it(path, "not a regular file")
            # One byte past the limit: the file may have grown since the check.
            raw = fh.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return all_off()
    except OSError as exc:
        raise ConfigError(_ERROR, f"cannot read {path}: {exc}") from exc
    return _parse(path, raw)


def _parse(path: Path, raw: bytes) -> dict[str, bool]:
    if len(raw) > MAX_BYTES:
        raise _malformed(path, f"it is larger than {MAX_BYTES} bytes")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        # ValueError covers both bad UTF-8 and bad JSON; deep nesting within
        # the size limit raises RecursionError.
        raise _malformed(path, "it is not valid JSON") from exc
    if not isinstance(data, dict):
        raise _malformed(path, "it is not a JSON object")
    schema = data.get("schema")
    # bool is an int subclass, so true would otherwise pass as 1.
    if type(schema) is not int or schema != SCHEMA:
        raise _malformed(path, f"schema must be {SCHEMA}")
    triggers = data.get("triggers", {})
    if not isinstance(triggers, dict):
        raise _malformed(path, "triggers must be an object")
    settings = all_off()
    for name in TRIGGERS:
        value = triggers.get(name, False)
        if not isinstance(value, bool):
            raise _malformed(path, f"trigger {name} must be true or false")
        settings[name] = value
    return settings


def parse_list(value: str) -> dict[str, bool]:
    """Turn a ``--triggers`` value into settings.

    :param value: Comma-separated trigger names, or ``none``.
    :returns: The named triggers on and the rest off.
    :raises ConfigError: With status ``usage-error`` for an unknown, empty
        or repeated element, or ``none`` combined with names.
    """
    items = value.split(",")
    settings = all_off()
    if items == ["none"]:
        return settings
    for item in items:
        if not item:
            msg = "--triggers has an empty element"
            raise ConfigError(_USAGE, msg)
        if item == "none":
            msg = "--triggers none cannot be combined with trigger names"
            raise ConfigError(_USAGE, msg)
        if item not in settings:
            msg = f"unknown trigger {item!r}; choose from {', '.join(TRIGGERS)} or none"
            raise ConfigError(_USAGE, msg)
        if settings[item]:
            msg = f"trigger {item} is named twice"
            raise ConfigError(_USAGE, msg)
        settings[item] = True
    return settings


def write_triggers(path: Path, triggers: Mapping[str, bool]) -> dict[str, bool]:
    """Replace the config file with ``triggers``.

    The rename is the commit point: a failure before it keeps the old file,
    and a crash leaves either the old file or the new one.

    :param path: The config file, normally :func:`config_path`.
    :param triggers: Settings to write; missing triggers are written as off.
    :returns: The settings written.
    :raises ConfigError: When the directory or an existing entry is unsafe,
        or the write fails before the rename.
    :raises NotDurableError: When the directory fsync after the rename fails.
    """
    settings = {name: bool(triggers.get(name, False)) for name in TRIGGERS}
    directory = path.parent
    try:
        fsafe.ensure_private_dir(directory)
        _entry_exists(path)
    except (OSError, fsafe.UnsafePathError) as exc:
        raise ConfigError(_ERROR, f"cannot use {directory}: {exc}") from exc
    data = (json.dumps({"schema": SCHEMA, "triggers": settings}) + "\n").encode()
    tmp = directory / f".{path.name}.{secrets.token_hex(4)}.tmp"
    created = committed = False
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        created = True
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)
        committed = True
    except OSError as exc:
        raise ConfigError(_ERROR, f"cannot write {path}: {exc}") from exc
    finally:
        # finally, not except: the CLI turns SIGINT and SIGTERM into a
        # BaseException, and an interrupted write must not leave the file behind.
        if created and not committed:
            with contextlib.suppress(OSError):
                tmp.unlink()
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError as exc:
        raise NotDurableError(settings, exc) from exc
    return settings
