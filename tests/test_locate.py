from __future__ import annotations

import os
from pathlib import Path

import pytest

from agy_hp import locate
from conftest import write_fake_agy


def test_agy_bin_is_authoritative(fake_agy: Path) -> None:
    assert locate.resolve_agy() == locate.Resolved(str(fake_agy), "AGY_BIN")


def test_invalid_agy_bin_never_falls_back(
    fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(fake_agy.parent))
    monkeypatch.setenv("AGY_BIN", str(tmp_path / "missing"))
    with pytest.raises(locate.LocateError) as info:
        locate.resolve_agy()
    assert info.value.status == "not-installed"
    assert "is not an executable file" in info.value.reason


def test_path_then_fallback(
    fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGY_BIN")
    monkeypatch.setenv("PATH", str(fake_agy.parent))
    assert locate.resolve_agy() == locate.Resolved(str(fake_agy), "PATH")
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    fallback = write_fake_agy(Path.home() / ".local" / "bin" / "agy")
    assert locate.resolve_agy() == locate.Resolved(str(fallback), "fallback")


def test_not_installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if any(os.access(p, os.X_OK) for p in ("/opt/antigravity/bin/agy", "/usr/local/bin/agy")):
        pytest.skip("a system agy exists in a fallback location")
    monkeypatch.delenv("AGY_BIN", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(locate.LocateError) as info:
        locate.resolve_agy()
    assert info.value.status == "not-installed"
    assert "install" in info.value.reason


@pytest.mark.parametrize(
    ("printed", "expected"),
    [("1.5.7", "1.5.7"), ("agy version 1.6", "1.6"), ("Antigravity CLI 2.0.1 (abc)", "2.0.1")],
)
def test_read_version(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch, printed: str, expected: str
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", printed)
    assert locate.read_version(str(fake_agy)) == expected


@pytest.mark.parametrize(("printed", "rc"), [("no digits", "0"), ("1.5.7", "1")])
def test_read_version_not_ready(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch, printed: str, rc: str
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", printed)
    monkeypatch.setenv("FAKE_AGY_VERSION_RC", rc)
    with pytest.raises(locate.LocateError) as info:
        locate.read_version(str(fake_agy))
    assert info.value.status == "not-ready"


@pytest.mark.parametrize(
    ("version", "ok"),
    [("1.5.7", True), ("1.5.6", False), ("1.6", True), ("2.0.0", True), ("1.5", False)],
)
def test_meets_floor(version: str, ok: bool) -> None:
    assert locate.meets_floor(version) is ok


def test_fingerprint(fake_agy: Path) -> None:
    fp = locate.fingerprint(str(fake_agy), "1.5.7")
    st = fake_agy.stat()
    assert fp == locate.Fingerprint(os.path.realpath(fake_agy), st.st_size, st.st_mtime_ns, "1.5.7")


def test_unlisted_version_is_unsupported(fake_agy: Path) -> None:
    assert not locate.is_supported(locate.fingerprint(str(fake_agy), "1.6.0"))
