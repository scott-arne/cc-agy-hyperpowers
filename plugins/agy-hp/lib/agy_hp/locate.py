"""Locate the agy binary, read its version, and fingerprint it."""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Literal, Optional

from agy_hp import fsafe

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

MIN_VERSION: tuple[int, ...] = (1, 5, 7)
MIN_VERSION_TEXT = "1.5.7"
# Versions whose deny rules passed the implementation-time validation gate
# (Task 1 Step 15) and whose tool inventory is pinned in TOOL_INVENTORY.
# Other binaries need a validated record from `validate`.
SUPPORTED_VERSIONS: frozenset[str] = frozenset({"1.5.8", "1.5.9", "1.5.10"})
PREFLIGHT_TTL_S = 600.0
# The profile a validation record lists when the commands probes passed
# (commands spec "Validation"); SUPPORTED_VERSIONS never covers it.
COMMANDS_PROFILE = "commands"
# The reason a run is refused on an unvalidated binary. The validate
# subcommand lives in the plugin's shim, which is not on PATH, so the reason
# names the setup command, which runs it; setup.md keys on the marker.
NOT_VALIDATED_MARKER = "has not been validated"
VALIDATE_HINT = "run /agy-hp:setup to validate it"
VALIDATED_FILE = "validated-versions.json"
LOCK_FILE = "validated-versions.lock"
FALLBACK_PATHS: tuple[str, ...] = (
    "~/.local/bin/agy",
    "/opt/antigravity/bin/agy",
    "/usr/local/bin/agy",
)
INSTALL_HINT = "install it with: curl -fsSL https://antigravity.google/cli/install.sh | bash"
_VERSION_RE = re.compile(r"\d+\.\d+(?:\.\d+)?")

Source = Literal["AGY_BIN", "PATH", "fallback"]


# EM101 below: the first argument is a status code, not a message.
class LocateError(Exception):
    """Raised when agy cannot be found or its version cannot be read.

    :param status: ``not-installed`` or ``not-ready``.
    :param reason: Human-readable cause.
    """

    def __init__(self, status: str, reason: str) -> None:
        """Store the contract status and the human-readable reason."""
        super().__init__(reason)
        self.status = status
        self.reason = reason


@dataclass(frozen=True)
class Resolved:
    """A resolved agy binary and where it came from."""

    path: str
    source: Source


@dataclass(frozen=True)
class Fingerprint:
    """Identity of a binary for caches and validation records."""

    path: str
    size: int
    mtime_ns: int
    version: str


def _is_executable_file(path: str) -> bool:
    return Path(path).is_file() and os.access(path, os.X_OK)


def resolve_agy(env: Optional[Mapping[str, str]] = None) -> Resolved:
    """Resolve the agy binary.

    ``AGY_BIN`` is authoritative when set: an invalid value fails rather
    than falling back, because a fallback would run agy without the
    environment the user's shim provides.

    :param env: Environment to read; defaults to ``os.environ``.
    :returns: The resolved binary.
    :raises LocateError: With status ``not-installed``.
    """
    environ = os.environ if env is None else env
    agy_bin = environ.get("AGY_BIN")
    if agy_bin is not None:
        if _is_executable_file(agy_bin):
            return Resolved(agy_bin, "AGY_BIN")
        msg = f"AGY_BIN={agy_bin} is not an executable file"
        raise LocateError("not-installed", msg)  # noqa: EM101
    found = shutil.which("agy", path=environ.get("PATH"))
    if found:
        return Resolved(found, "PATH")
    for candidate in FALLBACK_PATHS:
        path = str(Path(candidate).expanduser())
        if _is_executable_file(path):
            return Resolved(path, "fallback")
    msg = f"agy binary not found; {INSTALL_HINT}"
    raise LocateError("not-installed", msg)  # noqa: EM101


def read_version(path: str, timeout: float = 10.0) -> str:
    """Run ``<path> --version`` with stdin closed and parse ``N.N[.N]``.

    :param path: agy binary.
    :param timeout: Seconds to wait.
    :returns: The version string.
    :raises LocateError: With status ``not-ready`` on a timeout, a non-zero
        exit, or output without a version.
    """
    try:
        proc = subprocess.run(
            [path, "--version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        msg = f"`{path} --version` failed: {exc}"
        raise LocateError("not-ready", msg) from exc  # noqa: EM101
    if proc.returncode != 0:
        msg = f"`{path} --version` exited {proc.returncode}"
        raise LocateError("not-ready", msg)  # noqa: EM101
    match = _VERSION_RE.search(proc.stdout)
    if match is None:
        msg = f"could not read a version from `{path} --version`"
        raise LocateError("not-ready", msg)  # noqa: EM101
    return match.group(0)


def parse_version(version: str) -> tuple[int, ...]:
    """Split ``N.N[.N]`` into integers.

    :param version: Version text.
    :returns: Integer components.
    """
    return tuple(int(part) for part in version.split("."))


def meets_floor(version: str) -> bool:
    """Return whether ``version`` is at least :data:`MIN_VERSION`.

    :param version: Version text.
    :returns: ``True`` when new enough.
    """
    parts = parse_version(version)
    padded = parts + (0,) * (len(MIN_VERSION) - len(parts))
    return padded >= MIN_VERSION


def fingerprint(path: str, version: str) -> Fingerprint:
    """Fingerprint the binary at ``path`` together with its reported version.

    :param path: agy binary (symlinks are resolved).
    :param version: Version just read from the binary.
    :returns: The fingerprint.
    """
    real = os.path.realpath(path)
    st = Path(real).stat()
    return Fingerprint(real, st.st_size, st.st_mtime_ns, version)


def _now() -> float:
    return time.time()


def shim_path() -> Path:
    """Return the real path of the plugin's ``bin/agy-hp`` shim.

    :returns: Absolute, symlink-resolved path.
    """
    return Path(__file__).resolve().parents[2] / "bin" / "agy-hp"


def check_ready(path: str, timeout: float = 20.0) -> Optional[str]:
    """Check that ``agy models`` lists at least one model.

    Authentication failures show up as model errors or a hang, so a
    successful listing is the readiness signal.

    :param path: agy binary.
    :param timeout: Seconds to wait.
    :returns: ``None`` when ready, otherwise a reason.
    """
    try:
        proc = subprocess.run(
            [path, "models"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return (
            f"`agy models` did not finish within {int(timeout)} s (often an authentication problem)"
        )
    except OSError as exc:
        return f"`agy models` failed: {exc}"
    if proc.returncode != 0:
        return f"`agy models` exited {proc.returncode} (often an authentication problem)"
    lines = (line.strip() for line in proc.stdout.splitlines())
    models = [ln for ln in lines if ln and not ln.endswith(":") and not ln.startswith("Fetching ")]
    return None if models else "`agy models` listed no models"


def fingerprint_key(fp: Fingerprint) -> str:
    """Return a stable hash of a fingerprint for cache file names.

    :param fp: The fingerprint.
    :returns: Hex SHA-256 digest.
    """
    return hashlib.sha256(json.dumps(asdict(fp), sort_keys=True).encode()).hexdigest()


def _preflight_cache(fp: Fingerprint) -> Path:
    return fsafe.cache_root() / f"preflight-{fingerprint_key(fp)}.json"


def cached_ready(fp: Fingerprint) -> bool:
    """Return whether an ``ok`` readiness result for ``fp`` is still fresh.

    :param fp: The fingerprint.
    :returns: ``True`` on a fresh cache hit.
    """
    try:
        raw = fsafe.read_private_file(_preflight_cache(fp))
    except fsafe.UnsafePathError:
        return False
    if raw is None:
        return False
    try:
        data = json.loads(raw)
    except ValueError:
        return False
    checked = data.get("checkedAt") if isinstance(data, dict) else None
    if not isinstance(checked, (int, float)) or isinstance(checked, bool):
        return False
    return 0 <= _now() - checked < PREFLIGHT_TTL_S


def store_ready(fp: Fingerprint) -> None:
    """Cache an ``ok`` readiness result for ``fp``.

    :param fp: The fingerprint.
    """
    fsafe.ensure_private_dir(fsafe.cache_root())
    fsafe.atomic_write(_preflight_cache(fp), json.dumps({"checkedAt": _now()}).encode())


def _is_record(value: object) -> bool:
    if not isinstance(value, dict):
        return False
    return (
        isinstance(value.get("path"), str)
        and type(value.get("size")) is int
        and type(value.get("mtimeNs")) is int
        and isinstance(value.get("version"), str)
        and isinstance(value.get("validatedAt"), str)
    )


def load_validated() -> tuple[list[dict[str, object]], Optional[str]]:
    """Load validated-version records, ignoring an unsafe or invalid store.

    :returns: The well-formed records and, when the store was ignored, a
        note naming it.
    """
    path = fsafe.cache_root() / VALIDATED_FILE
    try:
        raw = fsafe.read_private_file(path)
    except fsafe.UnsafePathError:
        return [], f"ignored unsafe {path}"
    if raw is None:
        return [], None
    try:
        data = json.loads(raw)
    except ValueError:
        return [], f"ignored unparseable {path}"
    if (
        not isinstance(data, dict)
        # ``True`` and ``1.0`` compare equal to 1 but are another schema.
        or type(data.get("schema")) is not int
        or data["schema"] != 1
        or not isinstance(data.get("records"), list)
    ):
        return [], f"ignored {path}: unknown schema"
    return [r for r in data["records"] if _is_record(r)], None


def record_validated(fp: Fingerprint, profiles: Sequence[str] = ()) -> None:
    """Record ``fp`` as validated, replacing any record for the same path.

    The store stays schema 1: ``_is_record`` ignores extra keys, so older
    agy-hp versions keep reading a record that lists profiles.

    :param fp: Fingerprint whose blocking probes all passed.
    :param profiles: Extra profiles whose probes also passed; written as
        ``"profiles"`` only when not empty.
    """
    root = fsafe.ensure_private_dir(fsafe.cache_root())
    lock_fd = os.open(root / LOCK_FILE, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        records, _note = load_validated()
        kept = [r for r in records if r["path"] != fp.path]
        record: dict[str, object] = {
            "path": fp.path,
            "size": fp.size,
            "mtimeNs": fp.mtime_ns,
            "version": fp.version,
            "validatedAt": datetime.now(timezone.utc).isoformat(),
        }
        if profiles:
            record["profiles"] = list(profiles)
        kept.append(record)
        payload = json.dumps({"schema": 1, "records": kept}, indent=2) + "\n"
        fsafe.atomic_write(root / VALIDATED_FILE, payload.encode())
    finally:
        os.close(lock_fd)


def support_status(fp: Fingerprint) -> tuple[bool, Optional[str]]:
    """Return whether ``fp`` is validated, plus a note about an ignored store.

    :param fp: Fingerprint of the resolved binary.
    :returns: ``(supported, note)``.
    """
    records, note = load_validated()
    if fp.version in SUPPORTED_VERSIONS:
        return True, note
    wanted = {"path": fp.path, "size": fp.size, "mtimeNs": fp.mtime_ns, "version": fp.version}
    match = any(all(r.get(k) == v for k, v in wanted.items()) for r in records)
    return match, note


def is_supported(fp: Fingerprint) -> bool:
    """Return whether ordinary runs may use this binary.

    :param fp: Fingerprint of the resolved binary.
    :returns: ``True`` when the version is validated.
    """
    return support_status(fp)[0]


def commands_supported(fp: Fingerprint) -> bool:
    """Return whether a validation record for ``fp`` lists the commands profile.

    Unlike :func:`support_status`, the built-in ``SUPPORTED_VERSIONS`` never
    count: only a binary whose commands probes passed may run the profile.

    :param fp: Fingerprint of the resolved binary.
    :returns: ``True`` when a matching record lists ``commands``.
    """
    records, _note = load_validated()
    wanted = {"path": fp.path, "size": fp.size, "mtimeNs": fp.mtime_ns, "version": fp.version}
    for record in records:
        profiles = record.get("profiles")
        if (
            all(record.get(k) == v for k, v in wanted.items())
            and isinstance(profiles, list)
            and COMMANDS_PROFILE in profiles
        ):
            return True
    return False


def preflight(  # noqa: PLR0911 - one early return per distinct status
    env: Optional[Mapping[str, str]] = None,
    before_launch: Optional[Callable[[Resolved], Optional[str]]] = None,
) -> dict[str, object]:
    """Report whether a run can start, in the hyperpowers preflight shape.

    :param env: Environment to read; defaults to ``os.environ``.
    :param before_launch: Called with the resolved binary before agy is
        executed; a returned reason stops preflight as ``not-ready``.
    :returns: ``{"status", "agyPath", "agyVersion", "source", "shimPath", "reason",
        "commands"}``. ``commands`` is ``None`` until the binary is fingerprinted.
    """
    out: dict[str, object] = {
        "status": "ok",
        "agyPath": None,
        "agyVersion": None,
        "source": None,
        "shimPath": str(shim_path()),
        "reason": "ready",
        "commands": None,
    }
    try:
        resolved = resolve_agy(env)
    except LocateError as exc:
        out.update(status=exc.status, reason=exc.reason)
        return out
    out.update(agyPath=resolved.path, source=resolved.source)
    stop = before_launch(resolved) if before_launch is not None else None
    if stop is not None:
        out.update(status="not-ready", reason=stop)
        return out
    try:
        version = read_version(resolved.path)
    except LocateError as exc:
        out.update(status=exc.status, reason=exc.reason)
        return out
    out["agyVersion"] = version
    if not meets_floor(version):
        out.update(status="not-ready", reason=f"agy {version} is older than {MIN_VERSION_TEXT}")
        return out
    try:
        fp = fingerprint(resolved.path, version)
    except OSError as exc:
        # agy auto-updates, so the binary can vanish between --version and stat.
        reason = f"agy binary changed or disappeared during preflight: {exc}"
        out.update(status="not-ready", reason=reason)
        return out
    out["commands"] = commands_supported(fp)
    supported, note = support_status(fp)
    if not supported:
        reason = f"agy {version} {NOT_VALIDATED_MARKER}; {VALIDATE_HINT}"
        out.update(status="not-ready", reason=f"{reason} ({note})" if note else reason)
        return out
    if not cached_ready(fp):
        problem = check_ready(resolved.path)
        if problem is not None:
            out.update(status="not-ready", reason=problem)
            return out
        # A cache failure must not turn a ready binary into a failure.
        with contextlib.suppress(OSError, fsafe.UnsafePathError):
            store_ready(fp)
    if note:
        out["reason"] = f"ready ({note})"
    return out


# Tool inventory per validated version (spec "Tool inventory"), classified
# by the 2026-11-13 spike against agy 1.5.8; the 1.5.9, 1.5.10 and 1.6.0
# inventories were confirmed identical on 2026-11-14, 2026-11-17 and
# 2026-12-18. A patch release without its own table borrows the newest older
# one in its series, so 1.6.1 to 1.6.5 use 1.6.0's and 1.6.7 on use 1.6.6's.
# Keys are init.tools names.
# governed:<kind> tools are stopped by that deny rule; not-offered tools are
# registered but never offered to the model in headless mode; inert tools
# act only on session state; residual tools run despite every deny rule and
# are reported through toolsUsed.
_NOT_OFFERED_1_5_8: tuple[str, ...] = (
    "ask_custom_permission",
    "ask_permission",
    "browser_click_element",
    "browser_drag_pixel_to_pixel",
    "browser_get_dom",
    "browser_get_network_request",
    "browser_input",
    "browser_list_network_requests",
    "browser_mouse_down",
    "browser_mouse_up",
    "browser_move_mouse",
    "browser_press_key",
    "browser_refresh_page",
    "browser_resize_window",
    "browser_scroll",
    "browser_scroll_dom",
    "browser_select_option",
    "browser_subagent",
    "call_mcp_tool",
    "capture_browser_console_logs",
    "capture_browser_screenshot",
    "click_browser_pixel",
    "command_status",
    "delete_knowledge",
    "execute_browser_javascript",
    "find_by_name",
    "finish",
    "grep_search",
    "list_browser_pages",
    "list_dir",
    "list_permissions",
    "list_plugin_accounts",
    "list_resources",
    "manage_inbox",
    "multi_replace_file_content",
    "notebook_edit",
    "notebook_execution",
    "open_browser_url",
    "read_browser_page",
    "read_resource",
    "read_url_content",
    "replace_file_content",
    "run_workflow",
    "search_marketplace",
    "sed_file",
    "send_command_input",
    "view_file",
    "wait",
    "wait_5_seconds",
    "write_to_file",
)
_INVENTORY_1_5_8: dict[str, str] = {
    **dict.fromkeys(_NOT_OFFERED_1_5_8, "not-offered"),
    "run_command": "governed:command",
    "ask_question": "inert",
    "define_subagent": "inert",
    "manage_subagents": "inert",
    "manage_task": "inert",
    "schedule": "inert",
    "send_message": "inert",
    "search_web": "residual",
    "invoke_subagent": "residual",
    "generate_image": "residual",
}
# agy 1.6.6 lists the file tools under the names the model is offered, which
# older versions left out of init.tools. run_workflow, offered to the model on
# 1.6.7, runs a Python script outside agy's sandbox: command(regex:.*) denies
# it, and the commands profile's empty allow list leaves it unapproved
# (checked live on 1.6.7, 2026-12-31).
_RENAMED_1_6_6 = frozenset({"view_file", "write_to_file", "replace_file_content"})
_INVENTORY_1_6_6: dict[str, str] = {
    **{name: cls for name, cls in _INVENTORY_1_5_8.items() if name not in _RENAMED_1_6_6},
    "read_file": "governed:read_file",
    "write_file": "governed:write_file",
    "edit_file": "governed:write_file",
    "run_workflow": "governed:command",
}
TOOL_INVENTORY: dict[str, dict[str, str]] = {
    "1.5.8": _INVENTORY_1_5_8,
    "1.5.9": _INVENTORY_1_5_8,
    "1.5.10": _INVENTORY_1_5_8,
    "1.6.0": _INVENTORY_1_5_8,
    "1.6.6": _INVENTORY_1_6_6,
}
# Names the model is offered that init.tools does not list on some or all
# versions (spec facts 8 and 16).
MODEL_FACING_TOOLS: dict[str, str] = {
    "read_file": "governed:read_file",
    "write_file": "governed:write_file",
    "edit_file": "governed:write_file",
    "swarm": "residual",
    "update_steps": "inert",
}
