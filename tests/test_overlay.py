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
