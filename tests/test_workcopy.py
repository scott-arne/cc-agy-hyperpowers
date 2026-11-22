# ruff: noqa: PTH114, PTH115, PTH118
# The os.path forms are deliberate: a symbolic link must never be followed by accident.
from __future__ import annotations

import contextlib
import os
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path
from typing import Any, Optional, Union

import pytest

from agy_hp import guards, runner, workcopy
from agy_hp.claude_rules import Rule
from conftest import needs_nofollow_chmod, needs_safe_rmtree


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


_START = "Thu Nov 13 10:00:01 2026"
_LATER = "Thu Nov 13 10:00:09 2026"


def _orphan_sleep(cwd: Path) -> int:
    """Start ``sleep 300`` in ``cwd`` from a shell that exits at once; return its PID.

    The shell's exit leaves the sleep outside any process tree the test
    owns, as a command's backgrounded process is after its shell exits.
    """
    out = subprocess.run(
        ["sh", "-c", "sleep 300 >/dev/null 2>&1 & echo $!"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    return int(out.stdout.strip())


def _kill_quietly(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, signal.SIGKILL)


def _gone_within(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def _fake_queries(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ps: Union[str, BaseException],
    lsof: Union[str, BaseException],
    ps_code: int = 0,
    lsof_code: int = 0,
) -> list[str]:
    """Answer the sweep's ``ps`` and ``lsof`` queries; return the commands asked for.

    A liveness poll (``ps ... -p <PIDs>``) is recorded as ``ps -p`` and answered
    the way ``ps`` reports that none of the PIDs exists.
    """
    asked: list[str] = []
    answers = {"ps": (ps, ps_code), "lsof": (lsof, lsof_code), "ps -p": ("", 1)}

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        query = "ps -p" if argv[0] == "ps" and "-p" in argv else argv[0]
        asked.append(query)
        answer, code = answers[query]
        if isinstance(answer, BaseException):
            raise answer
        return subprocess.CompletedProcess(argv, code, answer, "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    return asked


@pytest.mark.skipif(shutil.which("lsof") is None, reason="the sweep needs lsof")
def test_remove_copy_terminates_a_process_left_in_the_copy(repo: Path, run_dir: Path) -> None:
    made = workcopy.make_copy(repo, run_dir, [])
    pid = _orphan_sleep(made.root / "src")
    try:
        workcopy.remove_copy(run_dir)
        assert not made.root.exists()
        assert _gone_within(pid, 10.0)
    finally:
        _kill_quietly(pid)


@needs_safe_rmtree
@pytest.mark.skipif(shutil.which("lsof") is None, reason="the sweep needs lsof")
def test_remove_copy_terminates_a_process_in_a_copy_under_an_escaped_name(
    repo: Path, tmp_path: Path
) -> None:
    # Real lsof prints this parent's name escaped; the sweep must match that form.
    run_dir = tmp_path / "a\\b\tcé" / "run"
    run_dir.mkdir(parents=True, mode=0o700)
    made = workcopy.make_copy(repo, run_dir, [])
    pid = _orphan_sleep(made.root / "src")
    try:
        workcopy.remove_copy(run_dir)
        assert not made.root.exists()
        assert _gone_within(pid, 10.0)
    finally:
        _kill_quietly(pid)


def test_remove_copy_spares_a_process_in_a_sibling_directory(repo: Path, run_dir: Path) -> None:
    sibling = run_dir / "workspace-x"
    sibling.mkdir()
    pid = _orphan_sleep(sibling)
    try:
        made = workcopy.make_copy(repo, run_dir, [])
        workcopy.remove_copy(run_dir)
        assert not made.root.exists()
        state = runner._proc_state(pid)
        assert state is not None
        assert not state[0].startswith("Z")
    finally:
        _kill_quietly(pid)


def test_a_pid_whose_start_time_changed_is_not_signalled(
    repo: Path, run_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = workcopy.make_copy(repo, run_dir, [])
    real = os.path.realpath(made.root)
    pid = 999_001
    asked = _fake_queries(monkeypatch, ps=f"{pid} {_START}\n", lsof=f"p{pid}\nfcwd\nn{real}\n")
    # The PID now belongs to a process started after the snapshot.
    monkeypatch.setattr(runner, "_proc_state", lambda _pid, *_a, **_k: ("S", _LATER))
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(runner, "_kill", lambda p, s: sent.append((p, s)))
    workcopy.remove_copy(run_dir)
    assert asked == ["ps", "lsof", "ps -p"]
    assert sent == []
    assert not made.root.exists()


def test_the_sweep_signals_only_recorded_processes_in_the_copy(
    repo: Path, run_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = workcopy.make_copy(repo, run_dir, [])
    real = os.path.realpath(made.root)
    inside, sibling, at_root, unrecorded = 999_101, 999_102, 999_103, 999_104
    own = os.getpid()
    snapshot = "".join(f"{p:>6} {_START}\n" for p in (inside, sibling, at_root, own))
    cwds = (
        (inside, f"{real}/sub"),
        (sibling, f"{real}-x"),
        (at_root, real),
        (own, real),
        (unrecorded, real),
    )
    listing = "".join(f"p{p}\nfcwd\nn{cwd}\n" for p, cwd in cwds)
    # lsof exits 1 when part of its selection matched nothing; its output still counts.
    _fake_queries(monkeypatch, ps=snapshot, lsof=listing, lsof_code=1)
    killed: set[int] = set()
    sent: list[tuple[int, int]] = []

    def proc_state(pid: int, *_a: Any, **_k: Any) -> Optional[tuple[str, str]]:
        return None if pid in killed else ("S", _START)

    def kill(pid: int, sig: int) -> None:
        sent.append((pid, sig))
        killed.add(pid)

    monkeypatch.setattr(runner, "_proc_state", proc_state)
    monkeypatch.setattr(runner, "_kill", kill)
    workcopy.remove_copy(run_dir)
    assert sorted(sent) == [(inside, signal.SIGTERM), (at_root, signal.SIGTERM)]
    assert not made.root.exists()


def test_the_sweep_does_not_follow_a_copy_replaced_by_a_link(
    run_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A process left in the copy could swap the copy for a link after
    # remove_copy's lstat; the sweep is called directly because that window
    # cannot be hit on purpose through remove_copy.
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    link = run_dir / workcopy.WORKSPACE
    link.symlink_to(elsewhere)
    pid = 999_301
    target = os.path.realpath(elsewhere)
    _fake_queries(monkeypatch, ps=f"{pid} {_START}\n", lsof=f"p{pid}\nfcwd\nn{target}\n")
    monkeypatch.setattr(runner, "_proc_state", lambda _pid, *_a, **_k: ("S", _START))
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(runner, "_kill", lambda p, s: sent.append((p, s)))
    runner.terminate_processes_in(link)
    assert sent == []


def test_a_directory_name_with_unicode_separators_cannot_forge_a_record(
    repo: Path, run_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    made = workcopy.make_copy(repo, run_dir, [])
    real = os.path.realpath(made.root)
    forger, victim = 999_401, 999_402
    snapshot = "".join(f"{p:>6} {_START}\n" for p in (forger, victim))
    # lsof prints U+2028 raw, so this one name reads as three records to splitlines().
    forged = f"{real}/z\u2028p{victim}\u2028n{real}"
    listing = f"p{forger}\nfcwd\nn{forged}\np{victim}\nfcwd\nn/somewhere/else\n"
    _fake_queries(monkeypatch, ps=snapshot, lsof=listing)
    killed: set[int] = set()
    sent: list[tuple[int, int]] = []

    def proc_state(pid: int, *_a: Any, **_k: Any) -> Optional[tuple[str, str]]:
        return None if pid in killed else ("S", _START)

    def kill(pid: int, sig: int) -> None:
        sent.append((pid, sig))
        killed.add(pid)

    monkeypatch.setattr(runner, "_proc_state", proc_state)
    monkeypatch.setattr(runner, "_kill", kill)
    workcopy.remove_copy(run_dir)
    assert sent == [(forger, signal.SIGTERM)]
    assert not made.root.exists()


@pytest.mark.parametrize(
    "listing",
    [
        "p²\nfcwd\nn{real}\n",
        "p999501\nfcwd\nn{real}/z\u2028p²\u2028n{real}\n",
    ],
    ids=["superscript-pid", "superscript-pid-in-a-name"],
)
def test_a_malformed_pid_record_still_lets_the_copy_be_removed(
    repo: Path, run_dir: Path, monkeypatch: pytest.MonkeyPatch, listing: str
) -> None:
    made = workcopy.make_copy(repo, run_dir, [])
    real = os.path.realpath(made.root)
    _fake_queries(monkeypatch, ps=f"999501 {_START}\n", lsof=listing.format(real=real))
    monkeypatch.setattr(runner, "_proc_state", lambda _pid, *_a, **_k: None)
    monkeypatch.setattr(runner, "_kill", lambda _p, _s: None)
    workcopy.remove_copy(run_dir)
    assert not made.root.exists()


@pytest.mark.parametrize("helper", ["_started_at", "_cwds"])
def test_an_unexpected_error_in_the_sweep_still_lets_the_copy_be_removed(
    repo: Path, run_dir: Path, monkeypatch: pytest.MonkeyPatch, helper: str
) -> None:
    made = workcopy.make_copy(repo, run_dir, [])
    _fake_queries(monkeypatch, ps=f"999601 {_START}\n", lsof="")

    def boom() -> None:
        msg = "unexpected"
        raise ValueError(msg)

    monkeypatch.setattr(runner, helper, boom)
    workcopy.remove_copy(run_dir)
    assert not made.root.exists()


@pytest.mark.parametrize(
    ("ps", "ps_code", "lsof", "asked"),
    [
        (FileNotFoundError("ps"), 0, "", ["ps"]),
        (subprocess.TimeoutExpired(["ps"], 10.0), 0, "", ["ps"]),
        ("", 1, "", ["ps"]),
        (f"999201 {_START}\n", 0, FileNotFoundError("lsof"), ["ps", "lsof"]),
        (f"999201 {_START}\n", 0, subprocess.TimeoutExpired(["lsof"], 10.0), ["ps", "lsof"]),
    ],
    ids=["ps-missing", "ps-timeout", "ps-fails", "lsof-missing", "lsof-timeout"],
)
def test_a_query_that_cannot_run_still_lets_the_copy_be_removed(  # noqa: PLR0913, PLR0917 - fixtures and parameters
    repo: Path,
    run_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    ps: Union[str, BaseException],
    ps_code: int,
    lsof: Union[str, BaseException],
    asked: list[str],
) -> None:
    made = workcopy.make_copy(repo, run_dir, [])
    seen = _fake_queries(monkeypatch, ps=ps, ps_code=ps_code, lsof=lsof)
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(runner, "_kill", lambda p, s: sent.append((p, s)))
    workcopy.remove_copy(run_dir)
    assert seen == asked
    assert sent == []
    assert not made.root.exists()


def test_remove_copy_without_a_copy_runs_no_sweep(
    run_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    swept: list[Path] = []
    monkeypatch.setattr(runner, "terminate_processes_in", swept.append)
    workcopy.remove_copy(run_dir)
    (run_dir / workcopy.WORKSPACE).write_text("not a directory\n")
    workcopy.remove_copy(run_dir)
    assert swept == []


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


@needs_safe_rmtree
@needs_nofollow_chmod
def test_remove_copy_removes_a_directory_a_command_locked(repo: Path, run_dir: Path) -> None:
    made = workcopy.make_copy(repo, run_dir, [])
    locked = made.root / "d"
    (locked / "e").mkdir(parents=True)
    locked.chmod(0)
    try:
        workcopy.remove_copy(run_dir)
        assert not made.root.exists()
    finally:
        with contextlib.suppress(FileNotFoundError):
            locked.chmod(0o700)
