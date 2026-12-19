from __future__ import annotations

import errno
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

import pytest

from agy_hp import fsafe, locate, runner

LIB = Path(__file__).resolve().parents[1] / "plugins" / "agy-hp" / "lib"
HELPER = Path(__file__).resolve().parent / "helpers" / "run_process.py"


def _request(agy: Path, workdir: Path, **kw: object) -> runner.RunRequest:
    base: dict[str, object] = {
        "agy": locate.Resolved(str(agy), "AGY_BIN"),
        "overlay": {"toolPermission": "request-review"},
        "prompt": "hello",
        "workdir": workdir,
        "validation": True,
    }
    base.update(kw)
    return runner.RunRequest(**base)  # type: ignore[arg-type]


def _wait_for_pids(path: Path, timeout: float = 15.0) -> list[int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.exists():
            return [int(p) for p in path.read_text().split()]
        time.sleep(0.05)
    msg = f"{path} never appeared"
    raise AssertionError(msg)


def _wait_for_file(path: Path, timeout: float = 15.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists():
        assert time.monotonic() < deadline, f"{path} never appeared"
        time.sleep(0.01)


def _all_gone(pids: list[int], timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        states = [runner._proc_state(p) for p in pids]
        if all(s is None or s[0].startswith("Z") for s in states):
            return True
        time.sleep(0.1)
    return False


def test_build_argv_order_and_fixed_flags(fake_agy: Path, tmp_path: Path) -> None:
    req = _request(fake_agy, tmp_path, model="m1", effort="high", schema=b"{}")
    argv = runner.build_argv(req, tmp_path / "run")
    assert argv[:3] == [str(fake_agy), "-p", "hello"]
    assert argv[3] == "--settings"
    assert argv[4] == str(tmp_path / "run" / "overlay.json")
    assert argv[5:] == [
        "--sandbox",
        "--mode",
        "plan",
        "--disable-slash-commands",
        "--print-timeout",
        "600s",
        "--log-file",
        str(tmp_path / "run" / "agy.log"),
        "--output-format",
        "stream-json",
        "--model",
        "m1",
        "--effort",
        "high",
        "--json-schema",
        str(tmp_path / "run" / "schema.json"),
    ]
    assert "--dangerously-skip-permissions" not in argv


def test_dash_prompt_gets_newline_prefix(fake_agy: Path, tmp_path: Path) -> None:
    argv = runner.build_argv(
        _request(fake_agy, tmp_path, prompt="--dangerously-skip-permissions"), tmp_path
    )
    assert argv[2] == "\n--dangerously-skip-permissions"


def test_run_dir_name_and_modes() -> None:
    run_dir = runner.create_run_dir()
    assert runner.RUN_NAME_RE.match(run_dir.name)
    assert run_dir.parent == runner.runs_root()
    assert (run_dir.stat().st_mode & 0o777) == 0o700


def test_run_root_symlink_refused(tmp_path: Path) -> None:
    fsafe.ensure_private_dir(fsafe.cache_root())
    target = tmp_path / "elsewhere"
    target.mkdir()
    runner.runs_root().symlink_to(target)
    with pytest.raises(fsafe.UnsafePathError):
        runner.create_run_dir()


def test_validation_run_writes_private_files(fake_agy: Path, tmp_path: Path) -> None:
    result = runner.run_agy(_request(fake_agy, tmp_path, schema=b'{"type":"object"}'))
    assert result.outcome.returncode == 0
    assert result.text == "fake answer"
    assert result.stream.init_tools == frozenset({"run_command", "search_web"})
    # result.md is the CLI's to write, after its post-run read check.
    assert not (result.run_dir / "result.md").exists()
    names = (
        "prompt.md",
        "overlay.json",
        "argv.json",
        "schema.json",
        "events.jsonl",
        "stderr.txt",
    )
    for name in names:
        assert ((result.run_dir / name).stat().st_mode & 0o777) == 0o600, name
    recorded = json.loads((result.run_dir / "argv.json").read_text())
    assert recorded[1:3] == ["-p", "@prompt.md"]
    assert recorded[3:5] == ["--settings", str(result.run_dir / "overlay.json")]
    launched = json.loads((tmp_path / "record.json").read_text())
    assert launched["cwd"] == str(tmp_path.resolve())
    # agy read the overlay from the run directory file at launch.
    assert launched["settings"] == {"toolPermission": "request-review"}


def test_unvalidated_version_refused(
    fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.6.0")
    with pytest.raises(runner.RunRefused) as info:
        runner.run_agy(_request(fake_agy, tmp_path, validation=False))
    assert info.value.status == "not-ready"
    assert "run /agy-hp:setup" in info.value.reason


def test_version_floor_applies_to_validation(
    fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.5.6")
    with pytest.raises(runner.RunRefused) as info:
        runner.run_agy(_request(fake_agy, tmp_path))
    assert info.value.status == "not-ready"


def test_pre_launch_hook_sees_argv(fake_agy: Path, tmp_path: Path) -> None:
    seen: list[list[str]] = []
    runner.run_agy(_request(fake_agy, tmp_path, pre_launch=seen.append))
    assert seen
    assert seen[0][1] == "-p"


@pytest.mark.parametrize("mode", ["child-group", "child-setsid"])
def test_timeout_terminates_descendants(
    fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", mode)
    pidfile = tmp_path / "pids"
    monkeypatch.setenv("FAKE_AGY_PIDFILE", str(pidfile))
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    outcome = runner._run_process([str(fake_agy)], tmp_path, run_dir, 3.0)
    assert outcome.timed_out
    assert _all_gone(_wait_for_pids(pidfile))


@pytest.mark.parametrize(("sig", "expected"), [(signal.SIGTERM, 15), (signal.SIGINT, 2)])
def test_signal_terminates_descendants(
    fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sig: int, expected: int
) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "child-setsid")
    pidfile = tmp_path / "pids"
    monkeypatch.setenv("FAKE_AGY_PIDFILE", str(pidfile))
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    helper = subprocess.Popen(
        [sys.executable, str(HELPER), str(LIB), str(run_dir), str(fake_agy)],
        stdout=subprocess.PIPE,
        text=True,
    )
    pids = _wait_for_pids(pidfile)
    helper.send_signal(sig)
    out, _ = helper.communicate(timeout=30)
    assert json.loads(out)["signal"] == expected
    assert _all_gone(pids)


def test_signal_skips_reused_pid(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(runner, "_proc_state", lambda _pid: ("S", "Thu Nov 13 10:00:01 2026"))
    monkeypatch.setattr(runner, "_kill", lambda pid, sig: sent.append((pid, sig)))
    runner._signal_pid(4242, "Thu Nov 13 10:00:00 2026", signal.SIGTERM)
    assert sent == []
    runner._signal_pid(4242, "Thu Nov 13 10:00:01 2026", signal.SIGTERM)
    assert sent == [(4242, signal.SIGTERM)]


def _refuse_group(_pgid: int, _sig: int) -> None:
    raise PermissionError(errno.EPERM, "Operation not permitted")


def test_group_eperm_after_leader_reaped_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    leader = subprocess.Popen([sys.executable, "-c", ""], start_new_session=True)
    leader.wait()
    monkeypatch.setattr(runner, "_killpg", _refuse_group)
    runner._signal_group(leader.pid, signal.SIGKILL)


def test_group_eperm_with_zombie_leader_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "_proc_state", lambda _pid: ("Z", "Thu Nov 13 10:00:01 2026"))
    monkeypatch.setattr(runner, "_killpg", _refuse_group)
    runner._signal_group(4242, signal.SIGKILL)


def test_group_eperm_with_live_leader_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "_proc_state", lambda _pid: ("S", "Thu Nov 13 10:00:01 2026"))
    monkeypatch.setattr(runner, "_killpg", _refuse_group)
    with pytest.raises(PermissionError):
        runner._signal_group(4242, signal.SIGKILL)


@pytest.mark.parametrize("when", ["before-start", "after-start"])
def test_signal_while_popen_runs_terminates_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    # A signal can land while Popen is still in Python code, before `proc`
    # is bound in _run_process; the child must not be left running.
    real_popen = subprocess.Popen
    children: list[subprocess.Popen[bytes]] = []

    def popen_with_signal(argv: list[str], **kw: object) -> subprocess.Popen[bytes]:
        if argv != ["agy"]:  # terminate_tree's own `ps` calls
            return real_popen(argv, **kw)  # type: ignore[call-overload, no-any-return]
        if when == "before-start":
            os.kill(os.getpid(), signal.SIGINT)
        children.append(real_popen(["sleep", "30"], **kw))  # type: ignore[call-overload]
        if when == "after-start":
            os.kill(os.getpid(), signal.SIGINT)
        return children[-1]

    monkeypatch.setattr(subprocess, "Popen", popen_with_signal)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    outcome: runner.ProcessOutcome | None = None
    try:
        outcome = runner._run_process(["agy"], tmp_path, run_dir, 60.0)
    finally:
        orphans = [c.pid for c in children if c.poll() is None]
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()
    assert orphans == []
    assert outcome is not None
    assert outcome.signal_received == signal.SIGINT
    assert len(children) == 1
    assert _all_gone([children[0].pid])


def _fake_agy_popen(
    monkeypatch: pytest.MonkeyPatch, children: list[subprocess.Popen[bytes]]
) -> None:
    # argv ["agy"] starts a real `sleep 30` with runner's kwargs; other calls
    # (terminate_tree's `ps`) are delegated.
    real_popen = subprocess.Popen

    def popen(argv: list[str], **kw: object) -> subprocess.Popen[bytes]:
        if argv != ["agy"]:
            return real_popen(argv, **kw)  # type: ignore[call-overload, no-any-return]
        children.append(real_popen(["sleep", "30"], **kw))  # type: ignore[call-overload]
        return children[-1]

    monkeypatch.setattr(subprocess, "Popen", popen)


def _signal_on_first_ignore(monkeypatch: pytest.MonkeyPatch, sig: int) -> None:
    # Delivers `sig` as the termination path starts, before signals are
    # ignored: the window a signal landing during timeout handling, or a
    # second Ctrl-C, hits.
    real_ignore = runner._ignore_signals
    sent: list[int] = []

    def ignore() -> None:
        if not sent:
            sent.append(sig)
            os.kill(os.getpid(), sig)
        real_ignore()

    monkeypatch.setattr(runner, "_ignore_signals", ignore)


def _run_and_reap(
    tmp_path: Path, children: list[subprocess.Popen[bytes]], watchdog_s: float
) -> tuple[runner.ProcessOutcome | None, list[int]]:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    outcome: runner.ProcessOutcome | None = None
    try:
        outcome = runner._run_process(["agy"], tmp_path, run_dir, watchdog_s)
    except BaseException as exc:  # noqa: BLE001 - an escaped interrupt is the bug under test
        print(f"escaped: {exc!r}")  # noqa: T201
    finally:
        orphans = [c.pid for c in children if c.poll() is None]
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()
    return outcome, orphans


def test_signal_during_timeout_handling_terminates_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    children: list[subprocess.Popen[bytes]] = []
    _fake_agy_popen(monkeypatch, children)
    _signal_on_first_ignore(monkeypatch, signal.SIGINT)
    outcome, orphans = _run_and_reap(tmp_path, children, 0.5)
    assert orphans == []
    assert outcome is not None
    # A signal recorded before signals are ignored decides the outcome.
    assert outcome.signal_received == signal.SIGINT
    assert not outcome.timed_out
    assert _all_gone([children[0].pid])


def test_second_signal_while_handling_the_first_terminates_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    children: list[subprocess.Popen[bytes]] = []
    _fake_agy_popen(monkeypatch, children)
    _signal_on_first_ignore(monkeypatch, signal.SIGTERM)
    first = threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGINT))
    first.start()
    try:
        outcome, orphans = _run_and_reap(tmp_path, children, 60.0)
    finally:
        first.cancel()
    assert orphans == []
    assert outcome is not None
    assert outcome.signal_received == signal.SIGINT
    assert not outcome.timed_out
    assert _all_gone([children[0].pid])


def test_plain_timeout_still_reports_timed_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    children: list[subprocess.Popen[bytes]] = []
    _fake_agy_popen(monkeypatch, children)
    outcome, orphans = _run_and_reap(tmp_path, children, 0.5)
    assert orphans == []
    assert outcome is not None
    assert outcome.timed_out
    assert outcome.signal_received is None


def test_signal_while_failing_popen_is_redelivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # No child exists when Popen raises, so the signal goes back to the
    # caller's handler rather than being dropped.
    def failing_popen(argv: list[str], **_kw: object) -> subprocess.Popen[bytes]:
        os.kill(os.getpid(), signal.SIGINT)
        raise OSError(errno.ENOEXEC, "Exec format error", argv[0])

    seen: list[int] = []
    monkeypatch.setattr(subprocess, "Popen", failing_popen)
    previous = signal.signal(signal.SIGINT, lambda signum, _frame: seen.append(signum))
    try:
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        with pytest.raises(OSError, match="Exec format error"):
            runner._run_process(["agy"], tmp_path, run_dir, 60.0)
    finally:
        signal.signal(signal.SIGINT, previous)
    assert seen == [signal.SIGINT]


def test_cancel_before_start_never_runs_agy(fake_agy: Path, tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    outcome = runner._run_process(
        [str(fake_agy)], tmp_path, run_dir, 30.0, cancel_requested=lambda: True
    )
    assert (outcome.returncode, outcome.signal_received, outcome.cancelled) == (
        None,
        signal.SIGTERM,
        True,
    )
    assert not outcome.timed_out
    assert not outcome.agy_started
    assert not (tmp_path / "record.json").exists()


def test_cancel_during_run_terminates_the_tree(
    fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "child-setsid")
    pidfile = tmp_path / "pids"
    monkeypatch.setenv("FAKE_AGY_PIDFILE", str(pidfile))
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    flag = tmp_path / "cancel"

    def cancel_when_running() -> None:
        _wait_for_pids(pidfile)
        flag.touch()

    thread = threading.Thread(target=cancel_when_running, daemon=True)
    thread.start()
    outcome = runner._run_process(
        [str(fake_agy)], tmp_path, run_dir, 60.0, cancel_requested=flag.exists
    )
    thread.join(timeout=20)
    assert (outcome.signal_received, outcome.cancelled, outcome.timed_out) == (
        signal.SIGTERM,
        True,
        False,
    )
    assert _all_gone(_wait_for_pids(pidfile))


def test_recorded_signal_wins_over_a_cancel_request(
    fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "child-setsid")
    pidfile = tmp_path / "pids"
    monkeypatch.setenv("FAKE_AGY_PIDFILE", str(pidfile))
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    calls = 0

    def sigint_then_cancel() -> bool:
        # The first call is the pre-Popen check. Later, the signal lands while
        # the request is being read, and the request is then found.
        nonlocal calls
        calls += 1
        if calls == 1:
            return False
        _wait_for_pids(pidfile)
        os.kill(os.getpid(), signal.SIGINT)
        return True

    outcome = runner._run_process(
        [str(fake_agy)], tmp_path, run_dir, 60.0, cancel_requested=sigint_then_cancel
    )
    assert (outcome.signal_received, outcome.cancelled, outcome.timed_out) == (
        signal.SIGINT,
        False,
        False,
    )
    assert _all_gone(_wait_for_pids(pidfile))


def test_finished_agy_ignores_a_late_request(
    fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # One long slice makes the wait return only when agy exits, so the request
    # is first read after exit; with the default slice it could be read while
    # the fake is still starting, which is a legitimate cancel.
    monkeypatch.setattr(runner, "WAIT_SLICE_S", 30.0)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    calls = 0

    def only_after_start() -> bool:
        # False for the pre-Popen check, True for every later one, so only
        # the returncode guard keeps the request from cancelling a finished run.
        nonlocal calls
        calls += 1
        return calls > 1

    outcome = runner._run_process(
        [str(fake_agy)], tmp_path, run_dir, 30.0, cancel_requested=only_after_start
    )
    assert (outcome.returncode, outcome.cancelled, outcome.signal_received) == (0, False, None)
    # The wait returned only once agy had exited, so no request was read after start.
    assert calls == 1


def test_agy_finishing_during_the_request_check_keeps_its_result(
    fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A short slice makes the hook run while agy is still starting.
    monkeypatch.setattr(runner, "WAIT_SLICE_S", 0.01)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    calls = 0

    def finish_then_cancel() -> bool:
        # Blocks until agy has written its record and exited without being
        # reaped, so the request is found after agy finished.
        nonlocal calls
        calls += 1
        if calls == 1:
            return False
        _wait_for_file(tmp_path / "record.json")
        time.sleep(0.5)
        return True

    outcome = runner._run_process(
        [str(fake_agy)], tmp_path, run_dir, 30.0, cancel_requested=finish_then_cancel
    )
    assert (outcome.returncode, outcome.cancelled, outcome.signal_received) == (0, False, None)
    # The second check started while agy ran and returned after it exited, so
    # only the poll guard kept the result.
    assert calls == 2


def _failing_hook(succeed: int) -> Callable[[], bool]:
    # Answers "no request" `succeed` times, then raises on every later call.
    calls = 0

    def hook() -> bool:
        nonlocal calls
        calls += 1
        if calls > succeed:
            msg = "cannot read the request"
            raise OSError(msg)
        return False

    return hook


@pytest.mark.parametrize("succeed", [0, 1], ids=["before-start", "while-running"])
def test_failing_cancel_hook_leaves_agy_to_the_watchdog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, succeed: int
) -> None:
    children: list[subprocess.Popen[bytes]] = []
    _fake_agy_popen(monkeypatch, children)
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    outcome: runner.ProcessOutcome | None = None
    try:
        outcome = runner._run_process(
            ["agy"], tmp_path, run_dir, 0.5, cancel_requested=_failing_hook(succeed)
        )
    finally:
        orphans = [c.pid for c in children if c.poll() is None]
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()
    assert orphans == []
    assert outcome is not None
    assert (outcome.timed_out, outcome.cancelled, outcome.signal_received) == (True, False, None)
    assert len(children) == 1
    assert _all_gone([children[0].pid])


def test_failing_cancel_hook_lets_agy_finish(
    fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "slow")
    monkeypatch.setenv("FAKE_AGY_SLEEP", "0.5")
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    outcome = runner._run_process(
        [str(fake_agy)], tmp_path, run_dir, 30.0, cancel_requested=_failing_hook(0)
    )
    assert (outcome.returncode, outcome.cancelled, outcome.signal_received) == (0, False, None)
    assert (tmp_path / "record.json").exists()


def test_signal_during_the_pre_start_check_wins_over_its_request(
    fake_agy: Path, tmp_path: Path
) -> None:
    def signal_then_cancel() -> bool:
        # The runner's recording handler is installed, so this is recorded
        # before the request the hook then reports.
        signal.raise_signal(signal.SIGINT)
        return True

    seen: list[int] = []
    previous = signal.signal(signal.SIGINT, lambda signum, _frame: seen.append(signum))
    try:
        run_dir = tmp_path / "run"
        run_dir.mkdir()
        outcome = runner._run_process(
            [str(fake_agy)], tmp_path, run_dir, 30.0, cancel_requested=signal_then_cancel
        )
    finally:
        signal.signal(signal.SIGINT, previous)
    assert (outcome.returncode, outcome.signal_received, outcome.cancelled) == (
        None,
        signal.SIGINT,
        False,
    )
    assert not outcome.timed_out
    assert not outcome.agy_started
    # Reported in the outcome, so not raised again to the caller's handler.
    assert seen == []
    assert not (tmp_path / "record.json").exists()


def test_run_agy_uses_a_given_run_dir(fake_agy: Path, tmp_path: Path) -> None:
    given = runner.create_run_dir()
    seen: list[Path] = []
    result = runner.run_agy(_request(fake_agy, tmp_path, run_dir=given, on_run_dir=seen.append))
    assert (result.run_dir, seen) == (given, [given])
    assert (given / "prompt.md").exists()
    assert [p.name for p in runner.runs_root().iterdir()] == [given.name]
