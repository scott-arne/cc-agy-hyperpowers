"""Find agy-hp's Claude Code settings entries and plan bringing them up to date.

agy-hp needs two entries in Claude Code's settings: a ``permissions.allow``
rule for the shim and a ``sandbox.excludedCommands`` pattern for it. Both
name the shim by absolute path, so every upgrade leaves them pointing at the
old install. This module recognises those entries, finds the settings files
with the role each plays, computes what to change, and applies that change
when the caller names the plan it showed.

Only the user file and local files are ever changed. Managed and shared
files belong to an administrator or the project's team, so their stale
entries are reported instead.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import secrets
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from agy_hp import claude_rules, contract

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

ALLOW = "permissions.allow"
EXCLUDED = "sandbox.excludedCommands"
KEYS = (ALLOW, EXCLUDED)
SETTINGS_CHANGED_REASON = "the settings changed since the plan was shown"

# When several candidate paths name one file, the first role here wins.
_ROLE_ORDER = ("managed", "user", "shared", "local")
_SHIM_SUFFIX = "/bin/agy-hp"
_ALLOW_PREFIX = "Bash("
_ALLOW_SUFFIX = ":*)"
_EXCLUDED_SUFFIX = " *"


class SettingsUpdateError(Exception):
    """The settings files cannot be planned: one is malformed or a directory is missing.

    :param reason: Human-readable cause.
    """

    def __init__(self, reason: str) -> None:  # noqa: D107 - documented on the class
        super().__init__(reason)
        self.reason = reason


class NotDurableError(Exception):
    """A file replaced its target, but the directory fsync after the rename failed.

    :param cause: The failed fsync.
    """

    def __init__(self, cause: OSError) -> None:  # noqa: D107 - documented on the class
        super().__init__(str(cause))
        self.cause = cause


def current_entries(shim: str) -> dict[str, str]:
    """Return the entries agy-hp needs for a shim path.

    :param shim: Absolute path of the installed shim.
    :returns: The entry for each key in :data:`KEYS`.
    """
    return {ALLOW: f"{_ALLOW_PREFIX}{shim}{_ALLOW_SUFFIX}", EXCLUDED: f"{shim}{_EXCLUDED_SUFFIX}"}


def entry_path(key: str, entry: str) -> Optional[str]:
    """Return the shim path an agy-hp entry names.

    :param key: :data:`ALLOW` or :data:`EXCLUDED`.
    :param entry: One item of that key's list.
    :returns: The path, or ``None`` when the entry is not an agy-hp entry in
        the form agy-hp prints for ``key`` (any other key gives ``None``).
    """
    if key == ALLOW:
        if not (entry.startswith(_ALLOW_PREFIX) and entry.endswith(_ALLOW_SUFFIX)):
            return None
        path = entry[len(_ALLOW_PREFIX) : -len(_ALLOW_SUFFIX)]
    elif key == EXCLUDED:
        if not entry.endswith(_EXCLUDED_SUFFIX):
            return None
        path = entry[: -len(_EXCLUDED_SUFFIX)]
    else:
        return None
    return path if path.startswith("/") and path.endswith(_SHIM_SUFFIX) else None


@dataclass(frozen=True)
class SettingsFile:
    """One settings file and the role it plays.

    :param path: The first candidate path naming the file, in
        ``settings_files`` order.
    :param resolved: The file's resolved path.
    :param role: ``managed``, ``user``, ``shared`` or ``local``.
    :param raw: The file's bytes, or ``None`` when it is missing or a skipped
        malformed shared file.
    :param data: The parsed content, ``None`` likewise.
    :param user_alias: ``~/.claude/settings.json`` when that path resolves to
        this file but the file has a higher-priority role (managed), else
        ``None``. :func:`make_plan` then has no user file to add entries to.
    """

    path: Path
    resolved: Path
    role: str
    raw: Optional[bytes]
    data: Optional[dict[str, object]]
    user_alias: Optional[Path] = None


@dataclass(frozen=True)
class FileChange:
    """The change planned for one file.

    :param file: The file.
    :param remove: ``(key, entry)`` pairs removed, in key then list order.
    :param add: ``(key, entry)`` pairs added, in key order.
    :param new_data: The content after the change.
    :param reformats: Whether writing ``new_data`` also changes the layout of
        content the plan does not touch.
    """

    file: SettingsFile
    remove: list[tuple[str, str]]
    add: list[tuple[str, str]]
    new_data: dict[str, object]
    reformats: bool


@dataclass(frozen=True)
class Plan:
    """What updating the settings entries would change.

    :param plan_id: Fingerprint of the shim and every discovered file's bytes.
    :param changes: The user file first, then local files in discover order.
    :param unchanged: Stale entries in shared and managed files, each a
        mapping with ``path``, ``role``, ``key`` and ``entry``.
    """

    plan_id: str
    changes: list[FileChange]
    unchanged: list[dict[str, str]]


def _role(path: Path, user: Path, managed_root: Optional[Path]) -> str:
    if managed_root is not None and path.is_relative_to(managed_root):
        return "managed"
    if path == user:
        return "user"
    return "shared" if path.name == "settings.json" else "local"


def _resolve(path: Path) -> Path:
    # A symlink loop makes resolve() raise on older Pythons. Fall back to
    # the path as given; reading it then fails and is handled by role.
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return Path(os.path.abspath(path))  # noqa: PTH100 - must not touch the filesystem


def _reject_constant(name: str) -> object:
    # json accepts NaN and Infinity, but they are not JSON and Claude Code's
    # parser rejects them, so such a file is malformed.
    msg = f"{name} is not allowed"
    raise ValueError(msg)


def _read(path: Path) -> tuple[Optional[bytes], Optional[dict[str, object]]]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None, None
    except OSError as exc:
        msg = f"{path}: cannot be read ({exc.strerror})"
        raise SettingsUpdateError(msg) from exc
    try:
        data = json.loads(raw, parse_constant=_reject_constant)
        # Parsing accepts content that cannot be written back, such as 1e999
        # (inf) or a lone surrogate escape, and the update rewrites the file.
        serialize(data)
    except (ValueError, RecursionError) as exc:
        msg = f"{path}: is not valid JSON ({exc})"
        raise SettingsUpdateError(msg) from exc
    if not isinstance(data, dict):
        msg = f"{path}: the top level must be an object"
        raise SettingsUpdateError(msg)
    for key in KEYS:
        section, field = key.split(".")
        if section not in data:
            continue
        if not isinstance(data[section], dict):
            msg = f"{path}: {section} must be an object"
            raise SettingsUpdateError(msg)
        if field in data[section] and not isinstance(data[section][field], list):
            msg = f"{path}: {key} must be a list"
            raise SettingsUpdateError(msg)
    return raw, data


def discover(
    project_root: Path,
    *,
    home: Path,
    managed_root: Optional[Path],
    launch_dir: Optional[Path],
) -> list[SettingsFile]:
    """Find and read the settings files, one entry per distinct file.

    :param project_root: Project root.
    :param home: Home directory.
    :param managed_root: Managed-settings directory, or ``None``.
    :param launch_dir: Directory Claude started in, when it is not the root.
    :returns: The files in ``settings_files`` order of first appearance.
    :raises SettingsUpdateError: When a managed, user or local file is
        malformed, a managed drop-in directory cannot be listed, or the user
        file and ``~/.claude`` are both missing.
    """
    try:
        candidates = claude_rules.settings_files(
            project_root, home=home, managed_root=managed_root, launch_dir=launch_dir
        )
    except claude_rules.SettingsError as exc:
        raise SettingsUpdateError(str(exc)) from exc
    user = home / ".claude" / "settings.json"
    first: dict[Path, Path] = {}
    roles: dict[Path, str] = {}
    for path in candidates:
        role = _role(path, user, managed_root)
        resolved = _resolve(path)
        if resolved not in first:
            first[resolved] = path
            roles[resolved] = role
        elif _ROLE_ORDER.index(role) < _ROLE_ORDER.index(roles[resolved]):
            roles[resolved] = role
    user_resolved = _resolve(user)
    files: list[SettingsFile] = []
    for resolved, path in first.items():
        role = roles[resolved]
        alias = user if resolved == user_resolved and role != "user" else None
        try:
            raw, data = _read(path)
        except SettingsUpdateError:
            # The plan never changes a shared file, so one it cannot read
            # only loses that file's report.
            if role != "shared":
                raise
            raw, data = None, None
        if role == "user" and raw is None and not (home / ".claude").exists():
            msg = f"{home / '.claude'} does not exist; start Claude Code once to create it"
            raise SettingsUpdateError(msg)
        files.append(SettingsFile(path, resolved, role, raw, data, alias))
    return files


def _items(data: Optional[dict[str, object]], key: str) -> list[object]:
    if data is None:
        return []
    section, field = key.split(".")
    value = data.get(section)
    items = value.get(field) if isinstance(value, dict) else None
    return items if isinstance(items, list) else []


def _set_items(data: dict[str, object], key: str, items: list[object]) -> None:
    section, field = key.split(".")
    value = data.get(section)
    if not isinstance(value, dict):
        value = {}
        data[section] = value
    value[field] = items


def _is_stale(key: str, item: object, shim: str) -> bool:
    if not isinstance(item, str):
        return False
    path = entry_path(key, item)
    return path is not None and path != shim


def _change(
    file: SettingsFile, shim: str, managed_holds: Optional[Mapping[str, bool]]
) -> Optional[FileChange]:
    # managed_holds is given for the user file only: it gets the current
    # entries, while a local file only loses its stale ones.
    current = current_entries(shim)
    new_data = copy.deepcopy(file.data) if file.data is not None else {}
    remove: list[tuple[str, str]] = []
    add: list[tuple[str, str]] = []
    for key in KEYS:
        items = _items(new_data, key)
        holds = current[key] in items
        kept: list[object] = []
        for item in items:
            if not _is_stale(key, item, shim):
                kept.append(item)
                continue
            remove.append((key, str(item)))
            if managed_holds is not None and not holds:
                kept.append(current[key])
                add.append((key, current[key]))
                holds = True
        if managed_holds is not None and not holds and not managed_holds[key]:
            kept.append(current[key])
            add.append((key, current[key]))
        if kept != items:
            _set_items(new_data, key, kept)
    if not remove and not add:
        return None
    reformats = file.data is not None and file.raw != serialize(file.data)
    return FileChange(file, remove, add, new_data, reformats)


def plan_id(shim: str, files: Sequence[SettingsFile]) -> str:
    """Fingerprint the inputs of a plan.

    :param shim: Absolute path of the installed shim.
    :param files: Every discovered file, in discover order.
    :returns: 16 lowercase hex digits that change with the shim or any file's bytes.
    """
    pairs: list[Optional[str]] = []
    for file in files:
        digest = hashlib.sha256(file.raw).hexdigest() if file.raw is not None else None
        pairs += [str(file.resolved), digest]
    canonical = json.dumps([shim, *pairs], separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode()).hexdigest()[:16]


def make_plan(files: Sequence[SettingsFile], shim: str) -> Plan:
    """Plan bringing agy-hp's entries up to date for a shim path.

    The user file's first stale entry of each key becomes the current entry
    in place, other stale entries in the user and local files are removed,
    and a current entry that neither the user file nor a managed file holds
    is appended to the user file. Stale entries in shared and managed files
    are only reported.

    :param files: The files from :func:`discover`.
    :param shim: Absolute path of the installed shim.
    :returns: The plan.
    :raises SettingsUpdateError: When ``~/.claude/settings.json`` resolves to
        a managed file and a current entry would have to be added to it.
    """
    current = current_entries(shim)
    unchanged: list[dict[str, str]] = []
    for file in files:
        if file.role not in ("shared", "managed"):
            continue
        for key in KEYS:
            unchanged += [
                {"path": str(file.path), "role": file.role, "key": key, "entry": str(item)}
                for item in _items(file.data, key)
                if _is_stale(key, item, shim)
            ]
    managed_holds = {
        key: any(current[key] in _items(f.data, key) for f in files if f.role == "managed")
        for key in KEYS
    }
    if not all(managed_holds.values()) and not any(f.role == "user" for f in files):
        for file in files:
            if file.user_alias is not None:
                msg = (
                    f"{file.user_alias}: resolves to the managed settings file "
                    f"{file.resolved}, so agy-hp cannot add its entries"
                )
                raise SettingsUpdateError(msg)
    planned = [_change(f, shim, managed_holds) for f in files if f.role == "user"]
    planned += [_change(f, shim, None) for f in files if f.role == "local"]
    changes = [c for c in planned if c is not None]
    return Plan(plan_id(shim, files), changes, unchanged)


def serialize(data: dict[str, object]) -> bytes:
    """Encode settings the way agy-hp writes them.

    :param data: Settings content.
    :returns: Two-space indented UTF-8 JSON with a trailing newline.
    """
    return (json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")


def write_file(target: Path, data: bytes, mode: int) -> None:
    """Replace ``target`` with ``data`` atomically.

    The rename is the commit point: a failure before it keeps the old file,
    and a crash leaves either the old file or the new one.

    :param target: The file to replace; it must not be a symlink.
    :param data: The new content.
    :param mode: Permission bits for the new file.
    :raises OSError: When the write fails before the rename; ``target`` is
        unchanged and the temporary file is removed.
    :raises NotDurableError: When the directory fsync after the rename fails.
    """
    directory = target.parent
    tmp = directory / f".{target.name}.{secrets.token_hex(4)}.tmp"
    created = committed = False
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        created = True
        with os.fdopen(fd, "wb") as fh:
            os.fchmod(fh.fileno(), mode)
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(target)
        committed = True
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
        raise NotDurableError(exc) from exc


def _pairs(pairs: Sequence[tuple[str, str]]) -> list[dict[str, str]]:
    return [{"key": key, "entry": entry} for key, entry in pairs]


def result_object(  # noqa: PLR0913, PLR0917 - one parameter per result field
    status: str,
    reason: Optional[str],
    shim: str,
    plan: Optional[Plan],
    written: Sequence[Path],
    applied: bool,  # noqa: FBT001 - mirrors the result key
    exit_code: Optional[int] = None,
) -> dict[str, object]:
    """Render the JSON line of the ``settings`` command.

    :param status: Contract status.
    :param reason: Human-readable cause, or ``None``.
    :param shim: Absolute path of the installed shim.
    :param plan: The plan to report, or ``None`` when it could not be made.
    :param written: Files whose rename completed, in write order.
    :param applied: Whether every planned file was written durably.
    :param exit_code: Exit code for a status outside ``contract.STATUS_EXIT``.
    :returns: The object with every result key present.
    """
    changes = [
        {
            "path": str(change.file.path),
            "role": change.file.role,
            "remove": _pairs(change.remove),
            "add": _pairs(change.add),
            "reformats": change.reformats,
        }
        for change in (plan.changes if plan is not None else [])
    ]
    return {
        "status": status,
        "exitCode": contract.STATUS_EXIT[status] if exit_code is None else exit_code,
        "reason": reason,
        "shimPath": shim,
        "planId": plan.plan_id if plan is not None else None,
        "applied": applied,
        "written": [str(path) for path in written],
        "changes": changes,
        "unchanged": [dict(item) for item in plan.unchanged] if plan is not None else [],
    }


def _apply(plan: Plan, written: list[Path]) -> Optional[str]:
    # Returns the reason the apply stopped, or None when every file was
    # written durably. written grows as each rename completes.
    for change in plan.changes:
        target = change.file.resolved
        try:
            with target.open("rb") as fh:
                raw: Optional[bytes] = fh.read()
                mode = stat.S_IMODE(os.fstat(fh.fileno()).st_mode)
        except FileNotFoundError:
            raw, mode = None, 0o600
        except OSError as exc:
            return f"cannot write {target}: {exc}"
        if raw != change.file.raw:
            return SETTINGS_CHANGED_REASON
        try:
            write_file(target, serialize(change.new_data), mode)
        except NotDurableError as exc:
            written.append(target)
            return f"{target} was written but may not survive a crash: {exc.cause}"
        except OSError as exc:
            return f"cannot write {target}: {exc}"
        written.append(target)
    return None


def run(  # noqa: PLR0913 - discover's inputs plus the shim and the plan id
    project_root: Path,
    launch_dir: Optional[Path],
    *,
    home: Path,
    managed_root: Optional[Path],
    shim: str,
    apply_id: Optional[str],
) -> dict[str, object]:
    """Plan the settings update and, given the plan's id, apply it.

    Every stop after the plan was made reports a plan worked out again from
    the files as they now are, so the caller can show it and ask again.

    :param project_root: Project root.
    :param launch_dir: Directory Claude started in, when it is not the root.
    :param home: Home directory.
    :param managed_root: Managed-settings directory, or ``None``.
    :param shim: Absolute path of the installed shim.
    :param apply_id: The plan id the caller showed, or ``None`` to only plan.
    :returns: The result object from :func:`result_object`; this never
        raises :class:`SettingsUpdateError` or :class:`OSError`.
    """

    def plan_now() -> Plan:
        try:
            files = discover(
                project_root, home=home, managed_root=managed_root, launch_dir=launch_dir
            )
        except OSError as exc:
            # discover reports file problems itself; this covers a check
            # such as Path.exists raising on a directory it cannot search.
            msg = f"cannot read the settings files: {exc}"
            raise SettingsUpdateError(msg) from exc
        return make_plan(files, shim)

    try:
        plan = plan_now()
    except SettingsUpdateError as exc:
        return result_object("error", exc.reason, shim, None, [], False)
    if apply_id is None:
        return result_object("ok", None, shim, plan, [], False)
    if apply_id != plan.plan_id:
        return result_object("error", SETTINGS_CHANGED_REASON, shim, plan, [], False)
    written: list[Path] = []
    reason = _apply(plan, written)
    if reason is None:
        return result_object("ok", None, shim, plan, written, True)
    try:
        fresh: Optional[Plan] = plan_now()
    except SettingsUpdateError:
        fresh = None
    return result_object("error", reason, shim, fresh, written, False)
