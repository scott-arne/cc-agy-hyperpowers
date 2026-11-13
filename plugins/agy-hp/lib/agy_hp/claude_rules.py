"""Load Claude Code deny and ask rules from every settings layer.

The union of every layer's deny and ask rules can only add denies, so the
order in which Claude layers its settings does not affect the result. A
settings file that cannot be understood stops the run (fail closed),
because the wrapper cannot know what it forbids.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

MANAGED_ROOTS: dict[str, Path] = {
    "darwin": Path("/Library/Application Support/ClaudeCode"),
    "linux": Path("/etc/claude-code"),
}


class SettingsError(Exception):
    """A settings file exists but cannot be read or has a malformed policy field.

    :param path: The settings file.
    :param field: The offending field (``file`` for read or parse errors).
    :param problem: What is wrong.
    """

    def __init__(self, path: Path, field: str, problem: str) -> None:
        """Record the file, field and problem."""
        super().__init__(f"{path}: {field} {problem}")
        self.path = path
        self.field = field
        self.problem = problem


@dataclass(frozen=True)
class Rule:
    """One Claude rule and the settings file it came from."""

    text: str
    kind: str
    source: Path


def default_managed_root() -> Optional[Path]:
    """Return the managed-settings directory for this platform, if any.

    :returns: The directory, or ``None`` on unsupported platforms.
    """
    return MANAGED_ROOTS.get(sys.platform)


def settings_files(project_root: Path, *, home: Path, managed_root: Optional[Path]) -> list[Path]:
    """List candidate settings files, managed first.

    :param project_root: Project root.
    :param home: Home directory.
    :param managed_root: Managed-settings directory, or ``None``.
    :returns: Paths to check (some may not exist).
    """
    files: list[Path] = []
    if managed_root is not None:
        files.append(managed_root / "managed-settings.json")
        drop_in = managed_root / "managed-settings.d"
        try:
            files.extend(sorted(drop_in.glob("*.json")))
        except OSError as exc:
            raise SettingsError(drop_in, "file", f"cannot be listed ({exc.strerror})") from exc
    files += [
        home / ".claude" / "settings.json",
        project_root / ".claude" / "settings.json",
        project_root / ".claude" / "settings.local.json",
    ]
    return files


def _object(value: object, path: Path, field: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise SettingsError(path, field, "must be an object")
    return {str(k): v for k, v in value.items()}


def _strings(value: object, path: Path, field: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise SettingsError(path, field, "must be a list of strings")
    return [v for v in value if isinstance(v, str)]


def _deny_read_rule(entry: str) -> str:
    # Sandbox entries are filesystem paths, not Read specifiers: an absolute
    # path must become "//abs" so it is not read as settings-relative.
    return f"Read(/{entry})" if entry.startswith("/") else f"Read({entry})"


def _rules_from(path: Path, data: dict[str, object]) -> list[Rule]:
    rules: list[Rule] = []
    if "permissions" in data:
        perms = _object(data["permissions"], path, "permissions")
        for kind in ("deny", "ask"):
            if kind in perms:
                texts = _strings(perms[kind], path, f"permissions.{kind}")
                rules += [Rule(t, kind, path) for t in texts]
    if "sandbox" in data:
        sandbox = _object(data["sandbox"], path, "sandbox")
        if "filesystem" in sandbox:
            fs = _object(sandbox["filesystem"], path, "sandbox.filesystem")
            if "denyRead" in fs:
                entries = _strings(fs["denyRead"], path, "sandbox.filesystem.denyRead")
                rules += [Rule(_deny_read_rule(e), "denyRead", path) for e in entries]
    return rules


def load_rules(
    project_root: Path,
    *,
    home: Optional[Path] = None,
    managed_root: Optional[Path] = None,
) -> list[Rule]:
    """Return every deny, ask and sandbox denyRead rule across all layers.

    :param project_root: Project root.
    :param home: Home directory; defaults to ``Path.home()``.
    :param managed_root: Managed-settings directory; defaults to the platform's.
    :returns: Rules in layer order.
    :raises SettingsError: If an existing file is unreadable, not a JSON
        object, or has a policy field of the wrong shape.
    """
    home_dir = Path.home() if home is None else home
    managed = default_managed_root() if managed_root is None else managed_root
    rules: list[Rule] = []
    for path in settings_files(project_root, home=home_dir, managed_root=managed):
        try:
            raw = path.read_bytes()
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise SettingsError(path, "file", f"cannot be read ({exc.strerror})") from exc
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise SettingsError(path, "file", "is not valid JSON") from exc
        if not isinstance(data, dict):
            raise SettingsError(path, "top level", "must be a JSON object")
        rules += _rules_from(path, {str(k): v for k, v in data.items()})
    return rules
