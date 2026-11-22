"""The leftover-process sweep's lsof matching and the termination waits' ps polls."""

# ruff: noqa: PTH118
# The os.path forms are deliberate: a symbolic link must never be followed by accident.
from __future__ import annotations

import os
import signal
import subprocess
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


@pytest.mark.parametrize("raw", [b"\x01", b"\x1b", b"\x1f", b"\xff"], ids=["01", "1b", "1f", "ff"])
def test_a_byte_lsof_prints_in_caret_form_has_no_name(raw: bytes) -> None:
    assert runner._lsof_name(os.fsdecode(b"/home/a" + raw + b"b")) is None


_UNAMBIGUOUS = sorted({0x08, 0x09, 0x0A, 0x0C, 0x0D} | set(range(0x20, 0xFF)))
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
def test_a_copy_under_a_caret_form_name_is_not_swept_but_is_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _copy_under(tmp_path, "a\x01b")
    procs = _Procs({999_831: "/anything"})
    procs.install(monkeypatch)
    workcopy.remove_copy(root.parent)
    assert procs.ps_calls == []
    assert procs.lsof_env is None
    assert procs.sent == []
    assert not root.exists()
