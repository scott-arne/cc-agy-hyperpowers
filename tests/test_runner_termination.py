"""The leftover-process sweep's lsof matching and the termination waits' ps polls."""

# ruff: noqa: PTH118
# The os.path forms are deliberate: a symbolic link must never be followed by accident.
from __future__ import annotations

import os
import signal
import subprocess
import time
from typing import TYPE_CHECKING, Any, Optional

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agy_hp import runner, workcopy
from conftest import needs_safe_rmtree

if TYPE_CHECKING:
    from pathlib import Path

_START = "Thu Nov 13 10:00:01 2026"


class _Procs:
    """Stand in for ``ps``, ``lsof`` and ``kill`` over pretend processes.

    :param printed: PID to the working directory as the stubbed lsof prints it.
    :param stubborn: PIDs that survive SIGTERM.
    """

    def __init__(self, printed: dict[int, str], stubborn: frozenset[int] = frozenset()) -> None:
        self.printed = printed
        self.stubborn = stubborn
        self.alive = set(printed)
        self.sent: list[tuple[int, int]] = []
        self.ps_calls: list[list[str]] = []
        self.lsof_env: Optional[dict[str, str]] = None

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(subprocess, "run", self.run)
        monkeypatch.setattr(runner, "_kill", self.kill)

    def run(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if argv[0] == "lsof":
            self.lsof_env = kwargs.get("env")
            out = "".join(f"p{pid}\nfcwd\nn{cwd}\n" for pid, cwd in self.printed.items())
            return subprocess.CompletedProcess(argv, 0, out, "")
        self.ps_calls.append(argv)
        if "-A" in argv:  # the sweep's snapshot
            out = "".join(f"{pid} {_START}\n" for pid in self.printed)
            return subprocess.CompletedProcess(argv, 0, out, "")
        pids = [int(p) for p in argv[-1].split(",")]
        if argv[2] == "pid=,stat=,lstart=":  # a batched liveness poll
            out = "".join(f"{p} S {_START}\n" for p in pids if p in self.alive)
        else:  # the per-PID re-read before a signal
            out = "".join(f"S {_START}\n" for p in pids if p in self.alive)
        return subprocess.CompletedProcess(argv, 0 if out else 1, out, "")

    def kill(self, pid: int, sig: int) -> None:
        self.sent.append((pid, sig))
        if sig == signal.SIGKILL or pid not in self.stubborn:
            self.alive.discard(pid)


def _copy_under(tmp_path: Path, name: str) -> Path:
    """Create ``<tmp_path>/<name>/run/workspace`` and return the workspace."""
    root = tmp_path / name / "run" / workcopy.WORKSPACE
    root.mkdir(parents=True)
    return root


def test_a_plain_path_is_printed_as_itself() -> None:
    path = "/Users/a b/.cache/agy-hp/runs/20261121T064643Z-a3cca48d/workspace"
    assert runner._lsof_name(path) == path


@pytest.mark.parametrize(
    ("char", "printed"),
    [
        ("\\", "\\\\"),
        ("\t", "\\t"),
        ("\n", "\\n"),
        ("\b", "\\b"),
        ("\f", "\\f"),
        ("\r", "\\r"),
        ("\x7f", "\\x7f"),
        ("é", "\\xc3\\xa9"),
    ],
    ids=["backslash", "tab", "newline", "backspace", "form-feed", "return", "del", "e-acute"],
)
def test_escaped_bytes_are_printed_as_lsof_prints_them(char: str, printed: str) -> None:
    assert runner._lsof_name(f"/home/a{char}b") == f"/home/a{printed}b"


@pytest.mark.parametrize(
    "raw", [b"\x01", b"\x1b", b"\x1f", b"\xff", b"^"], ids=["01", "1b", "1f", "ff", "caret"]
)
def test_a_byte_lsof_prints_in_caret_form_has_no_name(raw: bytes) -> None:
    assert runner._lsof_name(os.fsdecode(b"/home/a" + raw + b"b")) is None


_UNAMBIGUOUS = sorted({0x08, 0x09, 0x0A, 0x0C, 0x0D} | (set(range(0x20, 0xFF)) - {ord("^")}))
_names = st.lists(st.sampled_from(_UNAMBIGUOUS), min_size=1, max_size=16).map(bytes)


@given(_names, _names)
def test_two_paths_never_print_alike(a: bytes, b: bytes) -> None:
    printed_a = runner._lsof_name(os.fsdecode(a))
    printed_b = runner._lsof_name(os.fsdecode(b))
    assert printed_a is not None
    assert printed_b is not None
    assert (printed_a == printed_b) == (a == b)


@given(_names, _names)
def test_a_child_prints_under_its_parent(parent: bytes, child: bytes) -> None:
    printed_parent = runner._lsof_name(os.fsdecode(parent))
    printed_child = runner._lsof_name(os.fsdecode(parent + b"/" + child))
    assert printed_parent is not None
    assert printed_child is not None
    assert printed_child.startswith(printed_parent + "/")


def test_lsof_runs_in_the_c_locale(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LC_ALL", "en_US.UTF-8")
    procs = _Procs({})
    procs.install(monkeypatch)
    assert runner._cwds() == []
    assert procs.lsof_env is not None
    assert procs.lsof_env["LC_ALL"] == "C"
    assert procs.lsof_env["PATH"] == os.environ["PATH"]


def test_a_pid_field_that_is_not_ascii_digits_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    # Without the ASCII check int("²") raises, and the sweep's catch-all would
    # end the whole sweep instead of skipping one record.
    listing = "p²\nfcwd\nn/copy\np999701\nfcwd\nn/copy\n"
    monkeypatch.setattr(
        subprocess, "run", lambda argv, **_k: subprocess.CompletedProcess(argv, 0, listing, "")
    )
    assert runner._cwds() == [(999701, "/copy")]


def test_a_copy_under_an_escaped_name_is_swept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _copy_under(tmp_path, "a\\b\tcé")
    printed = os.path.realpath(tmp_path) + "/a\\\\b\\tc\\xc3\\xa9/run/workspace"
    procs = _Procs({999_801: printed + "/src", 999_802: printed})
    procs.install(monkeypatch)
    runner.terminate_processes_in(root)
    assert sorted(procs.sent) == [(999_801, signal.SIGTERM), (999_802, signal.SIGTERM)]


def test_the_unescaped_name_is_not_matched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _copy_under(tmp_path, "a\\b\tcé")
    raw = os.path.join(os.path.realpath(root.parent), root.name)
    procs = _Procs({999_811: raw})
    procs.install(monkeypatch)
    runner.terminate_processes_in(root)
    assert procs.sent == []


def test_a_directory_named_like_an_escape_is_not_the_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _copy_under(tmp_path, "a\tb")
    # The four characters a, backslash, t, b: lsof doubles the backslash.
    _copy_under(tmp_path, "a\\tb")
    base = os.path.realpath(tmp_path)
    procs = _Procs(
        {
            999_821: base + "/a\\tb/run/workspace",
            999_822: base + "/a\\\\tb/run/workspace",
        }
    )
    procs.install(monkeypatch)
    runner.terminate_processes_in(root)
    assert procs.sent == [(999_821, signal.SIGTERM)]


@needs_safe_rmtree
@pytest.mark.parametrize("name", ["a\x01b", "a^Ab"], ids=["control-byte", "literal-caret"])
def test_a_copy_under_a_caret_form_name_is_not_swept_but_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    root = _copy_under(tmp_path, name)
    procs = _Procs({999_831: "/anything"})
    procs.install(monkeypatch)
    workcopy.remove_copy(root.parent)
    assert procs.ps_calls == []
    assert procs.lsof_env is None
    assert procs.sent == []
    assert not root.exists()


_LATER = "Thu Nov 13 10:00:09 2026"
_POLLED = {101: _START, 102: _START, 103: _START, 104: _START}


def _fake_ps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> Path:
    """Put a ``ps`` that runs ``body`` first on PATH; return the file it logs its arguments to."""
    log = tmp_path / "ps.log"
    fake = tmp_path / "bin" / "ps"
    fake.parent.mkdir(parents=True)
    fake.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n{body}\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    return log


def _lines(*lines: str) -> str:
    return "printf '%s\\n' " + " ".join(f"'{line}'" for line in lines)


def test_one_ps_launch_answers_several_pids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = _lines(f"  101 S    {_START}", f"  102 Ss   {_LATER}", f"  103 Z    {_START}")
    log = _fake_ps(tmp_path, monkeypatch, body + f"; printf '  104 R+   {_START}\\n'")
    # 102 was reused, 103 is a zombie, 104 is alive.
    assert runner._alive_among(_POLLED) == {101, 104}
    assert log.read_text().splitlines() == ["-o pid=,stat=,lstart= -p 101,102,103,104"]


def test_a_pid_ps_does_not_list_is_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_ps(tmp_path, monkeypatch, _lines(f"  103 S    {_START}"))
    assert runner._alive_among(_POLLED) == {103}


def test_ps_finding_none_of_the_pids_means_all_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_ps(tmp_path, monkeypatch, "exit 1")
    assert runner._alive_among(_POLLED) == set()


@pytest.mark.parametrize(
    "body",
    [
        "exit 2",
        f"printf '  101 S    {_START}\\n'; exit 1",
        f"echo 'ps: Operation not permitted' >&2; printf '  101 S    {_START}\\n'",
        "kill -9 $$",
    ],
    ids=["exit-2", "exit-1-with-output", "stderr", "signalled"],
)
def test_a_failed_poll_keeps_every_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str
) -> None:
    _fake_ps(tmp_path, monkeypatch, body)
    assert runner._alive_among(_POLLED) == set(_POLLED)


def test_a_poll_whose_ps_cannot_start_keeps_every_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    assert runner._alive_among(_POLLED) == set(_POLLED)


def test_no_pids_need_no_ps(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a: Any, **_k: Any) -> None:
        msg = "ps must not run"
        raise AssertionError(msg)

    monkeypatch.setattr(subprocess, "run", refuse)
    assert runner._alive_among({}) == set()


def test_a_malformed_or_unknown_pid_line_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = _lines(f"  ² S    {_START}", f"  abc S    {_START}", f"  999 S    {_START}", "  102 S")
    _fake_ps(tmp_path, monkeypatch, body + f"; printf '  101 S    {_START}\\n'")
    assert runner._alive_among(_POLLED) == {101}


def test_real_ps_tells_a_live_pid_from_a_reaped_one() -> None:
    live = subprocess.Popen(["sleep", "30"])
    reaped = subprocess.Popen(["true"])
    reaped.wait()
    try:
        state = runner._proc_state(live.pid)
        assert state is not None
        assert runner._alive_among({live.pid: state[1], reaped.pid: state[1]}) == {live.pid}
    finally:
        live.kill()
        live.wait()


class _Agy:
    """Stands in for agy's ``Popen``: ``terminate_tree`` uses only ``pid`` and ``wait``."""

    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.waited = False

    def wait(self) -> int:
        self.waited = True
        return 0


def _polls(procs: _Procs) -> list[list[str]]:
    """The ``ps`` launches after the snapshot: re-reads and liveness polls."""
    return [argv for argv in procs.ps_calls if "-A" not in argv]


def _terminate_tree(monkeypatch: pytest.MonkeyPatch, pid: int) -> _Agy:
    groups: list[tuple[int, int]] = []
    monkeypatch.setattr(runner, "_snapshot_tree", lambda root: {root: _START})
    monkeypatch.setattr(runner, "_killpg", lambda pgid, sig: groups.append((pgid, sig)))
    agy = _Agy(pid)
    runner.terminate_tree(agy)  # type: ignore[arg-type]
    assert groups == [(pid, signal.SIGTERM), (pid, signal.SIGKILL)]
    assert agy.waited
    return agy


def test_the_sweep_costs_two_ps_launches_for_a_process_that_exits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _copy_under(tmp_path, "home")
    procs = _Procs({999_901: os.path.join(os.path.realpath(root.parent), root.name)})
    procs.install(monkeypatch)
    runner.terminate_processes_in(root)
    assert procs.sent == [(999_901, signal.SIGTERM)]
    assert len(_polls(procs)) == 2


def test_terminate_tree_costs_two_ps_launches_for_a_process_that_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    procs = _Procs({999_911: "/"})
    procs.install(monkeypatch)
    _terminate_tree(monkeypatch, 999_911)
    assert procs.sent == [(999_911, signal.SIGTERM)]
    assert len(_polls(procs)) == 2


def test_a_process_that_ignores_sigterm_is_killed_by_the_sweep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runner, "TERM_GRACE_S", 0.3)
    root = _copy_under(tmp_path, "home")
    printed = os.path.join(os.path.realpath(root.parent), root.name)
    procs = _Procs({999_921: printed}, stubborn=frozenset({999_921}))
    procs.install(monkeypatch)
    runner.terminate_processes_in(root)
    assert procs.sent == [(999_921, signal.SIGTERM), (999_921, signal.SIGKILL)]


def test_a_process_that_ignores_sigterm_is_killed_by_terminate_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner, "TERM_GRACE_S", 0.3)
    procs = _Procs({999_931: "/"}, stubborn=frozenset({999_931}))
    procs.install(monkeypatch)
    _terminate_tree(monkeypatch, 999_931)
    assert procs.sent == [(999_931, signal.SIGTERM), (999_931, signal.SIGKILL)]


@pytest.mark.parametrize("stubborn", [True, False], ids=["still-alive", "gone-by-sigkill"])
@pytest.mark.parametrize("wait", ["sweep", "terminate_tree"])
def test_a_failing_poll_waits_out_the_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wait: str, stubborn: bool
) -> None:
    monkeypatch.setattr(runner, "TERM_GRACE_S", 0.5)
    pid = 999_941
    root = _copy_under(tmp_path, "home")
    printed = os.path.join(os.path.realpath(root.parent), root.name)
    procs = _Procs({pid: printed}, stubborn=frozenset({pid}) if stubborn else frozenset())
    procs.install(monkeypatch)
    polls: list[float] = []

    def failing_poll(pids: Any) -> set[int]:
        polls.append(time.monotonic())
        return set(pids)

    monkeypatch.setattr(runner, "_alive_among", failing_poll)
    started = time.monotonic()
    if wait == "sweep":
        runner.terminate_processes_in(root)
    else:
        _terminate_tree(monkeypatch, pid)
    assert len(polls) > 1
    assert polls[-1] - started >= 0.3
    # The re-read before SIGKILL still decides: a process gone by then is spared.
    expected = [(pid, signal.SIGTERM)] + ([(pid, signal.SIGKILL)] if stubborn else [])
    assert procs.sent == expected
