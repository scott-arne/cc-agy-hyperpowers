from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING

import pytest

from agy_hp import claude_rules, guards, translate
from agy_hp.claude_rules import Rule

if TYPE_CHECKING:
    from pathlib import Path


def _write(path: Path, data: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))
    return path


@pytest.fixture
def layout(tmp_path: Path) -> tuple[Path, Path, Path]:
    return tmp_path / "proj", tmp_path / "home", tmp_path / "managed"


def _load(layout: tuple[Path, Path, Path]) -> list[Rule]:
    root, home, managed = layout
    return claude_rules.load_rules(root, home=home, managed_root=managed)


def test_union_of_every_layer(layout: tuple[Path, Path, Path]) -> None:
    root, home, managed = layout
    m = _write(managed / "managed-settings.json", {"permissions": {"deny": ["Read(//etc/secret)"]}})
    d = _write(managed / "managed-settings.d" / "10.json", {"permissions": {"ask": ["WebFetch"]}})
    u = _write(
        home / ".claude" / "settings.json",
        {
            "permissions": {"deny": ["Bash(git push:*)"], "allow": ["Read(./x)"]},
            "sandbox": {"filesystem": {"denyRead": ["~/.ssh", "/abs/dir", ".env"]}},
        },
    )
    p = _write(root / ".claude" / "settings.json", {"permissions": {"ask": ["Read(./.env)"]}})
    loc = _write(root / ".claude" / "settings.local.json", {"permissions": {"deny": []}})
    assert _load(layout) == [
        Rule("Read(//etc/secret)", "deny", m),
        Rule("WebFetch", "ask", d),
        Rule("Bash(git push:*)", "deny", u),
        Rule("Read(~/.ssh)", "denyRead", u),
        Rule("Read(//abs/dir)", "denyRead", u),
        Rule("Read(.env)", "denyRead", u),
        Rule("Read(./.env)", "ask", p),
    ]
    assert loc.exists()


def test_missing_files_are_skipped(layout: tuple[Path, Path, Path]) -> None:
    assert _load(layout) == []


@pytest.mark.parametrize(
    ("content", "field"),
    [
        ("not json", "file"),
        ("[1]", "top level"),
        ({"permissions": []}, "permissions"),
        ({"permissions": {"deny": "Read"}}, "permissions.deny"),
        ({"permissions": {"ask": [3]}}, "permissions.ask"),
        ({"sandbox": "x"}, "sandbox"),
        ({"sandbox": {"filesystem": 1}}, "sandbox.filesystem"),
        ({"sandbox": {"filesystem": {"denyRead": "~/.ssh"}}}, "sandbox.filesystem.denyRead"),
    ],
)
def test_bad_shapes_fail_closed(
    layout: tuple[Path, Path, Path], content: object, field: str
) -> None:
    root, _home, _managed = layout
    path = _write(root / ".claude" / "settings.json", content)
    with pytest.raises(claude_rules.SettingsError) as info:
        _load(layout)
    assert info.value.path == path
    assert info.value.field == field


def test_unreadable_file_fails_closed(layout: tuple[Path, Path, Path]) -> None:
    root, _home, _managed = layout
    path = _write(root / ".claude" / "settings.json", "{}")
    path.chmod(0)
    try:
        with pytest.raises(claude_rules.SettingsError) as info:
            _load(layout)
        assert info.value.field == "file"
    finally:
        path.chmod(0o600)


def test_default_managed_root() -> None:
    root = claude_rules.default_managed_root()
    assert root is None or root in claude_rules.MANAGED_ROOTS.values()


def test_launch_dir_layers_and_relative_specs_are_added(
    layout: tuple[Path, Path, Path],
) -> None:
    root, home, managed = layout
    launch = root / "packages" / "foo"
    u = _write(
        home / ".claude" / "settings.json",
        {"permissions": {"deny": ["Read(a/b)", "Read(.env)", "Read(//abs)", "Read(~/x)"]}},
    )
    p = _write(root / ".claude" / "settings.json", {"permissions": {"ask": ["Read(./top/*)"]}})
    s = _write(launch / ".claude" / "settings.json", {"permissions": {"deny": ["Bash(x)"]}})
    loc = _write(
        launch / ".claude" / "settings.local.json",
        {"sandbox": {"filesystem": {"denyRead": ["secrets"]}}},
    )
    rules = claude_rules.load_rules(root, home=home, managed_root=managed, launch_dir=launch)
    assert rules == [
        Rule("Read(a/b)", "deny", u),
        Rule("Read(.env)", "deny", u),
        Rule("Read(//abs)", "deny", u),
        Rule("Read(~/x)", "deny", u),
        Rule("Read(./top/*)", "ask", p),
        Rule("Bash(x)", "deny", s),
        Rule("Read(secrets)", "denyRead", loc),
        # Only project-relative specs gain a copy anchored at the launch dir.
        Rule(f"Read(/{launch}/a/b)", "deny", u),
        Rule(f"Read(/{launch}/top/*)", "ask", p),
    ]


def test_launch_dir_equal_to_root_adds_nothing(layout: tuple[Path, Path, Path]) -> None:
    root, home, managed = layout
    _write(root / ".claude" / "settings.json", {"permissions": {"deny": ["Read(a/b)"]}})
    rules = claude_rules.load_rules(root, home=home, managed_root=managed, launch_dir=root)
    assert rules == _load(layout)


def test_glob_characters_in_the_launch_dir_fail_closed(layout: tuple[Path, Path, Path]) -> None:
    root, home, managed = layout
    launch = root / "pk[g]"
    u = _write(home / ".claude" / "settings.json", {"permissions": {"deny": ["Read(a/b)"]}})
    rules = claude_rules.load_rules(root, home=home, managed_root=managed, launch_dir=launch)
    assert rules[0] == Rule("Read(a/b)", "deny", u)
    assert len(rules) == 2
    out = translate.translate(rules, project_root=root, home=home)
    # The top-level copy keeps its exact deny; the launch-dir copy cannot be written safely.
    assert out.deny == (f"read_file({root}/a/b)", "read_file(/)")
    assert [c for c, _ in out.restricted] == ["read_file"]
    assert str(launch) in out.restricted[0][1]


def test_unreadable_managed_drop_in_directory_is_an_error(
    layout: tuple[Path, Path, Path],
) -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root ignores directory permissions")
    managed = layout[2]
    drop_in = managed / "managed-settings.d"
    _write(drop_in / "10.json", {"permissions": {"deny": ["WebFetch"]}})
    drop_in.chmod(0)
    try:
        with pytest.raises(claude_rules.SettingsError) as info:
            _load(layout)
    finally:
        drop_in.chmod(0o700)
    assert info.value.path == drop_in


def test_drop_in_that_is_not_a_directory_or_missing_means_no_drop_ins(
    layout: tuple[Path, Path, Path],
) -> None:
    managed = layout[2]
    _write(managed / "managed-settings.d", "not a directory")
    assert _load(layout) == []


def test_only_json_files_in_the_drop_in_directory_are_read(
    layout: tuple[Path, Path, Path],
) -> None:
    managed = layout[2]
    d = _write(managed / "managed-settings.d" / "10.json", {"permissions": {"ask": ["WebFetch"]}})
    _write(managed / "managed-settings.d" / "20.txt", "ignored")
    assert _load(layout) == [Rule("WebFetch", "ask", d)]


def test_glob_characters_in_the_launch_dir_refuse_wrapper_reads(
    layout: tuple[Path, Path, Path],
) -> None:
    root, home, managed = layout
    launch = root / "pk[g]"
    _write(home / ".claude" / "settings.json", {"permissions": {"deny": ["Read(a/b)"]}})
    rules = claude_rules.load_rules(root, home=home, managed_root=managed, launch_dir=launch)
    assert guards.read_patterns(rules, project_root=root, home=home) is None
