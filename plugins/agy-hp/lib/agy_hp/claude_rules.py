"""Load Claude Code deny and ask rules from every settings layer.

The union of every layer's deny and ask rules can only add denies, so the
order in which Claude layers its settings does not affect the result. A
settings file that cannot be understood stops the run (fail closed),
because the wrapper cannot know what it forbids.

Claude can start below the git top level. The project layers are then read
from both directories, and each project-relative Read spec is kept as
written (resolved against the top level) and also anchored at the launch
directory, where Claude resolves it.
"""

from __future__ import annotations

import fnmatch
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from agy_hp import translate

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


def _drop_in_files(drop_in: Path) -> list[Path]:
    # Path.glob swallows a permission error and yields nothing, which would
    # silently skip managed denies, so list the directory explicitly.
    try:
        names = os.listdir(drop_in)  # noqa: PTH208
    except (FileNotFoundError, NotADirectoryError):
        return []
    except OSError as exc:
        raise SettingsError(drop_in, "file", f"cannot be listed ({exc.strerror})") from exc
    return [drop_in / n for n in sorted(names) if fnmatch.fnmatchcase(n, "*.json")]


def settings_files(
    project_root: Path,
    *,
    home: Path,
    managed_root: Optional[Path],
    launch_dir: Optional[Path] = None,
) -> list[Path]:
    """List candidate settings files, managed first.

    :param project_root: Project root.
    :param home: Home directory.
    :param managed_root: Managed-settings directory, or ``None``.
    :param launch_dir: Directory Claude started in, when it is not the root.
    :returns: Paths to check (some may not exist).
    """
    files: list[Path] = []
    if managed_root is not None:
        files.append(managed_root / "managed-settings.json")
        drop_in = managed_root / "managed-settings.d"
        files.extend(_drop_in_files(drop_in))
    files.append(home / ".claude" / "settings.json")
    roots = [project_root]
    if launch_dir is not None and launch_dir != project_root:
        roots.append(launch_dir)
    for root in roots:
        files += [root / ".claude" / "settings.json", root / ".claude" / "settings.local.json"]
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


def _anchored(rule: Rule, launch_dir: Path) -> Optional[Rule]:
    # A copy of a project-relative Read rule with its spec made absolute
    # ("//<launch_dir>/<spec>"), or None for any other rule. Specs that can
    # never resolve (empty, brace sets) stay as they are and fail closed.
    parsed = translate.parse_rule(rule.text)
    if parsed is None or parsed[0] != "Read":
        return None
    spec = parsed[1]
    if not spec or "{" in spec or translate.is_any_depth(spec):
        return None
    if spec.startswith(("/", "~/")) or spec == "~":
        return None
    if any(c in str(launch_dir) for c in translate.GLOB_CHARS):
        # The anchored path would embed glob syntax and could miss its own
        # directory; an unparsable rule makes translation fail closed, with
        # this text as the visible reason.
        return Rule(
            f"Read({spec}) [launch directory {launch_dir} contains glob characters]",
            rule.kind,
            rule.source,
        )
    path = translate.resolve_read_specifier(
        spec, settings_dir=rule.source.parent, project_root=launch_dir, home=launch_dir
    )
    return Rule(f"Read(/{path})", rule.kind, rule.source)


def load_rules(
    project_root: Path,
    *,
    home: Optional[Path] = None,
    managed_root: Optional[Path] = None,
    launch_dir: Optional[Path] = None,
) -> list[Rule]:
    """Return every deny, ask and sandbox denyRead rule across all layers.

    :param project_root: Project root.
    :param home: Home directory; defaults to ``Path.home()``.
    :param managed_root: Managed-settings directory; defaults to the platform's.
    :param launch_dir: Directory Claude started in. When it differs from
        ``project_root``, its project layers are read too, and every
        project-relative Read rule gains a copy anchored at it.
    :returns: Rules in layer order, then the anchored copies.
    :raises SettingsError: If an existing file is unreadable, not a JSON
        object, or has a policy field of the wrong shape.
    """
    home_dir = Path.home() if home is None else home
    managed = default_managed_root() if managed_root is None else managed_root
    rules: list[Rule] = []
    files = settings_files(project_root, home=home_dir, managed_root=managed, launch_dir=launch_dir)
    for path in files:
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
    if launch_dir is not None and launch_dir != project_root:
        rules += [a for r in rules if (a := _anchored(r, launch_dir)) is not None]
    return rules
