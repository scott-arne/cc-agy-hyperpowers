from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from agy_hp import config

ALL_OFF = {
    "change-done": False,
    "commit": False,
    "stuck": False,
    "design": False,
    "ui": False,
}


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "cfg" / "agy-hp" / "config.json"


def _write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(data if isinstance(data, str) else json.dumps(data))


def test_config_path_defaults_to_home() -> None:
    assert config.config_path() == Path.home() / ".config" / "agy-hp" / "config.json"


def test_config_path_uses_absolute_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert config.config_path() == tmp_path / "xdg" / "agy-hp" / "config.json"


@pytest.mark.parametrize("value", ["", "relative/dir"])
def test_config_path_ignores_empty_or_relative_xdg(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", value)
    assert config.config_path() == Path.home() / ".config" / "agy-hp" / "config.json"


def test_missing_file_is_all_off(path: Path) -> None:
    assert config.read_triggers(path) == ALL_OFF


def test_valid_file(path: Path) -> None:
    _write(path, {"schema": 1, "triggers": {**ALL_OFF, "commit": True, "design": True}})
    assert config.read_triggers(path) == {**ALL_OFF, "commit": True, "design": True}


def test_absent_trigger_is_off_and_unknown_keys_are_ignored(path: Path) -> None:
    _write(path, {"schema": 1, "extra": [1], "triggers": {"stuck": True, "later": "x"}})
    assert config.read_triggers(path) == {**ALL_OFF, "stuck": True}


def test_file_from_before_the_ui_trigger_reads_ui_as_off(path: Path) -> None:
    four = {"change-done": True, "commit": False, "stuck": False, "design": True}
    _write(path, {"schema": 1, "triggers": four})
    assert config.read_triggers(path) == {**four, "ui": False}


def test_missing_triggers_object_is_all_off(path: Path) -> None:
    _write(path, {"schema": 1})
    assert config.read_triggers(path) == ALL_OFF


@pytest.mark.parametrize(
    ("content", "detail"),
    [
        ("{not json", "not valid JSON"),
        ("[" * 100000 + "]" * 100000, "larger than 65536 bytes"),
        # Deep nesting raises RecursionError on some Pythons and parses as a
        # list on others; both must be refused.
        ("[" * 30000 + "]" * 30000, "config: it is not"),
        ("[1, 2]", "not a JSON object"),
        ('{"schema": 2, "triggers": {}}', "schema must be 1"),
        ('{"schema": true, "triggers": {}}', "schema must be 1"),
        ('{"triggers": {}}', "schema must be 1"),
        ('{"schema": 1, "triggers": []}', "triggers must be an object"),
        ('{"schema": 1, "triggers": {"commit": "yes"}}', "trigger commit must be true or false"),
        ('{"schema": 1, "triggers": {"stuck": 1}}', "trigger stuck must be true or false"),
    ],
)
def test_malformed_file_is_an_error(path: Path, content: str, detail: str) -> None:
    _write(path, content)
    with pytest.raises(config.ConfigError) as info:
        config.read_triggers(path)
    assert info.value.status == "error"
    assert info.value.reason.startswith(f"{path} is not a valid agy-hp config: ")
    assert detail in info.value.reason


def test_invalid_utf8_is_malformed(path: Path) -> None:
    path.parent.mkdir(parents=True, mode=0o700)
    path.write_bytes(b'{"schema": 1, "triggers": {"\xff": true}}')
    with pytest.raises(config.ConfigError) as info:
        config.read_triggers(path)
    assert "not valid JSON" in info.value.reason


def test_symlink_is_refused_on_read(path: Path, tmp_path: Path) -> None:
    target = tmp_path / "real.json"
    target.write_text(json.dumps({"schema": 1, "triggers": {"commit": True}}))
    path.parent.mkdir(parents=True, mode=0o700)
    path.symlink_to(target)
    with pytest.raises(config.ConfigError) as info:
        config.read_triggers(path)
    assert info.value.status == "error"
    assert info.value.reason == f"{path} is a symlink; remove it, then run /agy-hp:setup again"


@pytest.mark.parametrize("kind", ["fifo", "directory"])
def test_non_regular_entry_is_refused_on_read(path: Path, kind: str) -> None:
    path.parent.mkdir(parents=True, mode=0o700)
    if kind == "fifo":
        os.mkfifo(path)
    else:
        path.mkdir()
    with pytest.raises(config.ConfigError) as info:
        config.read_triggers(path)
    assert info.value.reason == (
        f"{path} is not a regular file; remove it, then run /agy-hp:setup again"
    )


@pytest.mark.parametrize(
    ("value", "on"),
    [
        ("none", []),
        ("commit", ["commit"]),
        ("design,change-done", ["design", "change-done"]),
        ("ui", ["ui"]),
        (
            "change-done,commit,stuck,design,ui",
            ["change-done", "commit", "stuck", "design", "ui"],
        ),
    ],
)
def test_parse_list(value: str, on: list[str]) -> None:
    assert config.parse_list(value) == {**ALL_OFF, **dict.fromkeys(on, True)}


@pytest.mark.parametrize(
    ("value", "detail"),
    [
        ("bogus", "unknown trigger 'bogus'"),
        ("", "empty element"),
        ("commit,", "empty element"),
        ("commit,commit", "named twice"),
        ("none,commit", "cannot be combined"),
        ("commit,none", "cannot be combined"),
        ("Commit", "unknown trigger 'Commit'"),
    ],
)
def test_parse_list_refuses(value: str, detail: str) -> None:
    with pytest.raises(config.ConfigError) as info:
        config.parse_list(value)
    assert info.value.status == "usage-error"
    assert detail in info.value.reason


def test_write_creates_private_file_and_directory(path: Path) -> None:
    written = config.write_triggers(path, {"commit": True})
    assert written == {**ALL_OFF, "commit": True}
    assert json.loads(path.read_text()) == {"schema": 1, "triggers": written}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert config.read_triggers(path) == written
    assert [p.name for p in path.parent.iterdir()] == ["config.json"]


def test_write_drops_unknown_keys_and_replaces_malformed_file(path: Path) -> None:
    _write(path, {"schema": 1, "extra": 1, "triggers": {"later": True}})
    config.write_triggers(path, {"stuck": True})
    assert json.loads(path.read_text()) == {"schema": 1, "triggers": {**ALL_OFF, "stuck": True}}
    _write(path, "{broken")
    config.write_triggers(path, {})
    assert config.read_triggers(path) == ALL_OFF


def test_write_refuses_symlinked_file(path: Path, tmp_path: Path) -> None:
    target = tmp_path / "real.json"
    target.write_text("{}")
    path.parent.mkdir(parents=True, mode=0o700)
    path.symlink_to(target)
    with pytest.raises(config.ConfigError) as info:
        config.write_triggers(path, {"commit": True})
    assert info.value.reason == f"{path} is a symlink; remove it, then run /agy-hp:setup again"
    assert target.read_text() == "{}"
    assert path.is_symlink()


def test_write_refuses_non_regular_file(path: Path) -> None:
    path.parent.mkdir(parents=True, mode=0o700)
    path.mkdir()
    with pytest.raises(config.ConfigError) as info:
        config.write_triggers(path, {"commit": True})
    assert "is not a regular file; remove it" in info.value.reason
    assert path.is_dir()


def test_write_refuses_symlinked_directory(path: Path, tmp_path: Path) -> None:
    real = tmp_path / "elsewhere"
    real.mkdir(mode=0o700)
    path.parent.parent.mkdir(parents=True)
    path.parent.symlink_to(real)
    with pytest.raises(config.ConfigError) as info:
        config.write_triggers(path, {"commit": True})
    assert info.value.status == "error"
    assert list(real.iterdir()) == []


def test_write_fsyncs_file_then_directory(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced: list[tuple[bool, int]] = []
    real_fsync = os.fsync

    def spy(fd: int) -> None:
        st = os.fstat(fd)
        synced.append((stat.S_ISDIR(st.st_mode), st.st_ino))
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy)
    config.write_triggers(path, {"design": True})
    assert synced == [(False, path.stat().st_ino), (True, path.parent.stat().st_ino)]


def test_failure_before_rename_keeps_old_file(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config.write_triggers(path, {"stuck": True})
    before = path.read_bytes()

    def no_space(_self: Path, _target: object) -> Path:
        raise OSError(28, "No space left on device")

    # Path.replace, not os.replace: on Python 3.9 and 3.10 Path binds
    # os.replace at import time, so patching os would not reach it.
    monkeypatch.setattr(Path, "replace", no_space)
    with pytest.raises(config.ConfigError) as info:
        config.write_triggers(path, {"commit": True})
    assert not isinstance(info.value, config.NotDurableError)
    assert info.value.status == "error"
    assert "No space left on device" in info.value.reason
    assert path.read_bytes() == before
    assert [p.name for p in path.parent.iterdir()] == ["config.json"]


def test_interrupted_write_keeps_old_file(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config.write_triggers(path, {"stuck": True})
    before = path.read_bytes()

    def interrupted(_self: Path, _target: object) -> Path:
        raise KeyboardInterrupt

    monkeypatch.setattr(Path, "replace", interrupted)
    with pytest.raises(KeyboardInterrupt):
        config.write_triggers(path, {"commit": True})
    assert path.read_bytes() == before
    assert [p.name for p in path.parent.iterdir()] == ["config.json"]


def test_directory_fsync_failure_reports_written_settings(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_fsync = os.fsync

    def fail_on_directory(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(5, "Input/output error")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fail_on_directory)
    with pytest.raises(config.NotDurableError) as info:
        config.write_triggers(path, {"commit": True})
    assert info.value.status == "error"
    assert info.value.reason.startswith(
        "the new settings are in place but may not survive a crash: "
    )
    assert info.value.triggers == {**ALL_OFF, "commit": True}
    assert config.read_triggers(path) == {**ALL_OFF, "commit": True}
