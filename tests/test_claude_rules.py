from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from agy_hp import claude_rules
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
