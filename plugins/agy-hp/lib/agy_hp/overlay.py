"""Build the per-run ``--settings`` overlay: a fixed ceiling plus a profile.

For ``sealed`` and ``read-only`` the overlay only ever adds denies: it
never carries ``allow`` or ``ask`` and always forces ``toolPermission``
to ``request-review``, so headless agy auto-denies anything the user's
own settings do not explicitly allow. The ``commands`` profile (commands
spec "Launch") sets ``proceed-in-sandbox`` with empty ``allow`` and
``ask`` lists, so agy runs shell commands only under its terminal
sandbox, narrowed by read denies for the workspace complement and the
temp roots.
"""

from __future__ import annotations

import posixpath
import sys
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from collections.abc import Sequence

    from agy_hp import translate

# execute_url(regex:.*) is unvalidated: no tool offered in headless mode
# exercises it (spec fact 8), but the deny costs nothing and covers an agy
# that starts offering one.
CEILING_DENY: tuple[str, ...] = (
    "command(regex:.*)",
    "write_file(/)",
    "mcp(regex:.*)",
    "execute_url(regex:.*)",
)
SEALED_DENY: tuple[str, ...] = ("read_file(/)", "read_url(regex:.*)")
PROFILES: tuple[str, ...] = ("sealed", "read-only")
COMMANDS = "commands"
# The profiles `ask` accepts; `review` and build_overlay keep PROFILES.
ASK_PROFILES: tuple[str, ...] = (*PROFILES, COMMANDS)
# The ceiling without command(regex:.*): the commands profile runs commands
# in its sandboxed copy (commands spec "Launch", item 1).
COMMANDS_CEILING: tuple[str, ...] = ("write_file(/)", "mcp(regex:.*)", "execute_url(regex:.*)")
# Top-level system roots tools need. A read_file deny reaches agy's sandbox,
# and denying /bin or /usr stops ls and cat (spec fact 6), so these stay
# readable; every other workspace-complement entry is denied.
KEEP_ROOTS_MACOS: frozenset[str] = frozenset(
    {
        "/Applications",
        "/Library",
        "/System",
        "/bin",
        "/dev",
        "/etc",
        "/opt",
        "/private",
        "/sbin",
        "/usr",
        "/var",
    }
)
KEEP_ROOTS_LINUX: frozenset[str] = frozenset(
    {"/bin", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/libx32", "/opt", "/sbin", "/usr"}
)
# The temp-root denies also stop sandboxed writes there (spec facts 15 and 20).
TEMP_ROOTS: tuple[str, ...] = (
    "/tmp",  # noqa: S108 - a deny target, never a path this code opens
    "/private/tmp",
    "/var/tmp",  # noqa: S108 - a deny target, never a path this code opens
    "/private/var/tmp",
    "/var/folders",
    "/private/var/folders",
)


def build_overlay(
    profile: str, translated: Optional[translate.Translated], expanded: Sequence[str] = ()
) -> dict[str, object]:
    """Return the overlay for ``profile``.

    :param profile: ``sealed`` or ``read-only``.
    :param translated: Translated Claude rules (used by ``read-only``).
    :param expanded: Exact paths from launch-time glob expansion and the
        workspace complement (:attr:`expand.Expansion.deny_paths` of
        :func:`expand.launch_denies`, used by ``read-only``).
    :returns: The overlay as a JSON-compatible dict.
    :raises ValueError: For an unknown profile, or ``read-only`` without
        translated rules.
    """
    deny = list(CEILING_DENY)
    if profile == "sealed":
        deny += SEALED_DENY
    elif profile == "read-only":
        if translated is None:
            # Dropping the translated Claude denies would fail open.
            msg = "read-only profile requires translated rules"
            raise ValueError(msg)
        deny += list(translated.deny)
        deny += [f"read_file({path})" for path in expanded]
    else:
        msg = f"unknown profile {profile!r}"
        raise ValueError(msg)
    return {
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": False,
        "enableTerminalSandbox": True,
        "permissions": {"deny": list(dict.fromkeys(deny))},
    }


def keep_roots(platform: str) -> frozenset[str]:
    """Return the top-level roots the commands overlay leaves readable.

    :param platform: ``sys.platform`` value; anything but ``darwin`` uses the
        Linux list.
    :returns: The roots.
    """
    return KEEP_ROOTS_MACOS if platform == "darwin" else KEEP_ROOTS_LINUX


def denied_roots(complement: Sequence[str], platform: str) -> list[str]:
    """Return the top-level complement entries the commands overlay denies.

    :param complement: :attr:`expand.Expansion.paths` of the copy root.
    :param platform: ``sys.platform`` value.
    :returns: The entries, sorted.
    """
    keep = keep_roots(platform)
    return sorted(p for p in complement if posixpath.dirname(p) == "/" and p not in keep)


def build_commands_overlay(
    translated_deny: Sequence[str], complement: Sequence[str], *, platform: str = sys.platform
) -> dict[str, object]:
    """Return the commands profile's overlay (commands spec "Launch").

    :param translated_deny: :attr:`translate.Translated.deny` for the real
        project, unchanged (the probes pass their canary deny here).
    :param complement: :attr:`expand.Expansion.paths` of the copy root; the
        caller fails the run when the complement failed.
    :param platform: ``sys.platform`` value, which picks the keep list.
    :returns: The overlay as a JSON-compatible dict.
    """
    keep = keep_roots(platform)
    deny = [
        *COMMANDS_CEILING,
        "read_url(regex:.*)",
        *translated_deny,
        *(f"read_file({p})" for p in complement if p not in keep),
        *(f"read_file({p})" for p in TEMP_ROOTS),
    ]
    return {
        "toolPermission": "proceed-in-sandbox",
        "allowNonWorkspaceAccess": False,
        "enableTerminalSandbox": True,
        "permissions": {"allow": [], "ask": [], "deny": list(dict.fromkeys(deny))},
    }
