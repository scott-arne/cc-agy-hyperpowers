"""Build the per-run ``--settings`` overlay: a fixed ceiling plus a profile.

The overlay only ever adds denies. It never carries ``allow`` or ``ask``
and always forces ``toolPermission`` to ``request-review``, so headless
agy auto-denies anything the user's own settings do not explicitly allow.
"""

from __future__ import annotations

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
