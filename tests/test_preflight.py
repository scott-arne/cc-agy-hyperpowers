from __future__ import annotations

import os
from pathlib import Path

import pytest

from agy_hp import locate
from conftest import write_fake_agy


def test_ok_and_fields(fake_agy: Path) -> None:
    out = locate.preflight()
    assert out["status"] == "ok"
    assert out["agyPath"] == str(fake_agy)
    assert out["agyVersion"] == "1.5.8"
    assert out["source"] == "AGY_BIN"
    assert out["reason"] == "ready"
    assert str(out["shimPath"]).endswith("plugins/agy-hp/bin/agy-hp")


def test_source_path_and_fallback(
    fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGY_BIN")
    monkeypatch.setenv("PATH", str(fake_agy.parent))
    assert locate.preflight()["source"] == "PATH"
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    write_fake_agy(Path.home() / ".local" / "bin" / "agy")
    assert locate.preflight()["source"] == "fallback"


def test_invalid_agy_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGY_BIN", str(tmp_path / "nope"))
    out = locate.preflight()
    assert out["status"] == "not-installed"
    assert out["source"] is None
    assert out["agyPath"] is None


@pytest.mark.usefixtures("fake_agy")
def test_unvalidated_version(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.6.0")
    out = locate.preflight()
    assert out["status"] == "not-ready"
    assert "run /agy-hp:setup" in str(out["reason"])


@pytest.mark.usefixtures("fake_agy")
def test_models_failure_is_not_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODELS", "fail")
    assert locate.preflight()["status"] == "not-ready"


@pytest.mark.usefixtures("fake_agy")
def test_before_launch_can_stop() -> None:
    out = locate.preflight(before_launch=lambda _agy: "blocked by Claude rule Bash(agy:*)")
    assert out["status"] == "not-ready"
    assert out["reason"] == "blocked by Claude rule Bash(agy:*)"


def test_cache_hit_expiry_and_invalidation(fake_agy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert locate.preflight()["status"] == "ok"
    monkeypatch.setenv("FAKE_AGY_MODELS", "fail")
    assert locate.preflight()["status"] == "ok", "a fresh ok result is cached"
    real_now = locate._now()
    monkeypatch.setattr(locate, "_now", lambda: real_now + locate.PREFLIGHT_TTL_S + 1)
    assert locate.preflight()["status"] == "not-ready", "expired cache re-checks"
    monkeypatch.setattr(locate, "_now", lambda: real_now)
    st = fake_agy.stat()
    os.utime(fake_agy, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    assert locate.preflight()["status"] == "not-ready", "a changed binary misses the cache"


def test_cache_misses_when_version_changes(fake_agy: Path) -> None:
    fp = locate.fingerprint(str(fake_agy), "1.5.7")
    locate.store_ready(fp)
    assert locate.cached_ready(fp)
    assert not locate.cached_ready(locate.fingerprint(str(fake_agy), "1.5.8"))


def test_binary_vanishing_after_version_is_not_ready(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_read = locate.read_version

    def read_then_remove(path: str) -> str:
        version = real_read(path)
        fake_agy.unlink()
        return version

    monkeypatch.setattr(locate, "read_version", read_then_remove)
    out = locate.preflight()
    assert out["status"] == "not-ready"
    assert "disappeared" in str(out["reason"])


def test_preflight_reports_commands(fake_agy: Path) -> None:
    assert locate.preflight()["commands"] is False
    locate.record_validated(locate.fingerprint(str(fake_agy), "1.5.8"), profiles=("commands",))
    assert locate.preflight()["commands"] is True


def test_preflight_commands_is_null_without_a_fingerprint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGY_BIN", str(tmp_path / "nope"))
    assert locate.preflight()["commands"] is None


@pytest.mark.usefixtures("fake_agy")
def test_preflight_commands_is_null_when_fingerprinting_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def vanished(_path: str, _version: str) -> locate.Fingerprint:
        msg = "gone"
        raise FileNotFoundError(msg)

    monkeypatch.setattr(locate, "fingerprint", vanished)
    assert locate.preflight()["commands"] is None
