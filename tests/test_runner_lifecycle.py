from __future__ import annotations

import errno
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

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
    assert "agy-hp validate" in info.value.reason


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
    except runner._Interrupted:
        pass  # the escaped interrupt is the bug; the orphan check reports it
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
