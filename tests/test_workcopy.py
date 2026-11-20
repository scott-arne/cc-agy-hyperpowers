# ruff: noqa: PTH114, PTH115, PTH118
# The os.path forms are deliberate: a symbolic link must never be followed by accident.
from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agy_hp import guards, workcopy
from agy_hp.claude_rules import Rule


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    (r / "a.txt").write_text("one\n")
    (r / "src").mkdir()
    (r / "src" / "m.py").write_text("x = 1\n")
    _git(r, "add", ".")
    _git(r, "commit", "-q", "-m", "init")
    return r


@pytest.fixture
def run_dir(tmp_path: Path) -> Path:
    d = tmp_path / "run"
    d.mkdir(mode=0o700)
    return d


def _listing(root: Path) -> set[str]:
    """Files and links under ``root``, relative, without following links."""
    out: set[str] = set()
    for dirpath, dirnames, filenames in os.walk(root):
        links = [d for d in dirnames if os.path.islink(os.path.join(dirpath, d))]
        for name in (*filenames, *links):
            out.add(os.path.normpath(os.path.relpath(os.path.join(dirpath, name), root)))
    return out


def _patterns(repo: Path, *rules: str) -> list[str]:
    source = repo / ".claude" / "settings.json"
    got = guards.read_patterns(
        [Rule(r, "deny", source) for r in rules], project_root=repo, home=repo.parent / "home"
    )
    assert got is not None
    return got


def test_copies_the_working_tree_without_git_or_ignored_files(repo: Path, run_dir: Path) -> None:
    (repo / "a.txt").write_text("edited\n")
    (repo / ".gitignore").write_text("ignored.txt\n")
    (repo / "ignored.txt").write_text("i\n")
    (repo / "new.txt").write_text("n\n")
    made = workcopy.make_copy(repo, run_dir, [])
    assert made.root == run_dir / "workspace"
    assert _listing(made.root) == {".gitignore", "a.txt", "new.txt", "src/m.py"}
    assert (made.root / "a.txt").read_text() == "edited\n"
    assert made.restricted == ()
    assert made.tmpdir == made.root / ".agy-hp-tmp"
    for d in (made.root, made.tmpdir, made.root / "src"):
        assert stat.S_IMODE(d.stat().st_mode) == 0o700


def test_skips_deleted_files_submodules_fifos_and_escaping_links(
    repo: Path, run_dir: Path, tmp_path: Path
) -> None:
    (repo / "gone.txt").write_text("g\n")
    (repo / "pipe").write_text("p\n")
    sub = repo / "sub"
    sub.mkdir()
    _git(sub, "init", "-q", "-b", "main")
    _git(sub, "config", "user.email", "t@example.invalid")
    _git(sub, "config", "user.name", "t")
    (sub / "s.txt").write_text("s\n")
    _git(sub, "add", "s.txt")
    _git(sub, "commit", "-q", "-m", "s")
    _git(repo, "-c", "advice.addEmbeddedRepo=false", "add", "gone.txt", "pipe", "sub")
    _git(repo, "commit", "-q", "-m", "more")
    (repo / "gone.txt").unlink()
    (repo / "pipe").unlink()
    os.mkfifo(repo / "pipe")
    secret = tmp_path / "secret.txt"
    secret.write_text("s\n")
    (repo / "abs-link").symlink_to(secret)
    (repo / "up-link").symlink_to(os.path.relpath(secret, repo))
    (repo / "in-link").symlink_to("src/m.py")
    made = workcopy.make_copy(repo, run_dir, [])
    assert _listing(made.root) == {"a.txt", "src/m.py", "in-link"}
    assert os.readlink(made.root / "in-link") == "src/m.py"


def test_a_tracked_directory_replaced_by_an_outside_link_contributes_nothing(
    repo: Path, run_dir: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "m.py").write_text("stolen\n")
    (repo / "src" / "m.py").unlink()
    (repo / "src").rmdir()
    (repo / "src").symlink_to(os.path.relpath(outside, repo))
    made = workcopy.make_copy(repo, run_dir, [])
    assert _listing(made.root) == {"a.txt"}


def test_links_that_leave_the_copy_are_removed(repo: Path, run_dir: Path) -> None:
    # Each link resolves inside the repository, but re-enters it by the
    # repository's directory name, which the copy does not have.
    (repo / "here").symlink_to(".")
    (repo / "back").symlink_to(f"here/../{repo.name}/a.txt")
    (repo / "sub").mkdir()
    (repo / "sub" / "up").symlink_to(f"../../{repo.name}/a.txt")
    made = workcopy.make_copy(repo, run_dir, [])
    assert _listing(made.root) == {"a.txt", "src/m.py", "here"}
    assert os.readlink(made.root / "here") == "."
    assert made.restricted == ()


def test_read_rules_keep_files_out_and_name_them(repo: Path, run_dir: Path) -> None:
    (repo / ".env").write_text("SECRET=1\n")
    (repo / "keys").mkdir()
    (repo / "keys" / "k.pem").write_text("k\n")
    (repo / "env-link").symlink_to(".env")
    made = workcopy.make_copy(repo, run_dir, _patterns(repo, "Read(.env)", "Read(keys/**)"))
    assert _listing(made.root) == {"a.txt", "src/m.py"}
    assert sorted(r["rule"] for r in made.restricted) == [".env", "env-link", "keys/k.pem"]
    assert {r["category"] for r in made.restricted} == {"copy"}


def test_restricted_lists_the_first_hundred(repo: Path, run_dir: Path) -> None:
    deny = repo / "deny"
    deny.mkdir()
    for n in range(150):
        (deny / f"f{n:03}.txt").write_text("d\n")
    made = workcopy.make_copy(repo, run_dir, _patterns(repo, "Read(deny/**)"))
    assert len(made.restricted) == 101
    assert made.restricted[-1] == {"category": "copy", "rule": "50 more files"}
    assert {r["category"] for r in made.restricted} == {"copy"}


def test_unusable_read_rules_block_the_copy(repo: Path, run_dir: Path) -> None:
    with pytest.raises(guards.Blocked) as info:
        workcopy.make_copy(repo, run_dir, None)
    assert info.value.reason == guards.READ_RULES_UNUSABLE
    assert not (run_dir / "workspace").exists()


def test_every_file_denied_is_a_usage_error(repo: Path, run_dir: Path) -> None:
    with pytest.raises(workcopy.CopyError) as info:
        workcopy.make_copy(repo, run_dir, _patterns(repo, "Read(a.txt)", "Read(src/**)"))
    assert (info.value.status, info.value.reason) == (
        "usage-error",
        "Claude Read rules deny every file in the project",
    )


def test_the_entry_cap_counts_links_and_fails_before_copying(
    repo: Path, run_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "in-link").symlink_to("a.txt")
    monkeypatch.setattr(workcopy, "ENTRY_CAP", 2)
    with pytest.raises(workcopy.CopyError) as info:
        workcopy.make_copy(repo, run_dir, [])
    assert (info.value.status, info.value.reason) == (
        "usage-error",
        "the working tree has 3 files; the commands profile copies at most 2",
    )
    assert not (run_dir / "workspace").exists()


def test_the_byte_cap_fails_before_copying(
    repo: Path, run_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workcopy, "BYTE_CAP", 5)
    with pytest.raises(workcopy.CopyError) as info:
        workcopy.make_copy(repo, run_dir, [])
    assert info.value.status == "usage-error"
    assert info.value.reason.startswith("the working tree has 1 MiB; ")
    assert not (run_dir / "workspace").exists()


def test_the_byte_cap_reason_at_the_default_cap() -> None:
    assert workcopy._too_large("300").reason == (
        "the working tree has 300 MiB; the commands profile copies at most 256 MiB"
    )


def test_a_file_that_grows_past_the_budget_fails(
    repo: Path, run_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workcopy, "BYTE_CAP", 64)
    real = guards.open_checked

    def grow(path: str, *args: Any, **kwargs: Any) -> bytes:
        Path(path).write_text("z" * 100)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(guards, "open_checked", grow)
    with pytest.raises(workcopy.CopyError) as info:
        workcopy.make_copy(repo, run_dir, [])
    assert info.value.status == "usage-error"
    assert info.value.reason.startswith("the working tree has more than ")


def test_execute_bits_map_to_0700(repo: Path, run_dir: Path) -> None:
    (repo / "run.sh").write_text("#!/bin/sh\n")
    (repo / "run.sh").chmod(0o755)
    made = workcopy.make_copy(repo, run_dir, [])
    assert stat.S_IMODE((made.root / "run.sh").stat().st_mode) == 0o700
    assert stat.S_IMODE((made.root / "a.txt").stat().st_mode) == 0o600


def test_a_race_is_an_error(repo: Path, run_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def raced(path: str, *_a: Any, **_k: Any) -> bytes:
        raise guards.ReadRaced(path)

    monkeypatch.setattr(guards, "open_checked", raced)
    with pytest.raises(workcopy.CopyError) as info:
        workcopy.make_copy(repo, run_dir, [])
    assert info.value.status == "error"
    assert info.value.reason in {
        f"a file changed while the copy was made: {p}; try again" for p in ("a.txt", "src/m.py")
    }


def test_an_agy_hp_tmp_entry_is_a_usage_error(repo: Path, run_dir: Path) -> None:
    (repo / ".agy-hp-tmp").write_text("x\n")
    with pytest.raises(workcopy.CopyError) as info:
        workcopy.make_copy(repo, run_dir, [])
    assert (info.value.status, info.value.reason) == (
        "usage-error",
        "the project has an entry named .agy-hp-tmp, which the commands profile needs",
    )


def test_a_case_variant_of_the_reserved_name_is_a_usage_error(repo: Path, run_dir: Path) -> None:
    # On a case-insensitive file system the variant would collide with the
    # temporary directory; refuse it everywhere so behavior does not differ.
    (repo / ".AGY-HP-TMP").write_text("x\n")
    with pytest.raises(workcopy.CopyError) as info:
        workcopy.make_copy(repo, run_dir, [])
    assert (info.value.status, info.value.reason) == (
        "usage-error",
        "the project has an entry named .agy-hp-tmp, which the commands profile needs",
    )
    assert not (run_dir / workcopy.WORKSPACE).exists()


def test_remove_copy(repo: Path, run_dir: Path) -> None:
    made = workcopy.make_copy(repo, run_dir, [])
    workcopy.remove_copy(run_dir)
    assert not made.root.exists()
    # A missing copy is not an error.
    workcopy.remove_copy(run_dir)


def test_a_link_replaced_before_it_is_read_is_an_error(
    repo: Path, run_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "ln").symlink_to("a.txt")
    real = os.readlink
    calls: list[str] = []

    def vanish(path: Any, *args: Any, **kwargs: Any) -> str:
        if str(path).endswith("/ln") and not calls:
            calls.append(str(path))
            raise FileNotFoundError(path)
        return str(real(path, *args, **kwargs))

    monkeypatch.setattr(os, "readlink", vanish)
    with pytest.raises(workcopy.CopyError) as info:
        workcopy.make_copy(repo, run_dir, [])
    assert (info.value.status, info.value.reason) == (
        "error",
        "a file changed while the copy was made: ln; try again",
    )


def test_links_after_a_grown_file_cannot_pass_the_byte_cap(
    repo: Path, run_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workcopy, "BYTE_CAP", 64)
    (repo / "zlink").symlink_to("./" * 15 + "a.txt")
    # Tracked, so git lists it after the regular files it must not outgrow.
    _git(repo, "add", "zlink")
    _git(repo, "commit", "-q", "-m", "link")
    real = guards.open_checked

    def grow(path: str, *args: Any, **kwargs: Any) -> bytes:
        if path.endswith("a.txt"):
            Path(path).write_text("z" * 40)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(guards, "open_checked", grow)
    with pytest.raises(workcopy.CopyError) as info:
        workcopy.make_copy(repo, run_dir, [])
    assert info.value.status == "usage-error"
    assert info.value.reason.startswith("the working tree has more than ")


def test_a_deleted_tracked_agy_hp_tmp_does_not_block_the_copy(repo: Path, run_dir: Path) -> None:
    (repo / ".agy-hp-tmp").write_text("x\n")
    _git(repo, "add", ".agy-hp-tmp")
    _git(repo, "commit", "-q", "-m", "tmp")
    (repo / ".agy-hp-tmp").unlink()
    made = workcopy.make_copy(repo, run_dir, [])
    assert made.tmpdir.is_dir()


def test_an_agy_hp_tmp_entry_refuses_whatever_the_read_rules_say(repo: Path, run_dir: Path) -> None:
    (repo / ".agy-hp-tmp").write_text("x\n")
    with pytest.raises(workcopy.CopyError) as info:
        workcopy.make_copy(repo, run_dir, _patterns(repo, "Read(./.agy-hp-tmp)"))
    assert info.value.status == "usage-error"
    assert not (run_dir / "workspace").exists()


def test_an_agy_hp_tmp_that_reappears_after_the_name_check_is_a_usage_error(
    repo: Path, run_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / ".agy-hp-tmp").write_text("x\n")
    _git(repo, "add", ".agy-hp-tmp")
    _git(repo, "commit", "-q", "-m", "tmp")
    (repo / ".agy-hp-tmp").unlink()
    real = workcopy._exists

    def recreate_after_check(real_root: str, rel: str) -> bool:
        found = real(real_root, rel)
        if rel == ".agy-hp-tmp":
            (repo / ".agy-hp-tmp").write_text("x\n")
        return found

    monkeypatch.setattr(workcopy, "_exists", recreate_after_check)
    with pytest.raises(workcopy.CopyError) as info:
        workcopy.make_copy(repo, run_dir, [])
    assert (info.value.status, info.value.reason) == (
        "usage-error",
        "the project has an entry named .agy-hp-tmp, which the commands profile needs",
    )
    assert not (run_dir / "workspace").exists()


_AS_ROOT = os.geteuid() == 0


@pytest.mark.skipif(_AS_ROOT, reason="root reads files whatever their mode")
def test_a_file_the_copy_cannot_read_is_an_error(repo: Path, run_dir: Path) -> None:
    (repo / "a.txt").chmod(0)
    try:
        with pytest.raises(workcopy.CopyError) as info:
            workcopy.make_copy(repo, run_dir, [])
    finally:
        (repo / "a.txt").chmod(0o644)
    assert (info.value.status, info.value.reason) == (
        "error",
        "cannot read a.txt: Permission denied",
    )


def test_an_os_error_without_strerror_is_named_by_its_text(
    repo: Path, run_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = guards.open_checked

    def fail(path: str, *args: Any, **kwargs: Any) -> bytes:
        if path.endswith("/a.txt"):
            # An OSError built from a message alone has no strerror.
            msg = "device went away"
            raise OSError(msg)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(guards, "open_checked", fail)
    with pytest.raises(workcopy.CopyError) as info:
        workcopy.make_copy(repo, run_dir, [])
    assert (info.value.status, info.value.reason) == (
        "error",
        "cannot read a.txt: device went away",
    )


@pytest.mark.skipif(_AS_ROOT, reason="root searches directories whatever their mode")
def test_a_file_under_an_unsearchable_directory_fails_before_copying(
    repo: Path, run_dir: Path
) -> None:
    (repo / "src").chmod(0)
    try:
        with pytest.raises(workcopy.CopyError) as info:
            workcopy.make_copy(repo, run_dir, [])
    finally:
        (repo / "src").chmod(0o755)
    assert (info.value.status, info.value.reason) == (
        "error",
        "cannot read src/m.py: Permission denied",
    )
    assert not (run_dir / "workspace").exists()


@pytest.mark.skipif(_AS_ROOT, reason="root searches directories whatever their mode")
def test_an_unsearchable_agy_hp_tmp_directory_fails_before_copying(
    repo: Path, run_dir: Path
) -> None:
    tmp = repo / ".agy-hp-tmp"
    tmp.mkdir()
    (tmp / "x").write_text("x\n")
    _git(repo, "add", ".agy-hp-tmp")
    _git(repo, "commit", "-q", "-m", "tmp")
    tmp.chmod(0)
    try:
        with pytest.raises(workcopy.CopyError) as info:
            workcopy.make_copy(repo, run_dir, [])
    finally:
        tmp.chmod(0o755)
    assert (info.value.status, info.value.reason) == (
        "error",
        "cannot read .agy-hp-tmp/x: Permission denied",
    )
    assert not (run_dir / "workspace").exists()
