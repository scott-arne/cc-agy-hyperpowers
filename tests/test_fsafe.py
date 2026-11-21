from __future__ import annotations

import contextlib
import os
import re
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from agy_hp import fsafe
from conftest import needs_nofollow_chmod, needs_safe_rmtree

if TYPE_CHECKING:
    from collections.abc import Iterator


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


# Saved before any test patches os.chmod, so teardown can always restore modes.
_REAL_CHMOD = os.chmod


def _unlock(*dirs: Path) -> None:
    # Parents first, so each later path is reachable.
    for d in dirs:
        with contextlib.suppress(FileNotFoundError):
            _REAL_CHMOD(d, 0o700)


@pytest.fixture
def locked_tree(tmp_path: Path) -> Iterator[Path]:
    """A tree with directories at mode 000 and 500, which plain rmtree cannot remove."""
    tree = tmp_path / "tree"
    (tree / "a" / "b").mkdir(parents=True)
    (tree / "a" / "b" / "f").write_text("x")
    (tree / "c").mkdir()
    (tree / "c" / "g").write_text("y")
    _REAL_CHMOD(tree / "a" / "b", 0)
    _REAL_CHMOD(tree / "a", 0o500)
    _REAL_CHMOD(tree / "c", 0)
    yield tree
    _unlock(tree, tree / "a", tree / "a" / "b", tree / "c")


@needs_safe_rmtree
@needs_nofollow_chmod
def test_remove_tree_removes_directories_at_mode_000_and_500(locked_tree: Path) -> None:
    assert fsafe.remove_tree(locked_tree) is True
    assert not os.path.lexists(locked_tree)


@needs_safe_rmtree
@needs_nofollow_chmod
def test_remove_tree_removes_a_tree_whose_root_is_at_mode_000(locked_tree: Path) -> None:
    _REAL_CHMOD(locked_tree, 0)
    assert fsafe.remove_tree(locked_tree) is True
    assert not os.path.lexists(locked_tree)


@needs_safe_rmtree
@needs_nofollow_chmod
def test_remove_tree_leaves_a_linked_outside_directory_alone(
    locked_tree: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("k")
    _REAL_CHMOD(outside, 0o750)
    # Inside the mode-000 directory the first rmtree cannot reach the link, so
    # the permission pass must walk over it without following it.
    _REAL_CHMOD(locked_tree / "c", 0o700)
    (locked_tree / "c" / "link").symlink_to(outside)
    _REAL_CHMOD(locked_tree / "c", 0)
    assert fsafe.remove_tree(locked_tree) is True
    assert (outside.stat().st_mode & 0o777) == 0o750
    assert (outside / "keep").read_text() == "k"


def test_remove_tree_does_nothing_where_rmtree_is_unsafe(
    locked_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = locked_tree.parent / "plain"
    plain.mkdir()
    monkeypatch.setattr(shutil.rmtree, "avoids_symlink_attacks", False)
    assert fsafe.remove_tree(plain) is False
    assert plain.is_dir()


@needs_safe_rmtree
@pytest.mark.parametrize("error", [ValueError, NotImplementedError])
def test_remove_tree_reports_a_tree_it_cannot_unlock(
    locked_tree: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def unsupported(*_args: Any, **_kwargs: Any) -> None:
        msg = "chmod: follow_symlinks unavailable on this platform"
        raise error(msg)

    monkeypatch.setattr(os, "chmod", unsupported)
    assert fsafe.remove_tree(locked_tree) is False
    assert os.path.lexists(locked_tree)


@needs_safe_rmtree
@needs_nofollow_chmod
def test_remove_tree_skips_only_the_directory_whose_chmod_fails(
    locked_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse_c(name: Any, mode: int, *args: Any, **kwargs: Any) -> None:
        if name == "c":
            msg = "refused"
            raise PermissionError(msg)
        _REAL_CHMOD(name, mode, *args, **kwargs)

    monkeypatch.setattr(os, "chmod", refuse_c)
    assert fsafe.remove_tree(locked_tree) is False
    # The pass carried on past c: a (mode 500) and a/b (mode 000) were
    # unlocked, so the retry removed them while c stays locked.
    assert not os.path.lexists(locked_tree / "a")
    assert os.path.lexists(locked_tree / "c")


@needs_safe_rmtree
def test_remove_tree_removes_an_ordinary_tree_without_chmod(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = tmp_path / "plain"
    (tree / "d").mkdir(parents=True)
    (tree / "d" / "f").write_text("x")
    calls: list[object] = []

    def record(*args: Any, **_kwargs: Any) -> None:
        calls.append(args)

    monkeypatch.setattr(os, "chmod", record)
    assert fsafe.remove_tree(tree) is True
    assert not os.path.lexists(tree)
    assert calls == []


@needs_safe_rmtree
@pytest.mark.parametrize("error", [ValueError, NotImplementedError, PermissionError])
def test_remove_tree_reports_a_walk_that_fails(
    locked_tree: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> Iterator[tuple[str, list[str], list[str], int]]:
        msg = "walk failed"
        raise error(msg)

    monkeypatch.setattr(os, "fwalk", broken)
    assert fsafe.remove_tree(locked_tree) is False
    assert os.path.lexists(locked_tree)


@needs_safe_rmtree
@needs_nofollow_chmod
def test_remove_tree_survives_a_failing_close(
    locked_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only the parent descriptor's close fails; rmtree closes its own too.
    # Each recorded fd fails once: after the close the OS reuses its number
    # for later descriptors, whose closes must succeed.
    parent_fds: list[int] = []
    failed: list[int] = []
    real_open, real_close = os.open, os.close

    def open_(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        fd = real_open(path, flags, *args, **kwargs)
        if path == locked_tree.parent:
            parent_fds.append(fd)
        return fd

    def close(fd: int) -> None:
        real_close(fd)
        if fd in parent_fds:
            parent_fds.remove(fd)
            failed.append(fd)
            msg = "close failed"
            raise OSError(msg)

    monkeypatch.setattr(os, "open", open_)
    monkeypatch.setattr(os, "close", close)
    assert fsafe.remove_tree(locked_tree) is True
    assert failed


def test_remove_tree_of_a_missing_path_is_true(tmp_path: Path) -> None:
    if not shutil.rmtree.avoids_symlink_attacks:
        pytest.skip("remove_tree returns False before looking on this platform")
    assert fsafe.remove_tree(tmp_path / "missing") is True


def _aged(path: Path, seconds: float) -> None:
    t = time.time() - seconds
    os.utime(path, (t, t), follow_symlinks=False)


@needs_safe_rmtree
def test_prune_dirs_removes_only_old_matching_real_dirs(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    old, young, other = root / "x-1", root / "x-2", root / "y-1"
    for d in (old, young, other):
        d.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    link = root / "x-3"
    link.symlink_to(target)
    for p in (old, other, link):
        _aged(p, 100)
    assert fsafe.prune_dirs(root, re.compile(r"^x-\d$"), 50, time.time()) == 1
    assert not old.exists()
    assert young.exists()
    assert other.exists()
    assert link.is_symlink()
    assert target.exists()


def test_prune_dirs_without_a_root_is_zero(tmp_path: Path) -> None:
    assert fsafe.prune_dirs(tmp_path / "missing", re.compile(r"^x$"), 0, time.time()) == 0


def test_prune_dirs_refuses_a_symlinked_root(tmp_path: Path) -> None:
    real = tmp_path / "real"
    victim = real / "x-1"
    victim.mkdir(parents=True)
    _aged(victim, 100)
    link = tmp_path / "link"
    link.symlink_to(real)
    assert fsafe.prune_dirs(link, re.compile(r"^x-\d$"), 50, time.time()) == 0
    assert victim.exists()


def test_prunable_cache_is_false_without_a_cache() -> None:
    assert fsafe.prunable_cache() is False


def test_prunable_cache_refuses_a_group_writable_cache() -> None:
    cache = fsafe.ensure_private_dir(fsafe.cache_root())
    cache.chmod(0o770)
    try:
        assert fsafe.prunable_cache() is False
    finally:
        _REAL_CHMOD(cache, 0o700)


class _VanishedEntry:
    """A scandir entry removed by a concurrent prune before it was inspected."""

    name = "x-0"
    path = "/nonexistent/x-0"

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:  # noqa: ARG002 - os.DirEntry's signature
        raise FileNotFoundError(self.path)


@contextlib.contextmanager
def _with_vanished(entries: Any) -> Iterator[list[Any]]:
    with entries as listed:
        yield [_VanishedEntry(), *listed]


@needs_safe_rmtree
def test_prune_dirs_continues_past_an_entry_that_vanished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    old = root / "x-1"
    old.mkdir(parents=True)
    _aged(old, 100)
    real_scandir = os.scandir

    def scandir(path: Any) -> Any:
        # Only the prune's own listing; rmtree's listings stay real.
        if path != root:
            return real_scandir(path)
        return _with_vanished(real_scandir(path))

    monkeypatch.setattr(os, "scandir", scandir)
    assert fsafe.prune_dirs(root, re.compile(r"^x-\d$"), 50, time.time()) == 1
    assert not old.exists()
