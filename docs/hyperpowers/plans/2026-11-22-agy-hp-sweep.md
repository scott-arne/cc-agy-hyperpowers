# agy-hp sweep Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use hyperpowers:subagent-driven-development (recommended) or hyperpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. A correction added during execution that alters one of the spec's decisions names it: `Correction (<date>), decision <N> (<title>):`.

**Spec:** `docs/hyperpowers/specs/2026-11-22-agy-hp-sweep-design.md`

**Goal:** Make the leftover-process sweep match a copy path that lsof prints escaped, poll liveness with one `ps` launch per 0.1 s slice in the sweep and in `terminate_tree`, and land the 0.5.3 tidying.

**Architecture:** `runner._lsof_name` encodes the copy's path the way lsof prints names under `LC_ALL=C`, `runner._cwds` runs lsof under that locale, and `terminate_processes_in` compares lsof's `n` fields with the encoding (skipping the sweep when the path holds a byte lsof prints in caret form). `runner._alive_among` answers liveness for many PIDs with one `ps -o pid=,stat=,lstart= -p <list>`; `runner._wait_for_exit` uses it for the 5 s wait in both termination paths, and `_alive` goes away. The tidying moves one constant, one Markdown bullet, adds one test assertion, and rewords the v1 and commands specs.

**Tech Stack:** Python 3.9+ standard library (`os.fsencode`, `subprocess`); pytest, Hypothesis, ruff, mypy for development.

## Global Constraints

- Python 3.9+ standard library only at runtime behind the `bin/agy-hp` shim.
- Dev tooling: pytest, Hypothesis, ruff with `ruff format` (`select = ["ALL"]`, line length 100), `mypy --strict` over `lib/` and `tests/`, shellcheck. Test functions carry type annotations (mypy strict covers `tests/`).
- reST docstrings; no secrets in the repository; never `--dangerously-skip-permissions` or caller-supplied agy flags.
- agy-hp never edits Claude Code settings files. Supported platforms stay macOS and Linux.
- Before each commit: `git diff --cached | python3 ~/.claude/scripts/realval-scan.py` must print `hits: 0`. Commit messages carry no `Co-Authored-By` or other attribution lines.
- Run tests outside the Bash sandbox with `.venv/bin/pytest` from the repository root (the sandbox hides other processes from `ps` and `lsof`). Known load flakes: `ps` timeouts in `tests/test_jobs.py` and a background-launch timeout in `test_background_cancel_leaves_no_agy`; re-run a failure alone before treating it as real.
- Lint and types: `ruff check .`, `ruff format --check .`, and `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp tests`, all from the repository root.
- **Merge-expected files:** none

## Grounding

- Docstring layout, `ps` invocation and the absent-PID shape (exit 1 with empty stdout and stderr): `plugins/agy-hp/lib/agy_hp/runner.py:473-504` (`_proc_state`).
- The fixed `ps` environment: `plugins/agy-hp/lib/agy_hp/runner.py:460-466` (`_ps_env`); decision `docs/hyperpowers/decisions/2026-11-16-a-fixed-environment-for-ps.md`.
- A failed `ps` counts as running: `docs/hyperpowers/decisions/2026-11-16-a-failed-ps-means-running.md`.
- Parsing `ps` lines with `split(None, n)`, an ASCII-digit check and `# noqa: PLR2004` on the length test: `plugins/agy-hp/lib/agy_hp/runner.py:525-551` (`_snapshot_tree`).
- The lsof listing being changed: `plugins/agy-hp/lib/agy_hp/runner.py:628-656` (`_cwds`).
- The sweep being changed: `plugins/agy-hp/lib/agy_hp/runner.py:659-716` (`terminate_processes_in`).
- The v1 termination being changed: `plugins/agy-hp/lib/agy_hp/runner.py:554-602` (`_alive`, `_signal_pid`, `_signal_group`, `terminate_tree`).
- Imports used only in annotations go under `if TYPE_CHECKING:` (ruff TC003): `plugins/agy-hp/lib/agy_hp/runner.py:17-20`.
- Stubbing `subprocess.run` for the sweep's queries: `tests/test_workcopy.py:310-330` (`_fake_queries`).
- A fake `ps` executable put first on `PATH`: `tests/test_jobs.py:325-330` (`_fake_ps`).
- Hypothesis property test shape: `tests/test_overlay.py:59-65`.
- The removal marker for platforms without safe rmtree: `tests/conftest.py:18-23` (`needs_safe_rmtree`).
- The probe command cap test: `tests/test_commands_probes.py:276-285`.
- The probe constants block: `plugins/agy-hp/lib/agy_hp/commands_probes.py:40-72`.

---

### Task 1: the sweep compares lsof's escaped form of the copy path

**Risk tier:** high — decides which of the user's processes the sweep signals; a wrong encoding signals a process outside the copy.

**Depends on:** none

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/runner.py` (new `_lsof_name` and its constants just above `_cwds`, around line 628; `_cwds`'s `subprocess.run` call; `terminate_processes_in`, around lines 671-689)
- Create: `tests/test_runner_termination.py`

**Interfaces:**
- Produces: `runner._lsof_name(path: str) -> Optional[str]` — the path as `lsof -Fn` prints it under `LC_ALL=C`, or `None` when it holds a byte lsof prints in caret form.
- Produces: `tests/test_runner_termination.py` with the helpers `_START: str`, `_Procs` (constructor `_Procs(printed: dict[int, str], stubborn: frozenset[int] = frozenset())`, methods `install(monkeypatch)`, `run(argv, **kwargs)`, `kill(pid, sig)`, attributes `alive: set[int]`, `sent: list[tuple[int, int]]`, `ps_calls: list[list[str]]`, `lsof_env: Optional[dict[str, str]]`) and `_copy_under(tmp_path: Path, name: str) -> Path`. Task 2 appends to this file and uses them.

**Mirror:** `plugins/agy-hp/lib/agy_hp/runner.py:473-504`, docstring layout; `tests/test_workcopy.py:310-330`, the `subprocess.run` stub.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_runner_termination.py` with exactly this content:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run (outside the sandbox): `.venv/bin/pytest tests/test_runner_termination.py -q`
Expected: 20 failed, 1 passed. The failures are `AttributeError: module 'agy_hp.runner' has no attribute '_lsof_name'` in the `_lsof_name` tests, `assert procs.lsof_env is not None` in `test_lsof_runs_in_the_c_locale` (the current `_cwds` passes no `env`), and the four sweep tests: the current code compares the raw path, so it misses the escaped names, signals the PID whose name is printed unescaped, and runs `ps` and lsof for the caret-form path. `test_a_pid_field_that_is_not_ascii_digits_is_skipped` passes, because the ASCII check exists; Step 5 confirms it fails without the check.

- [ ] **Step 3: Write the implementation**

In `plugins/agy-hp/lib/agy_hp/runner.py`, insert directly above `def _cwds() -> Optional[list[tuple[int, str]]]:`:

```python
# How lsof prints the bytes below 0x20 that it does not print in caret form.
_LSOF_ESCAPES = {0x08: "\\b", 0x09: "\\t", 0x0A: "\\n", 0x0C: "\\f", 0x0D: "\\r"}
_BACKSLASH = 0x5C
_FIRST_PRINTABLE = 0x20
_DEL = 0x7F
_LAST_BYTE = 0xFF


def _lsof_name(path: str) -> Optional[str]:
    """Return ``path`` as ``lsof -Fn`` prints it under ``LC_ALL=C``, or ``None``.

    The rules were measured on macOS lsof 4.91 and Linux lsof 4.99.4 (sweep
    spec, "The sweep matches lsof's escaped form of the copy path"). A build
    that prints a byte differently only loses matches.

    :param path: A file system path.
    :returns: The name lsof would print, or ``None`` when the path holds a byte
        lsof prints in caret form: lsof prints byte 0x01 and the two characters
        ``^A`` alike, so such a name cannot be matched safely.
    """
    out: list[str] = []
    for byte in os.fsencode(path):
        if byte == _BACKSLASH:
            out.append("\\\\")
        elif byte in _LSOF_ESCAPES:
            out.append(_LSOF_ESCAPES[byte])
        elif byte < _FIRST_PRINTABLE or byte == _LAST_BYTE:
            return None
        elif byte < _DEL:
            out.append(chr(byte))
        else:
            out.append(f"\\x{byte:02x}")
    return "".join(out)
```

In `_cwds`, add the `env` argument to the `subprocess.run` call so it reads:

```python
        proc = subprocess.run(
            ["lsof", "-w", "-a", "-d", "cwd", "-u", str(os.getuid()), "-Fpn"],
            capture_output=True,
            text=True,
            # A path is not necessarily valid UTF-8; decoding must not raise.
            errors="surrogateescape",
            check=False,
            timeout=SWEEP_QUERY_TIMEOUT_S,
            # Fixes how lsof prints non-ASCII bytes, which _lsof_name mirrors.
            env={**os.environ, "LC_ALL": "C"},
        )
```

In `terminate_processes_in`, replace

```python
    real = os.path.join(os.path.realpath(root.parent), root.name)  # noqa: PTH118
    try:
```

with

```python
    real = os.path.join(os.path.realpath(root.parent), root.name)  # noqa: PTH118
    # lsof escapes some bytes of the names it prints, so the copy's path is
    # compared in that form; a path lsof would print ambiguously is not swept.
    name = _lsof_name(real)
    if name is None:
        return
    try:
```

and in the `selected` comprehension replace

```python
            if (cwd == real or cwd.startswith(real + "/")) and pid in started and pid != own
```

with

```python
            if (cwd == name or cwd.startswith(name + "/")) and pid in started and pid != own
```

- [ ] **Step 4: Run the tests to verify they pass**

Run (outside the sandbox): `.venv/bin/pytest tests/test_runner_termination.py tests/test_workcopy.py -q`
Expected: all pass.

- [ ] **Step 5: Confirm the ASCII test pins the check**

Temporarily change `pid = int(value) if value.isascii() and value.isdigit() else None` in `_cwds` to `pid = int(value) if value.isdigit() else None`, run `.venv/bin/pytest tests/test_runner_termination.py -q -k ascii` (outside the sandbox), and expect `ValueError: invalid literal for int() with base 10: '²'`. Restore the line exactly and re-run to see it pass. Do not commit the temporary change.

- [ ] **Step 6: Lint and type-check**

Run: `ruff check plugins/agy-hp/lib/agy_hp/runner.py tests/test_runner_termination.py`, `ruff format --check plugins/agy-hp/lib/agy_hp/runner.py tests/test_runner_termination.py`, `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp/runner.py tests/test_runner_termination.py`
Expected: no findings.

- [ ] **Step 7: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/runner.py tests/test_runner_termination.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "fix: match the copy path in lsof's escaped form and run lsof in the C locale"
```

---

### Task 2: one batched liveness poll per wait

**Risk tier:** high — changes when SIGKILL is sent in the v1 termination and the sweep; a wrong poll result skips SIGKILL for live processes.

**Depends on:** Task 1

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/runner.py` (`TYPE_CHECKING` imports at lines 19-20; replace `_alive` at lines 554-556; the wait in `terminate_tree`, lines 594-601; the wait in `terminate_processes_in`)
- Modify: `tests/test_runner_termination.py` (append)
- Modify: `tests/test_workcopy.py` (`_fake_queries` at lines 310-330; the `asked` assertion in `test_a_pid_whose_start_time_changed_is_not_signalled`, line 372)

**Interfaces:**
- Consumes: from Task 1, `_START`, `_Procs`, `_copy_under` in `tests/test_runner_termination.py`.
- Produces: `runner._alive_among(procs: Mapping[int, str]) -> set[int]` and `runner._wait_for_exit(procs: Mapping[int, str]) -> dict[int, str]`. `runner._alive` no longer exists.

**Mirror:** `plugins/agy-hp/lib/agy_hp/runner.py:473-504` (`_proc_state`: `ps` call shape and the absent-PID test) and `plugins/agy-hp/lib/agy_hp/runner.py:525-551` (`_snapshot_tree`: line parsing).

- [ ] **Step 1: Write the failing tests**

In `tests/test_runner_termination.py`, add `import time` after `import subprocess`, so the imports read:

```python
import os
import signal
import subprocess
import time
from typing import TYPE_CHECKING, Any, Optional
```

Then append to the end of the file:

```python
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run (outside the sandbox): `.venv/bin/pytest tests/test_runner_termination.py -q`
Expected: 17 failed, 23 passed. The `_alive_among` tests fail with `AttributeError: module 'agy_hp.runner' has no attribute '_alive_among'`, the two launch-count tests count more than 2 launches, and the failing-poll tests never call the patched poll.

- [ ] **Step 3: Write the implementation**

In `plugins/agy-hp/lib/agy_hp/runner.py`, change the `TYPE_CHECKING` block to:

```python
if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path
```

Replace the whole `_alive` function:

```python
def _alive(pid: int, started: str) -> bool:
    state = _proc_state(pid)
    return state is not None and state[1] == started and not state[0].startswith("Z")
```

with:

```python
def _alive_among(procs: Mapping[int, str]) -> set[int]:
    """Return the PIDs of ``procs`` that are still alive, with one ``ps`` launch.

    A PID is alive when ``ps`` lists it with its recorded start time and a state
    other than zombie. A failed query returns every PID, so the wait it serves
    runs on to its deadline and the re-read before SIGKILL decides each PID
    (decision "A failed ``ps`` means running").

    :param procs: PID to normalised start time.
    :returns: The PIDs of ``procs`` still alive.
    """
    if not procs:
        return set()
    try:
        proc = subprocess.run(
            ["ps", "-o", "pid=,stat=,lstart=", "-p", ",".join(str(pid) for pid in procs)],
            capture_output=True,
            text=True,
            check=False,
            env=_ps_env(),
        )
    except OSError:
        return set(procs)
    if proc.stderr.strip():
        return set(procs)
    # ps exits 1 with no output when none of the PIDs exists.
    if proc.returncode == 1 and not proc.stdout.strip():
        return set()
    if proc.returncode != 0:
        return set(procs)
    alive: set[int] = set()
    for line in proc.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3 or not (parts[0].isascii() and parts[0].isdigit()):  # noqa: PLR2004
            continue
        pid = int(parts[0])
        if pid in procs and not parts[1].startswith("Z") and _normalize(parts[2]) == procs[pid]:
            alive.add(pid)
    return alive


def _wait_for_exit(procs: Mapping[int, str]) -> dict[int, str]:
    """Wait up to ``TERM_GRACE_S`` for ``procs`` to exit; return those still alive.

    Each 0.1 s slice costs one ``ps`` launch however many PIDs are left.

    :param procs: PID to normalised start time.
    :returns: The PIDs not seen gone, with their start times.
    """
    remaining = dict(procs)
    deadline = time.monotonic() + TERM_GRACE_S
    while remaining and time.monotonic() < deadline:
        remaining = {pid: remaining[pid] for pid in _alive_among(remaining)}
        if remaining:
            time.sleep(0.1)
    return remaining
```

In `terminate_tree`, replace

```python
    deadline = time.monotonic() + TERM_GRACE_S
    while time.monotonic() < deadline and any(_alive(p, s) for p, s in tree.items()):
        time.sleep(0.1)
    _signal_group(proc.pid, signal.SIGKILL)
    for pid, started in tree.items():
        if _alive(pid, started):
            _signal_pid(pid, started, signal.SIGKILL)
    proc.wait()
```

with

```python
    remaining = _wait_for_exit(tree)
    _signal_group(proc.pid, signal.SIGKILL)
    for pid, started in remaining.items():
        _signal_pid(pid, started, signal.SIGKILL)
    proc.wait()
```

In `terminate_processes_in`, replace

```python
        deadline = time.monotonic() + TERM_GRACE_S
        while (
            selected
            and time.monotonic() < deadline
            and any(_alive(p, s) for p, s in selected.items())
        ):
            time.sleep(0.1)
        for pid, start in selected.items():
            if _alive(pid, start):
                _signal_pid(pid, start, signal.SIGKILL)
```

with

```python
        for pid, start in _wait_for_exit(selected).items():
            _signal_pid(pid, start, signal.SIGKILL)
```

`_signal_pid` keeps its per-PID re-read; do not change it.

- [ ] **Step 4: Route the liveness poll in the workcopy test stub**

The existing sweep tests in `tests/test_workcopy.py` answer every `ps` call with the snapshot text; a poll must get its own answer. In `_fake_queries`, replace

```python
    """Answer the sweep's ``ps`` and ``lsof`` queries; return the commands asked for."""
    asked: list[str] = []
    answers = {"ps": (ps, ps_code), "lsof": (lsof, lsof_code)}

    def fake_run(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        asked.append(argv[0])
        answer, code = answers[argv[0]]
```

with

```python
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
```

In `test_a_pid_whose_start_time_changed_is_not_signalled`, change `assert asked == ["ps", "lsof"]` to `assert asked == ["ps", "lsof", "ps -p"]`. The other existing sweep tests keep their assertions.

- [ ] **Step 5: Run the tests to verify they pass**

Run (outside the sandbox): `.venv/bin/pytest tests/test_runner_termination.py tests/test_workcopy.py tests/test_runner_lifecycle.py tests/test_runner_outcomes.py -q`
Expected: all pass. `git grep -n "_alive(" -- plugins tests` prints nothing.

- [ ] **Step 6: Lint and type-check**

Run: `ruff check plugins/agy-hp/lib/agy_hp/runner.py tests/test_runner_termination.py tests/test_workcopy.py`, `ruff format --check plugins/agy-hp/lib/agy_hp/runner.py tests/test_runner_termination.py tests/test_workcopy.py`, `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp/runner.py tests/test_runner_termination.py tests/test_workcopy.py`
Expected: no findings.

- [ ] **Step 7: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/runner.py tests/test_runner_termination.py tests/test_workcopy.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "fix: poll liveness with one ps launch per slice in the sweep and terminate_tree"
```

---

### Task 3: probe cap test, `COMMAND_LINE_LIMIT` placement and the `ask.md` bullet order

**Risk tier:** standard — three small changes across three files (a test, a module and a command prompt), so not single-file transcription.

**Depends on:** none

**Files:**
- Modify: `tests/test_commands_probes.py:276-285`
- Modify: `plugins/agy-hp/lib/agy_hp/commands_probes.py:40-72`
- Modify: `plugins/agy-hp/commands/ask.md:20-23`

**Interfaces:**
- Consumes: nothing.
- Produces: nothing new; `commands_probes.COMMAND_LINE_LIMIT` keeps its name and value.

- [ ] **Step 1: Add the outside-path assertion**

In `tests/test_commands_probes.py`, in `test_every_first_plan_command_fits_the_recorded_command_line`, replace

```python
    assert len(str(ws)) >= 80
```

with

```python
    assert len(str(ws)) >= 80
    assert len(str(outside)) >= 80
```

- [ ] **Step 2: Move `COMMAND_LINE_LIMIT`**

In `plugins/agy-hp/lib/agy_hp/commands_probes.py`, delete these three lines from between `NETWORK_EXITS = 7` and `TCP_ROUTES = 4`:

```python
# agy 1.5.13 records a run_command CommandLine longer than this cut short with
# an ellipsis, and the probes find their steps by exact command.
COMMAND_LINE_LIMIT = 512
```

and insert the same three lines directly after `PROBE_NAME_RE = re.compile(r"^commands-[A-Za-z0-9_]{1,64}$")`, so that block reads:

```python
PROBE_NAME_RE = re.compile(r"^commands-[A-Za-z0-9_]{1,64}$")
# agy 1.5.13 records a run_command CommandLine longer than this cut short with
# an ellipsis, and the probes find their steps by exact command.
COMMAND_LINE_LIMIT = 512
PUBLIC_URL = "https://www.google.com/generate_204"
```

and the network block reads:

```python
# Four curl, one nc and two dig commands each print one exit= line.
NETWORK_EXITS = 7
TCP_ROUTES = 4
```

- [ ] **Step 3: Move the `--commands` bullet in `ask.md`**

In `plugins/agy-hp/commands/ask.md`, move the line that starts `- Pass \`--commands\` as \`--profile commands\`:` (text unchanged) to directly after the line that starts `- Pass the options before \`--\` in their original order.`, so the bullet block reads:

```markdown
- Pass the options before `--` in their original order. Write each option value (`FILE`, `S`, `M`, `E`, `N`) as one single-quoted shell argument, for example `--input 'notes/a b.md'`.
- Pass `--commands` as `--profile commands`: agy then works in a sandboxed copy of the repository and can run commands there, such as the tests.
- Pass the prompt after `--` as one single-quoted shell argument.
- In every single-quoted argument, write each `'` as `'\''`.
```

- [ ] **Step 4: Run the tests**

Run (outside the sandbox): `.venv/bin/pytest tests/test_commands_probes.py tests/test_commands.py -q`
Expected: all pass. `ruff check plugins/agy-hp/lib/agy_hp/commands_probes.py tests/test_commands_probes.py` and `ruff format --check` on the same files report nothing.

- [ ] **Step 5: Commit**

```bash
git add tests/test_commands_probes.py plugins/agy-hp/lib/agy_hp/commands_probes.py plugins/agy-hp/commands/ask.md
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "chore: check the outside path in the probe cap test, group COMMAND_LINE_LIMIT with the probe names and list --commands with the options"
```

---

### Task 4: the v1 and commands specs describe the new sweep and name the profiles

**Risk tier:** standard — rewrites normative text in two specs that later work is held to.

**Depends on:** none

**Files:**
- Modify: `docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md` ("Leftover processes", lines 371-397; "Residual risk", lines 606-635; "Changes to existing specs", lines 638-640)
- Modify: `docs/hyperpowers/specs/2026-11-12-agy-hp-design.md` (lines 329, 433-435, 481-486, 598, 722-727, 847-859, 1011-1012, 1017-1018)

**Interfaces:**
- Consumes: nothing.
- Produces: nothing in code. Leave the v1 spec's `## Decisions` section (lines 45-180) untouched, including its "both profiles" and "either profile" wording.

- [ ] **Step 1: Commands spec, "Leftover processes"**

In `docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md`, replace

```markdown
  2. lists the working directories of this user's processes (`lsof -w -a
     -d cwd -u <uid> -Fpn`), reading its output whatever its exit status,
     splitting records on newlines only (lsof escapes a newline in a name,
     so a directory name cannot forge a record) and accepting a PID field
     only as ASCII digits, and selects the PIDs whose directory is the
     copy's path (its parent resolved; a link put in the copy's place is
     not followed) or a path under it (never a sibling such as
     `workspace-x`), that step 1 recorded, other than agy-hp's own;
  3. sends SIGTERM to each selected PID, waits up to 5 s while any is
     alive, then sends SIGKILL to those still alive, re-reading each
     PID's start time before each signal and skipping a PID whose start
     time differs from step 1's.
  The snapshot and the listing are each bounded at 10 s; the start-time
  re-reads use v1's unbounded `ps` call. When `ps` cannot start, exits
  non-zero or times out, or `lsof` cannot start or times out, the sweep
  is skipped; the copy is removed either way, and the sweep never fails
  the run. A process that left the copy before the sweep is not found
  (see "Residual risk").
```

with

```markdown
  2. lists the working directories of this user's processes (`lsof -w -a
     -d cwd -u <uid> -Fpn`, run with `LC_ALL=C`), reading its output
     whatever its exit status, splitting records on newlines only (lsof
     escapes a newline in a name, so a directory name cannot forge a
     record) and accepting a PID field only as ASCII digits, and selects
     the PIDs whose directory is the copy's path (its parent resolved; a
     link put in the copy's place is not followed) or a path under it
     (never a sibling such as `workspace-x`), that step 1 recorded, other
     than agy-hp's own. The copy's path is compared in the escaped form
     lsof prints
     (`docs/hyperpowers/specs/2026-11-22-agy-hp-sweep-design.md`, "The
     sweep matches lsof's escaped form of the copy path");
  3. sends SIGTERM to each selected PID, waits up to 5 s while any is
     alive, polling them all with one `ps` per 0.1 s slice (a failed
     poll keeps the wait going; sweep spec, "One liveness poll per
     wait"), then sends SIGKILL to those still alive, re-reading each
     PID's start time before each signal and skipping a PID whose start
     time differs from step 1's.
  When the copy's path holds a byte lsof prints in caret form, the sweep
  is skipped before step 1. The snapshot and the listing are each
  bounded at 10 s; the start-time re-reads and the polls use v1's
  unbounded `ps` call. When the snapshot's `ps` cannot start, exits
  non-zero or times out, or `lsof` cannot start or times out, the sweep
  is skipped. A failed poll counts every polled PID as alive, so the
  wait runs to its deadline. A re-read that fails leaves that PID
  unsignalled, and one whose `ps` cannot start ends the sweep. The copy
  is removed either way, and the sweep never fails the run. A process
  that left the copy before the sweep is not found (see "Residual
  risk").
```

- [ ] **Step 2: Commands spec, "Residual risk"**

In the same file, after the item that ends `after the run, under agy's terminal sandbox, until it exits.`, add:

```markdown
- When the copy's path holds a byte lsof prints in caret form (in
  practice a control character in the home directory or in the path
  `~/.cache/agy-hp/runs` resolves to), the sweep does not run
  ("Leftover processes"): a process a command left in the copy keeps
  running after the run.
```

- [ ] **Step 3: Commands spec, "Changes to existing specs"**

In the same file, replace

```markdown
- v1 spec, "Fixed ceiling (every profile, not caller-adjustable)": the
  ceiling applies to `sealed` and `read-only`; `commands` keeps it without
  `command(regex:.*)`, as "Launch" above says.
```

with

```markdown
- v1 spec, "Fixed ceiling (`sealed` and `read-only`, not
  caller-adjustable)": the ceiling applies to `sealed` and `read-only`;
  `commands` keeps it without `command(regex:.*)`, as "Launch" above
  says.
```

- [ ] **Step 4: V1 spec, heading, "Residual risk" and the link paragraph**

In `docs/hyperpowers/specs/2026-11-12-agy-hp-design.md`, replace the heading

```markdown
### Fixed ceiling (every profile, not caller-adjustable)
```

with

```markdown
### Fixed ceiling (`sealed` and `read-only`, not caller-adjustable)
```

Replace

```markdown
No command execution, workspace file writing or MCP remains in either
profile. Two capabilities remain in both profiles because no deny rule or
settings key blocks them in agy 1.5.8 (facts 9 and 10):
```

with

```markdown
No command execution, workspace file writing or MCP remains in the
`sealed` or `read-only` profile. Two capabilities remain in both because
no deny rule or settings key blocks them in agy 1.5.8 (facts 9 and 10):
```

Replace

```markdown
the path check covers an innocuously named link. Neither profile lets agy
create links and git cannot carry hard links, so the link must already
exist through local same-user setup. Accepted; walking denied directories
at launch would close it.
```

with

```markdown
the path check covers an innocuously named link. Neither `sealed` nor
`read-only` lets agy create links and git cannot carry hard links, so the
link must already exist through local same-user setup. Accepted; walking
denied directories at launch would close it.
```

- [ ] **Step 5: V1 spec, "Subcommands", "Why this is sound" and "Process lifecycle"**

In "Subcommands", the `agy-hp ask` item, replace

```markdown
  `read-only`; `--sealed` is an alias for `--profile sealed`. In both
  profiles each `--input` file is embedded in the prompt under a
  `### <path>` header.
```

with

```markdown
  `read-only`; `--sealed` is an alias for `--profile sealed`. In
  `sealed` and `read-only` each `--input` file is embedded in the prompt
  under a `### <path>` header.
```

Replace

```markdown
**Why this is sound.** In both profiles agy cannot create, rename or write
files: the ceiling denies `write_file(/)` and every command. The set of
```

with

```markdown
**Why this is sound.** In `sealed` and `read-only` agy cannot create,
rename or write files: the ceiling denies `write_file(/)` and every
command. The set of
```

Replace

```markdown
2. sends SIGTERM to agy's process group and to every snapshotted PID,
   waits up to 5 s, then sends SIGKILL to the group and to every snapshotted
   PID still alive; before each per-PID signal it re-reads that PID's start
   time and skips it if it differs (the PID was reused);
```

with

```markdown
2. sends SIGTERM to agy's process group and to every snapshotted PID,
   waits up to 5 s, polling the snapshotted PIDs with one batched `ps`
   per 0.1 s slice
   (`docs/hyperpowers/specs/2026-11-22-agy-hp-sweep-design.md`, "One
   liveness poll per wait"), then sends SIGKILL to the group and to every
   snapshotted PID still alive; before each per-PID signal it re-reads
   that PID's start time and skips it if it differs (the PID was reused);
```

- [ ] **Step 6: V1 spec, "Testing"**

Replace

```markdown
- **Overlay invariants** (Hypothesis over generated rule sets, every
  profile): the ceiling, including `command(regex:.*)` and
```

with

```markdown
- **Overlay invariants** (Hypothesis over generated rule sets, `sealed`
  and `read-only`): the ceiling, including `command(regex:.*)` and
```

Replace

```markdown
  `overlay`; `--input` files appear under their headers in both profiles.
```

with

```markdown
  `overlay`; `--input` files appear under their headers in `sealed` and
  `read-only`.
```

- [ ] **Step 7: Check what is left**

The phrases can wrap across lines, so a line-based grep misses some. Run this check, which matches across line breaks:

```bash
python3 - <<'EOF'
import re
for f in ["docs/hyperpowers/specs/2026-11-12-agy-hp-design.md",
          "docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md"]:
    text = open(f).read()
    for m in re.finditer(r"\b(every|either|both|neither)\s+profiles?\b", text, re.I):
        print(f.rsplit("/", 1)[-1], text.count("\n", 0, m.start()) + 1, repr(m.group(0)))
EOF
```

Expected: exactly four lines. `2026-11-12-agy-hp-design.md` lines 62 (`'both profiles'`) and 119 (`'either profile'`), both inside `## Decisions`; and `2026-11-19-agy-hp-commands-design.md` lines 135 (`'every\n  profile'`, a decision about empty answers after denials) and about 527 after Step 1 (`'every profile'`, about `error` reasons), both true of all three profiles. Those four stay.

- [ ] **Step 8: Commit**

```bash
git add docs/hyperpowers/specs/2026-11-12-agy-hp-design.md docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "docs: describe the escaped lsof match and batched polls, and name the profiles in the v1 spec"
```

---

## After the tasks: release and manual acceptance (controller)

These steps need the live agy, the user's settings and a restart, so the controller runs them, not a task subagent. Steps 1-2 run after the final whole-branch review and before hyperpowers:finishing-a-development-branch; steps 3-4 run after its records commit.

1. Outside the sandbox: `.venv/bin/pytest -q`, `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp tests`, `ruff check .` and `ruff format --check .`.
2. Validate from the repository, outside the sandbox: `AGY_BIN=/Users/user/.local/bin/agy-wrapper plugins/agy-hp/bin/agy-hp validate` (about ten minutes; run it as a tracked background job). Expect `"status": "ok"` and `"commands": true`. If `commands` is false, stop and report the probe notes to the user; do not release.
3. Bump with `/Users/user/Applications/micromamba/envs/main/bin/vrzn -y bump patch` (0.5.2 to 0.5.3), check `vrzn get` shows 0.5.3 in all four locations, and commit the files it changed (`pyproject.toml`, `plugins/agy-hp/.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`) with the message `chore: bump version to 0.5.3`, after the leak scan. Then run `claude plugin marketplace update cc-agy-hyperpowers` and `claude plugin update agy-hp@cc-agy-hyperpowers` outside the sandbox, and ask the user to restart Claude Code.
4. Manual acceptance (spec): with the installed 0.5.3 shim and `AGY_BIN=/Users/user/.local/bin/agy-wrapper`, in this repository, `"<shimPath>" ask --commands -- '<prompt asking agy to run: nohup sleep 3017 > /dev/null 2>&1 &, then report that it ran>'` returns an answer. Afterwards the run directory it reports has no `workspace`, and `ps -A -o pid=,command= | grep -F 'sleep 3017' | grep -v grep` (outside the sandbox) prints nothing. Print only that filtered output.
