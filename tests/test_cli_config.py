from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from agy_hp import cli, config

if TYPE_CHECKING:
    from collections.abc import Mapping

SHIM = Path(__file__).resolve().parents[1] / "plugins" / "agy-hp" / "bin" / "agy-hp"
KEYS = {"status", "exitCode", "reason", "path", "triggers"}
ALL_OFF = {
    "change-done": False,
    "commit": False,
    "stuck": False,
    "design": False,
    "ui": False,
}


def _path() -> Path:
    return Path.home() / ".config" / "agy-hp" / "config.json"


def run_config(*args: str) -> tuple[int, dict[str, object]]:
    proc = subprocess.run([str(SHIM), "config", *args], capture_output=True, text=True, check=False)
    lines = proc.stdout.splitlines()
    assert len(lines) == 1, (proc.stdout, proc.stderr)
    out = json.loads(lines[0])
    assert isinstance(out, dict)
    assert set(out) == KEYS
    assert out["exitCode"] == proc.returncode
    assert out["path"] == str(_path())
    return proc.returncode, out


def main_config(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, object]]:
    old = os.umask(0o022)
    os.umask(old)
    try:
        code = cli.main(["config", *args])
    finally:
        os.umask(old)  # cli.main sets umask 077 for the whole test process.
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1, lines
    out = json.loads(lines[0])
    assert isinstance(out, dict)
    assert set(out) == KEYS
    assert out["exitCode"] == code
    return code, out


def test_read_without_a_file() -> None:
    code, out = run_config()
    assert (code, out["status"], out["reason"], out["triggers"]) == (0, "ok", None, ALL_OFF)
    assert not _path().exists()


@pytest.mark.parametrize(
    ("value", "on"),
    [("commit,stuck", ["commit", "stuck"]), ("none", []), ("design", ["design"]), ("ui", ["ui"])],
)
def test_write_then_read(value: str, on: list[str]) -> None:
    expected = {**ALL_OFF, **dict.fromkeys(on, True)}
    code, out = run_config("--triggers", value)
    assert (code, out["status"], out["triggers"]) == (0, "ok", expected)
    assert json.loads(_path().read_text()) == {"schema": 1, "triggers": expected}
    assert stat.S_IMODE(_path().stat().st_mode) == 0o600
    assert stat.S_IMODE(_path().parent.stat().st_mode) == 0o700
    assert run_config()[1]["triggers"] == expected


@pytest.mark.parametrize("value", ["bogus", "", "commit,commit", "none,commit", "commit,"])
def test_bad_lists_write_nothing(value: str) -> None:
    code, out = run_config("--triggers", value)
    assert (code, out["status"], out["triggers"]) == (2, "usage-error", ALL_OFF)
    assert isinstance(out["reason"], str)
    assert not _path().exists()


@pytest.mark.parametrize("args", [["--bogus"], ["--triggers"], ["--format", "xml"]])
def test_parse_errors_keep_the_config_shape(args: list[str]) -> None:
    code, out = run_config(*args)
    assert (code, out["status"], out["triggers"]) == (2, "usage-error", ALL_OFF)


def test_format_text_still_prints_json() -> None:
    code, out = run_config("--format", "text")
    assert (code, out["status"]) == (0, "ok")


def test_unreadable_file_is_an_error() -> None:
    _path().parent.mkdir(parents=True, mode=0o700)
    _path().write_text("{broken")
    code, out = run_config()
    assert (code, out["status"], out["triggers"]) == (5, "error", ALL_OFF)
    assert "is not a valid agy-hp config" in str(out["reason"])


def test_symlinked_file_is_refused() -> None:
    _path().parent.mkdir(parents=True, mode=0o700)
    target = _path().parent / "real.json"
    target.write_text("{}")
    _path().symlink_to(target)
    code, out = run_config("--triggers", "commit")
    assert (code, out["status"], out["triggers"]) == (5, "error", ALL_OFF)
    assert "remove it" in str(out["reason"])
    assert target.read_text() == "{}"


def test_xdg_config_home_moves_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    proc = subprocess.run(
        [str(SHIM), "config", "--triggers", "stuck"], capture_output=True, text=True, check=False
    )
    out = json.loads(proc.stdout)
    assert out["path"] == str(tmp_path / "xdg" / "agy-hp" / "config.json")
    assert (tmp_path / "xdg" / "agy-hp" / "config.json").is_file()


def test_not_durable_reports_the_written_settings(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    written = {**ALL_OFF, "commit": True}

    def not_durable(_path: Path, _triggers: object) -> dict[str, bool]:
        raise config.NotDurableError(written, OSError(5, "Input/output error"))

    monkeypatch.setattr(config, "write_triggers", not_durable)
    code, out = main_config(capsys, "--triggers", "commit")
    assert (code, out["status"], out["triggers"]) == (5, "error", written)
    assert str(out["reason"]).startswith("the new settings are in place but may not survive")


def test_internal_error_keeps_the_config_shape(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_path: Path) -> dict[str, bool]:
        msg = "unexpected"
        raise RuntimeError(msg)

    monkeypatch.setattr(config, "read_triggers", boom)
    code, out = main_config(capsys)
    assert (code, out["status"], out["triggers"]) == (5, "error", ALL_OFF)
    assert out["reason"] == "internal error: RuntimeError: unexpected"


def test_interrupt_during_the_write_reports_what_is_on_disk(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write = config.write_triggers

    def interrupted_write(path: Path, triggers: Mapping[str, bool]) -> dict[str, bool]:
        # Delivered while _config holds the signals, so it cannot cut the
        # write short between creating the temporary file and the fsyncs.
        os.kill(os.getpid(), signal.SIGINT)
        return real_write(path, triggers)

    monkeypatch.setattr(config, "write_triggers", interrupted_write)
    code, out = main_config(capsys, "--triggers", "commit")
    assert (code, out["status"], out["triggers"]) == (0, "ok", {**ALL_OFF, "commit": True})
    assert json.loads(_path().read_text())["triggers"] == {**ALL_OFF, "commit": True}
    assert [p.name for p in _path().parent.iterdir()] == ["config.json"]


@pytest.mark.parametrize("args", [[], ["--bogus"]])
def test_unresolvable_path_keeps_the_config_shape(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    def no_home() -> Path:
        msg = "Could not determine home directory."
        raise RuntimeError(msg)

    monkeypatch.setattr(config, "config_path", no_home)
    code, out = main_config(capsys, *args)
    assert out["path"] is None
    assert out["triggers"] == ALL_OFF
    assert (code, out["status"]) == ((5, "error") if not args else (2, "usage-error"))
