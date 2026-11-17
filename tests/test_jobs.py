from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from typing import TYPE_CHECKING, Optional, cast

import pytest

from agy_hp import cli, contract, fsafe, jobs, runner

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

WRONG_START = "Thu Jan  1 00:00:00 1970"
FAKE_START = "Mon Nov 16 00:00:00 2026"
LIST_KEYS = {"status", "exitCode", "reason", "jobs"}
# Real ps can take seconds under load; the tests that still run it allow this.
REAL_PS_TIMEOUT_S = 30.0
_REAL_PROCESS_START = runner.process_start


@pytest.fixture(autouse=True)
def quick_ps(monkeypatch: pytest.MonkeyPatch) -> None:
    """Answer start-time queries without running ps.

    A slow real ps turned the 5 s query into a timeout, which reads as
    running, so a lost job could intermittently look alive. Here every pid is
    alive with ``FAKE_START``: a record holding it is running, one holding
    ``WRONG_START`` is lost. Tests about ps itself request ``real_ps``.
    """
    monkeypatch.setattr(runner, "process_start", lambda _pid, _timeout_s: FAKE_START)


@pytest.fixture
def real_ps(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runner, "process_start", _REAL_PROCESS_START)


@pytest.fixture
def sleeper() -> Iterator[subprocess.Popen[bytes]]:
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield proc
    proc.kill()
    proc.wait()


def _start(pid: int) -> str:
    started = runner.process_start(pid, 5.0)
    assert started is not None
    return started


def _job(pid: int, pid_start: str) -> Path:
    run_dir = runner.create_run_dir()
    jobs.write_record(run_dir, "ask", pid, pid_start)
    return run_dir


def _running(proc: subprocess.Popen[bytes]) -> Path:
    return _job(proc.pid, _start(proc.pid))


def _lost() -> Path:
    # This process is alive, but the recorded start time is not its own.
    return _job(os.getpid(), WRONG_START)


def _store(run_dir: Path, status: str = "ok", sig: Optional[int] = None) -> dict[str, object]:
    obj = contract.to_json(contract.Result(status, run_dir=str(run_dir), signal_received=sig))
    fsafe.atomic_write(run_dir / jobs.RESULT_FILE, json.dumps(obj).encode())
    return obj


def _main(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, object]]:
    old = os.umask(0o022)
    os.umask(old)
    try:
        code = cli.main(list(args))
    finally:
        os.umask(old)  # cli.main sets umask 077 for the whole test process.
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1, lines
    out = json.loads(lines[0])
    assert isinstance(out, dict)
    assert out["exitCode"] == code
    return code, out


def _entries(out: dict[str, object]) -> list[dict[str, object]]:
    entries = out["jobs"]
    assert isinstance(entries, list)
    return cast("list[dict[str, object]]", entries)


def _valid_record(run_dir: Path, pid: int, pid_start: str) -> dict[str, object]:
    return {
        "schema": 1,
        "jobId": run_dir.name,
        "command": "ask",
        "pid": pid,
        "pidStart": pid_start,
        "createdAt": "2026-11-16T00:00:00Z",
    }


def test_running_is_status_7() -> None:
    assert contract.STATUS_EXIT["running"] == 7


def test_wait_defaults_to_540() -> None:
    assert cli._parser().parse_args(["wait", "x"]).timeout == 540


@pytest.mark.parametrize("timeout", ["0", str(runner.MAX_TIMEOUT_S + 1)])
def test_wait_timeout_out_of_range_is_a_usage_error(
    sleeper: subprocess.Popen[bytes], capsys: pytest.CaptureFixture[str], timeout: str
) -> None:
    running = _running(sleeper)
    code, out = _main(capsys, "wait", running.name, "--timeout", timeout)
    assert (code, set(out), out["status"], out["jobs"]) == (2, LIST_KEYS, "usage-error", [])
    assert out["reason"] == f"--timeout must be between 1 and {runner.MAX_TIMEOUT_S} seconds"


def test_status_lists_running_done_and_lost(
    sleeper: subprocess.Popen[bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    running, done, lost = _running(sleeper), _lost(), _lost()
    _store(done)
    code, out = _main(capsys, "status", running.name, done.name, lost.name)
    assert (code, set(out), out["status"], out["reason"]) == (0, LIST_KEYS, "ok", None)
    assert _entries(out) == [
        {"jobId": running.name, "state": "running", "result": None},
        {"jobId": done.name, "state": "done", "result": "ok"},
        {"jobId": lost.name, "state": "lost", "result": "error"},
    ]


def test_result_shapes(
    sleeper: subprocess.Popen[bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    running = _running(sleeper)
    code, out = _main(capsys, "result", running.name)
    assert (code, out["status"], out["runDir"], out["reason"]) == (7, "running", str(running), None)
    assert set(out) == contract.CONTRACT_KEYS

    done = _lost()
    stored = _store(done, "interrupted", 15)
    code, out = _main(capsys, "result", done.name)
    assert (code, out) == (143, stored)

    lost = _lost()
    code, out = _main(capsys, "result", lost.name)
    assert (code, out["status"], out["reason"]) == (5, "error", jobs.LOST_REASON)

    malformed = _lost()
    fsafe.write_new_file(malformed / jobs.RESULT_FILE, b"not json")
    code, out = _main(capsys, "result", malformed.name)
    assert (code, out["status"], out["reason"]) == (5, "error", jobs.MALFORMED_REASON)


@pytest.mark.parametrize(
    "stored",
    [
        {"status": "ok"},
        {**contract.to_json(contract.Result("ok")), "exitCode": 5},
        {**contract.to_json(contract.Result("ok")), "status": "running", "exitCode": 7},
        {**contract.to_json(contract.Result("ok")), "exitCode": True},
    ],
)
def test_invalid_result_objects_read_as_malformed(
    stored: dict[str, object], capsys: pytest.CaptureFixture[str]
) -> None:
    run_dir = _lost()
    fsafe.write_new_file(run_dir / jobs.RESULT_FILE, json.dumps(stored).encode())
    code, out = _main(capsys, "result", run_dir.name)
    assert (code, out["reason"]) == (5, jobs.MALFORMED_REASON)


def test_wait_budget_runs_out(
    sleeper: subprocess.Popen[bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    running = _running(sleeper)
    code, out = _main(capsys, "wait", running.name, "--timeout", "1")
    assert (code, out["status"]) == (7, "running")
    assert out["reason"] == "jobs still running after 1 s"
    assert _entries(out) == [{"jobId": running.name, "state": "running", "result": None}]


def test_wait_returns_when_done(
    sleeper: subprocess.Popen[bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    running = _running(sleeper)
    timer = threading.Timer(1.0, _store, args=(running,))
    timer.start()
    code, out = _main(capsys, "wait", running.name, "--timeout", "30")
    timer.join()
    assert (code, out["status"], _entries(out)[0]["result"]) == (0, "ok", "ok")


def test_wait_budget_bounds_hung_ps(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dirs = [_lost() for _ in range(3)]

    def hung(_pid: int, timeout_s: float) -> Optional[str]:
        time.sleep(timeout_s)
        raise subprocess.TimeoutExpired(cmd="ps", timeout=timeout_s)

    monkeypatch.setattr(runner, "process_start", hung)
    started = time.monotonic()
    code, out = _main(capsys, "wait", *(d.name for d in run_dirs), "--timeout", "1")
    # One 5 s ps timeout per job would take 15 s.
    assert time.monotonic() - started < 3
    assert (code, out["status"]) == (7, "running")
    assert [e["state"] for e in _entries(out)] == ["running"] * 3


@pytest.mark.parametrize(
    "job_id",
    [
        "../x",
        "/tmp/x",
        "20261116T184117Z-6f30344",
        "20261116T184117Z-6F30344F",
        "2026111\u0661T184117Z-6f30344f",  # ARABIC-INDIC DIGIT ONE
        "20261116T184117Z-6f30344f\n",
        "20261116T184117Z-6f30344f",
    ],
)
def test_bad_or_missing_ids_are_usage_errors(
    job_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _main(capsys, "status", job_id)
    assert (code, set(out), out["status"], out["jobs"]) == (2, LIST_KEYS, "usage-error", [])
    code, out = _main(capsys, "result", job_id)
    assert (code, out["status"]) == (2, "usage-error")
    assert set(out) == contract.CONTRACT_KEYS


@pytest.mark.parametrize(
    "change",
    [
        {"schema": 2},
        {"schema": True},
        {"jobId": "20261116T000000Z-00000000"},
        {"command": "x"},
        {"pid": True},
        {"pid": "12"},
        {"pid": 1},
        {"pidStart": ""},
        {"createdAt": 0},
        {"extra": 1},
        {"pid": None},
    ],
)
def test_invalid_records_are_not_jobs(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    change: dict[str, object],
) -> None:
    run_dir = runner.create_run_dir()
    record = {**_valid_record(run_dir, sleeper.pid, _start(sleeper.pid)), **change}
    if change == {"pid": None}:
        del record["pid"]  # The missing-key case.
    fsafe.write_new_file(run_dir / jobs.JOB_FILE, json.dumps(record).encode())
    code, out = _main(capsys, "status", run_dir.name)
    assert (code, out["reason"]) == (2, f"invalid job record: {run_dir.name}")
    assert sleeper.poll() is None


@pytest.mark.parametrize("kind", ["symlink", "group-readable", "oversized"])
def test_unsafe_record_files_are_not_jobs(
    sleeper: subprocess.Popen[bytes], capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    run_dir = runner.create_run_dir()
    body = json.dumps(_valid_record(run_dir, sleeper.pid, _start(sleeper.pid)))
    target = run_dir / jobs.JOB_FILE
    if kind == "symlink":
        real = run_dir / "real.json"
        fsafe.write_new_file(real, body.encode())
        target.symlink_to(real)
    elif kind == "group-readable":
        fsafe.write_new_file(target, body.encode())
        target.chmod(0o640)
    else:
        fsafe.write_new_file(target, (body + " " * 5000).encode())
    code, out = _main(capsys, "status", run_dir.name)
    assert (code, out["reason"]) == (2, f"invalid job record: {run_dir.name}")


def test_status_interrupt_keeps_the_list_shape(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _lost()

    def interrupting(_record: jobs.JobRecord, _ps_timeout_s: float = 5.0) -> jobs.JobState:
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(5)  # The handler raises during this sleep.
        pytest.fail("not reached")

    monkeypatch.setattr(jobs, "job_state", interrupting)
    code, out = _main(capsys, "status", run_dir.name)
    assert (code, set(out), out["status"], out["jobs"]) == (143, LIST_KEYS, "interrupted", [])


def test_hung_ps_means_running(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _lost()

    def hung(_pid: int, timeout_s: float) -> Optional[str]:
        raise subprocess.TimeoutExpired(cmd="ps", timeout=timeout_s)

    monkeypatch.setattr(runner, "process_start", hung)
    code, out = _main(capsys, "status", run_dir.name)
    assert (code, _entries(out)[0]["state"]) == (0, "running")


def _fake_ps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> None:
    fake = tmp_path / "bin" / "ps"
    fake.parent.mkdir(parents=True)
    fake.write_text(f"#!/bin/sh\n{body}\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.usefixtures("real_ps")
def test_failed_ps_means_running(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _lost()
    _fake_ps(tmp_path, monkeypatch, "echo 'ps: Operation not permitted' >&2\nexit 1")
    code, out = _main(capsys, "status", run_dir.name)
    assert (code, _entries(out)[0]["state"]) == (0, "running")


@pytest.mark.usefixtures("real_ps")
def test_process_start_separates_failure_from_absence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_ps(tmp_path, monkeypatch, "exit 1")  # What ps does for an absent pid.
    assert runner.process_start(os.getpid(), 5.0) is None
    _fake_ps(tmp_path / "failing", monkeypatch, "echo 'ps: Operation not permitted' >&2\nexit 1")
    with pytest.raises(OSError, match=r"\(exit 1\): ps: Operation not permitted"):
        runner.process_start(os.getpid(), 5.0)


@pytest.mark.usefixtures("real_ps")
def test_unknown_ps_exit_is_a_failed_query(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _lost()
    _fake_ps(tmp_path, monkeypatch, "exit 2")  # Failure with empty stderr is not absence.
    with pytest.raises(OSError, match=r"^ps failed \(exit 2\)$"):
        runner.process_start(os.getpid(), 5.0)
    code, out = _main(capsys, "status", run_dir.name)
    assert (code, _entries(out)[0]["state"]) == (0, "running")


@pytest.mark.usefixtures("real_ps")
def test_process_start_survives_a_signalled_ps(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _lost()
    _fake_ps(tmp_path, monkeypatch, "kill -9 $$")
    with pytest.raises(OSError, match=r"^ps failed \(exit -9\)$"):
        runner.process_start(os.getpid(), 5.0)
    code, out = _main(capsys, "status", run_dir.name)
    assert (code, _entries(out)[0]["state"]) == (0, "running")


@pytest.mark.usefixtures("real_ps")
def test_start_time_is_independent_of_locale_and_timezone(
    sleeper: subprocess.Popen[bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TZ", "UTC")
    monkeypatch.setenv("LC_ALL", "C")
    first = runner.process_start(sleeper.pid, REAL_PS_TIMEOUT_S)
    assert first is not None
    monkeypatch.setenv("TZ", "America/New_York")
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    assert runner.process_start(sleeper.pid, REAL_PS_TIMEOUT_S) == first
    assert runner._snapshot_tree(sleeper.pid)[sleeper.pid] == first


@pytest.mark.usefixtures("real_ps")
def test_real_ps_tells_running_from_lost(sleeper: subprocess.Popen[bytes]) -> None:
    started = runner.process_start(sleeper.pid, REAL_PS_TIMEOUT_S)
    assert started is not None
    running = jobs.read_record(_job(sleeper.pid, started).name)
    lost = jobs.read_record(_lost().name)
    assert jobs.job_state(running, REAL_PS_TIMEOUT_S).state == "running"
    assert jobs.job_state(lost, REAL_PS_TIMEOUT_S).state == "lost"
    sleeper.kill()
    sleeper.wait()
    assert jobs.job_state(running, REAL_PS_TIMEOUT_S).state == "lost"


@pytest.mark.usefixtures("real_ps")
def test_process_start_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "bin" / "ps"
    fake.parent.mkdir()
    # exec, so the timeout kills the process holding the output pipe.
    fake.write_text("#!/bin/sh\nexec sleep 30\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        runner.process_start(os.getpid(), 0.5)
    assert time.monotonic() - started < 10


def test_read_private_file_size_limit(tmp_path: Path) -> None:
    path = tmp_path / "f"
    fsafe.write_new_file(path, b"x" * 10)
    assert fsafe.read_private_file(path, max_bytes=10) == b"x" * 10
    with pytest.raises(fsafe.UnsafePathError):
        fsafe.read_private_file(path, max_bytes=9)


def test_cancel_creates_a_request_and_signals_nothing(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "CANCEL_WAIT_S", 0.5)
    running = _running(sleeper)
    code, out = _main(capsys, "cancel", running.name)
    assert (code, out["status"]) == (7, "running")
    assert set(out) == contract.CONTRACT_KEYS
    assert (running / jobs.CANCEL_FILE).exists()
    # The sleeper keeps the default SIGTERM action, so any signal would end it.
    assert sleeper.poll() is None


def test_cancel_twice_reuses_the_request(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "CANCEL_WAIT_S", 0.5)
    running = _running(sleeper)
    assert _main(capsys, "cancel", running.name)[0] == 7
    assert _main(capsys, "cancel", running.name)[0] == 7
    assert (running / jobs.CANCEL_FILE).exists()


def test_cancel_prints_the_result_the_worker_publishes(
    sleeper: subprocess.Popen[bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    running = _running(sleeper)

    def worker() -> None:
        deadline = time.monotonic() + 10
        while not (running / jobs.CANCEL_FILE).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        _store(running, "interrupted", 15)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    code, out = _main(capsys, "cancel", running.name)
    thread.join(timeout=10)
    assert (code, out["status"]) == (143, "interrupted")


def test_cancel_on_finished_jobs_creates_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    done = _lost()
    stored = _store(done)
    assert _main(capsys, "cancel", done.name) == (0, stored)
    lost = _lost()
    code, out = _main(capsys, "cancel", lost.name)
    assert (code, out["reason"]) == (5, jobs.LOST_REASON)
    assert not (done / jobs.CANCEL_FILE).exists()
    assert not (lost / jobs.CANCEL_FILE).exists()


@pytest.mark.parametrize("change", [{"schema": 2}, {"pid": True}, {"extra": 1}])
def test_cancel_refuses_invalid_records(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    change: dict[str, object],
) -> None:
    run_dir = runner.create_run_dir()
    record = {**_valid_record(run_dir, sleeper.pid, _start(sleeper.pid)), **change}
    fsafe.write_new_file(run_dir / jobs.JOB_FILE, json.dumps(record).encode())
    code, out = _main(capsys, "cancel", run_dir.name)
    assert (code, out["reason"]) == (2, f"invalid job record: {run_dir.name}")
    assert set(out) == contract.CONTRACT_KEYS
    assert not (run_dir / jobs.CANCEL_FILE).exists()
    assert sleeper.poll() is None


def test_interrupt_before_commit_leaves_the_job(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running = _running(sleeper)
    real = jobs.job_state

    def interrupting(record: jobs.JobRecord, ps_timeout_s: float = 5.0) -> jobs.JobState:
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(5)  # The handler raises during this sleep.
        return real(record, ps_timeout_s)

    monkeypatch.setattr(jobs, "job_state", interrupting)
    code, out = _main(capsys, "cancel", running.name)
    assert (code, out["status"], out["reason"]) == (
        130,
        "interrupted",
        "the wrapper received signal 2",
    )
    assert not (running / jobs.CANCEL_FILE).exists()


def test_signal_while_requesting_is_held_until_the_commit(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running = _running(sleeper)
    real = jobs.request_cancel

    def signal_then_request(record: jobs.JobRecord) -> None:
        # Directed at this thread, so it stays pending while the mask holds it
        # instead of reaching some other thread.
        signal.pthread_kill(threading.get_ident(), signal.SIGTERM)
        time.sleep(0.2)  # A handler would raise here if the signal were not held.
        real(record)

    monkeypatch.setattr(jobs, "request_cancel", signal_then_request)
    monkeypatch.setattr(jobs, "wait_all", lambda *_a: pytest.fail("the signal was not acted on"))
    code, out = _main(capsys, "cancel", running.name)
    # Delivered only once the request exists, so it is reported against it.
    assert (code, out["status"]) == (143, "interrupted")
    assert out["reason"] == (
        f"cancel was requested for job {running.name}; it may still be terminating"
    )
    assert (running / jobs.CANCEL_FILE).exists()


def test_interrupt_after_commit_names_the_request(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running = _running(sleeper)

    def interrupting(_records: list[jobs.JobRecord], _budget: float) -> list[jobs.JobState]:
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(5)
        msg = "not reached"
        raise AssertionError(msg)

    monkeypatch.setattr(jobs, "wait_all", interrupting)
    code, out = _main(capsys, "cancel", running.name)
    assert (code, out["status"]) == (130, "interrupted")
    assert out["reason"] == (
        f"cancel was requested for job {running.name}; it may still be terminating"
    )
    assert out["runDir"] == str(running)
    assert (running / jobs.CANCEL_FILE).exists()


def test_interrupt_before_printing_names_the_request(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "CANCEL_WAIT_S", 0.5)
    running = _running(sleeper)
    real = cli._print_job_result

    def interrupting(state: jobs.JobState) -> int:
        # After wait_all returned, before the final line is printed.
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(5)
        return real(state)

    monkeypatch.setattr(cli, "_print_job_result", interrupting)
    code, out = _main(capsys, "cancel", running.name)
    assert (code, out["status"]) == (143, "interrupted")
    assert out["reason"] == (
        f"cancel was requested for job {running.name}; it may still be terminating"
    )


def test_any_entry_named_job_cancel_counts(tmp_path: Path) -> None:
    assert not jobs.cancel_requested(tmp_path)
    (tmp_path / jobs.CANCEL_FILE).symlink_to(tmp_path / "missing")
    assert jobs.cancel_requested(tmp_path)
