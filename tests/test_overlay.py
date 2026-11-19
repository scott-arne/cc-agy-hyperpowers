from __future__ import annotations

from pathlib import Path
from typing import Optional

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agy_hp import locate, overlay, runner, translate

CEILING = ["command(regex:.*)", "write_file(/)", "mcp(regex:.*)", "execute_url(regex:.*)"]


def test_sealed_profile_exact() -> None:
    assert overlay.build_overlay("sealed", None) == {
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": False,
        "enableTerminalSandbox": True,
        "permissions": {"deny": [*CEILING, "read_file(/)", "read_url(regex:.*)"]},
    }


def test_read_only_adds_translated_denies() -> None:
    t = translate.Translated(("read_file(/proj/.env)", "read_url(x.com)"), ())
    got = overlay.build_overlay("read-only", t)
    assert got["permissions"] == {"deny": [*CEILING, "read_file(/proj/.env)", "read_url(x.com)"]}


def test_read_only_adds_expanded_paths() -> None:
    t = translate.Translated(("read_url(x.com)",), (), ("/**/.env",))
    got = overlay.build_overlay("read-only", t, ("/proj/.env", "/proj/a/.env"))
    assert got["permissions"] == {
        "deny": [*CEILING, "read_url(x.com)", "read_file(/proj/.env)", "read_file(/proj/a/.env)"]
    }


def test_sealed_ignores_expanded_paths() -> None:
    assert overlay.build_overlay("sealed", None, ("/proj/.env",)) == overlay.build_overlay(
        "sealed", None
    )


def test_unknown_profile() -> None:
    with pytest.raises(ValueError, match="profile"):
        overlay.build_overlay("write", None)


@pytest.mark.parametrize("profile", overlay.PROFILES)
def test_ceiling_denies_execute_url(profile: str) -> None:
    perms = overlay.build_overlay(profile, translate.Translated((), ()))["permissions"]
    assert isinstance(perms, dict)
    assert "execute_url(regex:.*)" in perms["deny"]


_deny = st.lists(st.text(min_size=0, max_size=30), max_size=8)


@given(
    profile=st.sampled_from(overlay.PROFILES),
    deny=_deny,
    prompt=st.text(max_size=60),
    model=st.none() | st.text(alphabet="abc-.", max_size=10),
)
def test_overlay_and_argv_invariants(
    profile: str, deny: list[str], prompt: str, model: Optional[str]
) -> None:
    ovl = overlay.build_overlay(profile, translate.Translated(tuple(deny), ()))
    perms = ovl["permissions"]
    assert isinstance(perms, dict)
    assert set(perms) == {"deny"}
    assert all(rule in perms["deny"] for rule in CEILING)
    assert ovl["toolPermission"] == "request-review"
    assert ovl["allowNonWorkspaceAccess"] is False
    assert ovl["enableTerminalSandbox"] is True
    req = runner.RunRequest(
        agy=locate.Resolved("/x/agy", "AGY_BIN"),
        overlay=ovl,
        prompt=prompt or "p",
        workdir=Path("/w"),
        model=model,
    )
    argv = runner.build_argv(req, Path("/run"))
    assert "--dangerously-skip-permissions" not in argv
    assert argv[argv.index("--mode") + 1] == "plan"


def test_read_only_without_translated_rules_raises() -> None:
    with pytest.raises(ValueError, match="translated"):
        overlay.build_overlay("read-only", None)
    assert overlay.build_overlay("sealed", None)["permissions"]


MAC_ROOT = (
    "/.vol",
    "/Applications",
    "/Library",
    "/System",
    "/Volumes",
    "/bin",
    "/cores",
    "/dev",
    "/etc",
    "/home",
    "/opt",
    "/private",
    "/sbin",
    "/tmp",
    "/usr",
    "/var",
)
LINUX_ROOT = (
    "/.hidden",
    "/bin",
    "/boot",
    "/dev",
    "/etc",
    "/lib",
    "/lib32",
    "/lib64",
    "/libx32",
    "/mnt",
    "/opt",
    "/proc",
    "/run",
    "/sbin",
    "/sys",
    "/tmp",
    "/usr",
    "/var",
)
TEMPS = [
    "read_file(/tmp)",
    "read_file(/private/tmp)",
    "read_file(/var/tmp)",
    "read_file(/private/var/tmp)",
    "read_file(/var/folders)",
    "read_file(/private/var/folders)",
]


def test_commands_overlay_exact_on_macos() -> None:
    got = overlay.build_commands_overlay(
        ("read_file(/proj/.env)",), (*MAC_ROOT, "/Users/me/other"), platform="darwin"
    )
    assert got == {
        "toolPermission": "proceed-in-sandbox",
        "allowNonWorkspaceAccess": False,
        "enableTerminalSandbox": True,
        "permissions": {
            "allow": [],
            "ask": [],
            "deny": [
                "write_file(/)",
                "mcp(regex:.*)",
                "execute_url(regex:.*)",
                "read_url(regex:.*)",
                "read_file(/proj/.env)",
                "read_file(/.vol)",
                "read_file(/Volumes)",
                "read_file(/cores)",
                "read_file(/home)",
                "read_file(/tmp)",
                "read_file(/Users/me/other)",
                *TEMPS[1:],
            ],
        },
    }


def test_commands_overlay_keeps_the_linux_system_roots() -> None:
    perms = overlay.build_commands_overlay((), LINUX_ROOT, platform="linux")["permissions"]
    assert isinstance(perms, dict)
    assert [d for d in perms["deny"] if d.startswith("read_file(")] == [
        "read_file(/.hidden)",
        "read_file(/boot)",
        "read_file(/mnt)",
        "read_file(/proc)",
        "read_file(/run)",
        "read_file(/sys)",
        "read_file(/tmp)",
        "read_file(/var)",
        *TEMPS[1:],
    ]
    assert "command(regex:.*)" not in perms["deny"]


def test_denied_roots_are_the_sorted_top_level_entries() -> None:
    assert overlay.denied_roots((*MAC_ROOT, "/Users/me/x"), "darwin") == [
        "/.vol",
        "/Volumes",
        "/cores",
        "/home",
        "/tmp",
    ]


def test_ask_accepts_commands_and_build_overlay_keeps_two_profiles() -> None:
    assert overlay.ASK_PROFILES == ("sealed", "read-only", "commands")
    assert overlay.PROFILES == ("sealed", "read-only")
    with pytest.raises(ValueError, match="profile"):
        overlay.build_overlay("commands", translate.Translated((), ()))
