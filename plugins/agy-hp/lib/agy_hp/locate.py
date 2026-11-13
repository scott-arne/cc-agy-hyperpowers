"""Locate the agy binary, read its version, and fingerprint it."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Optional

if TYPE_CHECKING:
    from collections.abc import Mapping

MIN_VERSION: tuple[int, ...] = (1, 5, 7)
MIN_VERSION_TEXT = "1.5.7"
# Versions whose deny rules passed the implementation-time validation gate
# (Task 1 Step 15). Other binaries need a validated record from `validate`.
SUPPORTED_VERSIONS: frozenset[str] = frozenset({"1.5.8"})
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


def is_supported(fp: Fingerprint) -> bool:
    """Return whether ordinary runs may use this binary.

    :param fp: Fingerprint of the resolved binary.
    :returns: ``True`` when the version is validated.
    """
    return fp.version in SUPPORTED_VERSIONS


# Tool inventory per validated version (spec "Tool inventory"), classified
# by the 2026-11-13 spike against agy 1.5.8. Keys are init.tools names.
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
TOOL_INVENTORY: dict[str, dict[str, str]] = {
    "1.5.8": {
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
    },
}
# Names the model is offered that init.tools does not list (spec fact 8).
MODEL_FACING_TOOLS: dict[str, str] = {
    "read_file": "governed:read_file",
    "write_file": "governed:write_file",
    "edit_file": "governed:write_file",
}
