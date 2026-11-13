from __future__ import annotations

import os
from pathlib import Path

import pytest

from agy_hp import fsafe


def test_cache_root_is_under_home() -> None:
    assert fsafe.cache_root() == Path.home() / ".cache" / "agy-hp"


def test_ensure_private_dir_creates_0700(tmp_path: Path) -> None:
    d = fsafe.ensure_private_dir(tmp_path / "a" / "b")
    assert d.is_dir()
    assert (d.stat().st_mode & 0o777) == 0o700


def test_ensure_private_dir_accepts_existing_0700(tmp_path: Path) -> None:
    d = tmp_path / "private"
    d.mkdir(mode=0o700)
    d.chmod(0o700)
    assert fsafe.ensure_private_dir(d) == d


@pytest.mark.parametrize("mode", [0o755, 0o777, 0o710, 0o770, 0o707])
def test_ensure_private_dir_rejects_open_existing_dir(tmp_path: Path, mode: int) -> None:
    d = tmp_path / "open"
    d.mkdir()
    d.chmod(mode)
    with pytest.raises(fsafe.UnsafePathError):
        fsafe.ensure_private_dir(d)
    assert (d.stat().st_mode & 0o777) == mode


def test_ensure_private_dir_rejects_symlink(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(fsafe.UnsafePathError):
        fsafe.ensure_private_dir(link)


def test_ensure_private_dir_rejects_foreign_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: real_uid + 1)
    with pytest.raises(fsafe.UnsafePathError):
        fsafe.ensure_private_dir(tmp_path)


def test_write_new_file_is_exclusive_and_private(tmp_path: Path) -> None:
    target = tmp_path / "f"
    fsafe.write_new_file(target, b"x")
    assert (target.stat().st_mode & 0o777) == 0o600
    with pytest.raises(FileExistsError):
        fsafe.write_new_file(target, b"y")


def test_write_new_file_refuses_symlink(tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "elsewhere")
    with pytest.raises(FileExistsError):
        fsafe.write_new_file(link, b"x")
    assert not (tmp_path / "elsewhere").exists()


def test_atomic_write_replaces_and_stays_private(tmp_path: Path) -> None:
    target = tmp_path / "f.json"
    fsafe.atomic_write(target, b"1")
    fsafe.atomic_write(target, b"2")
    assert target.read_bytes() == b"2"
    assert (target.stat().st_mode & 0o777) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["f.json"]


def test_read_private_file(tmp_path: Path) -> None:
    assert fsafe.read_private_file(tmp_path / "missing") is None
    good = tmp_path / "good"
    fsafe.write_new_file(good, b"ok")
    assert fsafe.read_private_file(good) == b"ok"
    wide = tmp_path / "wide"
    wide.write_bytes(b"x")
    wide.chmod(0o644)
    with pytest.raises(fsafe.UnsafePathError):
        fsafe.read_private_file(wide)
    link = tmp_path / "link"
    link.symlink_to(good)
    with pytest.raises(fsafe.UnsafePathError):
        fsafe.read_private_file(link)
