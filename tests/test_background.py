from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional, cast

import pytest

from agy_hp import background, cli, jobs, runner

SHIM = Path(__file__).resolve().parents[1] / "plugins" / "agy-hp" / "bin" / "agy-hp"
LAUNCH_KEYS = {"status", "exitCode", "jobId", "runDir"}
KEPT = (jobs.JOB_FILE, jobs.LOCK_FILE, jobs.CANCEL_FILE, jobs.RESULT_FILE, jobs.STDERR_FILE)
DROPPED = ("events.jsonl", "stderr.txt", "result.md")


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    return proj


def run_json(*args: str) -> tuple[int, dict[str, object]]:
    proc = subprocess.run(
        [str(SHIM), *args], capture_output=True, text=True, check=False, timeout=120
    )
    out = json.loads(proc.stdout)
    assert isinstance(out, dict)
    return proc.returncode, out


def entries(out: dict[str, object]) -> list[dict[str, object]]:
    found = out["jobs"]
    assert isinstance(found, list)
    return cast("list[dict[str, object]]", found)


def launch(*args: str) -> tuple[str, Path]:
    code, out = run_json(*args)
    assert (code, set(out), out["status"]) == (0, LAUNCH_KEYS, "started"), out
    run_dir = Path(str(out["runDir"]))
    assert (run_dir / jobs.JOB_FILE).exists()
    return str(out["jobId"]), run_dir


def finished(job_id: str) -> tuple[int, dict[str, object]]:
    code, out = run_json("wait", job_id, "--timeout", "60")
    assert code == 0, out
    return run_json("result", job_id)


def wait_for(path: Path, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert path.exists(), f"{path} never appeared"


def init_repo(project: Path) -> None:
    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "t@example.invalid"],
        ["config", "user.name", "t"],
    ):
        subprocess.run(["git", "-C", str(project), *args], check=True, capture_output=True)
    (project / "a.txt").write_text("one\n")
    subprocess.run(["git", "-C", str(project), "add", "a.txt"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(project), "commit", "-q", "-m", "i"], check=True, capture_output=True
    )


def strip(out: dict[str, object]) -> dict[str, object]:
    return {k: v for k, v in out.items() if k not in ("runDir", "resultPath")}


@pytest.mark.usefixtures("fake_agy", "project")
def test_background_ask_matches_foreground() -> None:
    _code, foreground = run_json("ask", "--format", "json", "--", "hi")
    job_id, run_dir = launch("ask", "--background", "--", "hi")
    code, out = finished(job_id)
    assert code == 0
    assert strip(out) == strip(foreground)
    assert (out["runDir"], out["resultPath"]) == (str(run_dir), str(run_dir / "result.md"))


@pytest.mark.usefixtures("fake_agy")
def test_background_review_matches_foreground(project: Path, tmp_path: Path) -> None:
    init_repo(project)
    (project / "a.txt").write_text("two\n")
    _code, foreground = run_json("review", "--format", "json")
    job_id, _run_dir = launch("review", "--background")
    code, out = finished(job_id)
    assert (code, out["status"]) == (0, "ok")
    assert strip(out) == strip(foreground)
    argv = json.loads((tmp_path / "record.json").read_text())["argv"]
    assert "+two" in argv[1]


@pytest.mark.usefixtures("fake_agy", "project")
def test_status_running_then_done(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "slow")
    monkeypatch.setenv("FAKE_AGY_SLEEP", "3")
    job_id, _run_dir = launch("ask", "--background", "--", "hi")
    code, out = run_json("status", job_id)
    assert (code, entries(out)) == (0, [{"jobId": job_id, "state": "running", "result": None}])
    code, out = finished(job_id)
    assert (code, out["status"]) == (0, "ok")


@pytest.mark.usefixtures("fake_agy", "project")
def test_cancel_during_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pidfile = tmp_path / "agy.pid"
    monkeypatch.setenv("FAKE_AGY_MODE", "hang")
    monkeypatch.setenv("FAKE_AGY_PIDFILE", str(pidfile))
    job_id, run_dir = launch("ask", "--background", "--", "hi")
    code, out = run_json("wait", job_id, "--timeout", "1")
    assert (code, out["status"]) == (7, "running")
    wait_for(pidfile)
    code, out = run_json("cancel", job_id)
    assert (code, out["status"], out["reason"]) == (143, "interrupted", "the job was cancelled")
    pid = int(pidfile.read_text())
    deadline = time.monotonic() + 10
    while runner.process_start(pid, 5.0) is not None and time.monotonic() < deadline:
        time.sleep(0.1)
    assert runner.process_start(pid, 5.0) is None
    assert all((run_dir / name).exists() for name in KEPT)
    assert not any((run_dir / name).exists() for name in DROPPED)


@pytest.mark.usefixtures("fake_agy", "project")
def test_cancel_before_agy_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The version read comes before agy's run and takes 3 s here.
    monkeypatch.setenv("FAKE_AGY_VERSION_SLEEP", "3")
    job_id, _run_dir = launch("ask", "--background", "--", "hi")
    code, out = run_json("cancel", job_id)
    if out["status"] == "running":
        code, out = finished(job_id)
    assert (code, out["status"], out["reason"]) == (143, "interrupted", "the job was cancelled")
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_killed_worker_is_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pidfile = tmp_path / "agy.pid"
    monkeypatch.setenv("FAKE_AGY_MODE", "hang")
    monkeypatch.setenv("FAKE_AGY_PIDFILE", str(pidfile))
    job_id, run_dir = launch("ask", "--background", "--", "hi")
    wait_for(pidfile)
    worker = json.loads((run_dir / jobs.JOB_FILE).read_text())["pid"]
    os.kill(worker, signal.SIGKILL)
    try:
        deadline = time.monotonic() + 10
        state: object = ""
        while state != "lost" and time.monotonic() < deadline:
            _code, out = run_json("status", job_id)
            state = entries(out)[0]["state"]
            time.sleep(0.2)
        assert state == "lost"
        code, out = run_json("result", job_id)
        assert (code, out["status"], out["reason"]) == (5, "error", jobs.LOST_REASON)
    finally:
        # The worker could not terminate agy; the fake agy is stopped here.
        os.kill(int(pidfile.read_text()), signal.SIGKILL)


@pytest.mark.usefixtures("fake_agy")
def test_pre_run_failures_arrive_as_results(project: Path) -> None:
    init_repo(project)
    job_id, run_dir = launch("review", "--background")
    code, out = finished(job_id)
    assert (code, out["status"], out["runDir"]) == (2, "usage-error", str(run_dir))
    job_id, _run_dir = launch(
        "ask", "--background", "--input", str(project / "missing.md"), "--", "hi"
    )
    code, out = finished(job_id)
    assert (code, out["status"]) == (2, "usage-error")


@pytest.mark.parametrize(
    ("version", "reason"),
    [
        ("1.0.0", "agy 1.0.0 is older than 1.5.7; run `agy update`"),
        ("1.5.99", "agy 1.5.99 has not been validated; run /agy-hp:setup to validate it"),
    ],
)
@pytest.mark.parametrize("command", ["ask", "review"])
@pytest.mark.usefixtures("project")
def test_unrunnable_agy_is_refused_before_launch(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch, version: str, reason: str, command: str
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", version)
    code, out = run_json(command, "--background", *(["--", "hi"] if command == "ask" else []))
    assert (code, out["status"], out["reason"]) == (3, "not-ready", reason)
    assert (out["agyPath"], out["agyVersion"], out["runDir"]) == (str(fake_agy), version, None)
    assert "jobId" not in out
    assert not runner.runs_root().exists()
    assert not (fake_agy.parents[1] / "record.json").exists()


@pytest.mark.parametrize("command", ["ask", "review"])
@pytest.mark.usefixtures("fake_agy")
def test_launch_self_check_runs_before_agy_does(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    # Claude's Bash rules govern `agy --version` too, so the launch gate must
    # not run it for a denied binary.
    claude_dir = project / ".claude"
    claude_dir.mkdir()
    (claude_dir / "settings.json").write_text(
        json.dumps({"permissions": {"deny": ["Bash(agy:*)"]}})
    )
    mark = tmp_path / "version-ran"
    monkeypatch.setenv("FAKE_AGY_MARK", str(mark))
    code, out = run_json(command, "--background", *(["--", "hi"] if command == "ask" else []))
    assert (code, out["status"], out["runDir"]) == (6, "blocked-by-claude", None)
    assert "jobId" not in out
    assert not mark.exists()
    assert not runner.runs_root().exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_missing_agy_is_refused_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGY_BIN", str(tmp_path / "missing" / "agy"))
    code, out = run_json("ask", "--background", "--", "hi")
    assert (code, out["status"]) == (3, "not-installed")
    assert not runner.runs_root().exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_launch_proceeds_when_the_version_gate_cannot_stat_agy(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # agy replaces its binary while it updates; the worker repeats the gate.
    def vanished(*_args: object, **_kwargs: object) -> str:
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(runner, "check_version", vanished)
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    assert (code, out["status"]) == (0, "started"), out
    finished(str(out["jobId"]))


@pytest.mark.parametrize(
    "fmt", [[], ["--format", "json"], ["--format=json"]], ids=["omitted", "pair", "equals"]
)
@pytest.mark.usefixtures("fake_agy", "project")
def test_background_accepts_json_formats(fmt: list[str]) -> None:
    job_id, _run_dir = launch("ask", "--background", *fmt, "--", "hi")
    assert finished(job_id)[0] == 0


@pytest.mark.usefixtures("fake_agy", "project")
def test_format_text_as_prompt_text_still_launches() -> None:
    job_id, _run_dir = launch("ask", "--background", "--", "--format", "text")
    assert finished(job_id)[0] == 0


@pytest.mark.parametrize(
    "args",
    [
        ["ask", "--background", "--format", "text", "--", "hi"],
        ["ask", "--background", "--format=text", "--", "hi"],
        ["ask", "--background", "--format", "text", "--format", "json", "--", "hi"],
        ["ask", "--background", "--format=text", "--format=json", "--", "hi"],
        ["ask", "--background", "--format", "json", "--format", "text", "--", "hi"],
        ["ask", "--background", "--job", "x", "--job-fds", "3,4", "--", "hi"],
        ["ask", "--background", "--timeout", "0", "--", "hi"],
    ],
)
@pytest.mark.usefixtures("fake_agy", "project")
def test_background_usage_errors(args: list[str], tmp_path: Path) -> None:
    code, out = run_json(*args)
    assert (code, out["status"]) == (2, "usage-error")
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_background_refuses_a_closed_stdout(tmp_path: Path) -> None:
    proc = subprocess.run(
        ["/bin/sh", "-c", 'exec "$0" "$@" >&-', str(SHIM), "ask", "--background", "--", "hi"],
        stderr=subprocess.PIPE,
        text=True,
        check=False,
        timeout=120,
    )
    assert proc.returncode == 2
    assert proc.stderr == "[agy-hp] --background needs an open stdout to print the job id\n"
    assert not runner.runs_root().exists()
    assert not (tmp_path / "record.json").exists()


@pytest.mark.parametrize("redirect", ["<&-", "2>&-"], ids=["stdin", "stderr"])
@pytest.mark.usefixtures("fake_agy", "project")
def test_background_launches_with_a_closed_stdin_or_stderr(redirect: str) -> None:
    # A pipe end would otherwise take the free descriptor, and the worker's
    # stdin or stderr would then replace it. Python runs the shim's bootstrap
    # directly because bash, reading the shim script, takes a free fd 2 itself.
    proc = subprocess.run(
        [
            "/bin/sh",
            "-c",
            f'exec "$0" "$@" {redirect}',
            sys.executable,
            "-I",
            "-c",
            background.BOOTSTRAP,
            str(background.LIB_DIR),
            "ask",
            "--background",
            "--",
            "hi",
        ],
        stdout=subprocess.PIPE,
        text=True,
        check=False,
        timeout=120,
    )
    out = json.loads(proc.stdout)
    assert (proc.returncode, out["status"]) == (0, "started"), out
    code, result = finished(str(out["jobId"]))
    assert (code, result["status"]) == (0, "ok")


def test_worker_args_rewrite() -> None:
    argv = [
        "ask",
        "--format",
        "text",
        "--background",
        "--format=json",
        "--sealed",
        "--",
        "--format",
        "--background",
    ]
    assert background.worker_args(argv, Path("/r/x"), 7, 8) == [
        "ask",
        "--format",
        "json",
        "--job",
        "/r/x",
        "--job-fds",
        "7,8",
        "--sealed",
        "--",
        "--format",
        "--background",
    ]


def test_help_mentions_background() -> None:
    proc = subprocess.run([str(SHIM), "ask", "--help"], capture_output=True, text=True, check=False)
    text = " ".join(proc.stdout.split())
    assert "--background" in text
    assert "hard bound" in text


def _main_launch(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, object]]:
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
    return code, out


def _assert_failed_launch(code: int, out: dict[str, object], tmp_path: Path) -> Path:
    assert (code, out["status"]) == (5, "error"), out
    run_dir = Path(str(out["runDir"]))
    assert not (run_dir / jobs.JOB_FILE).exists()
    assert not (tmp_path / "record.json").exists()
    return run_dir


@pytest.mark.parametrize(
    "args",
    [
        ["ask", "--background", "--timeout", "0", "--", "hi"],
        ["ask", "--background", "--format", "text", "--", "hi"],
        ["ask", "--background", "--format", "text", "--format", "json", "--", "hi"],
        ["ask", "--background", "--format=text", "--format=json", "--", "hi"],
        ["ask", "--background", "--format", "json", "--format", "text", "--", "hi"],
        ["ask", "--background", "--job", "x", "--job-fds", "3,4", "--", "hi"],
    ],
)
@pytest.mark.usefixtures("fake_agy", "project")
def test_invalid_background_args_touch_nothing(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    pruned: list[Optional[float]] = []

    def record_prune(now: Optional[float] = None) -> int:
        pruned.append(now)
        return 0

    monkeypatch.setattr(runner, "prune_runs", record_prune)
    code, out = _main_launch(capsys, *args)
    assert (code, out["status"]) == (2, "usage-error")
    assert pruned == []
    assert not runner.runs_root().exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_launch_fails_when_the_worker_cannot_start(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(background, "_worker_command", lambda *_a: [str(tmp_path / "missing")])
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    _assert_failed_launch(code, out, tmp_path)


@pytest.mark.parametrize("failing_call", [1, 2])
@pytest.mark.usefixtures("fake_agy", "project")
def test_launch_fails_when_a_pipe_cannot_be_made(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    failing_call: int,
) -> None:
    real = os.pipe
    calls: list[int] = []

    def pipe() -> tuple[int, int]:
        calls.append(1)
        if len(calls) == failing_call:
            raise OSError(24, "Too many open files")
        return real()

    before = len(list(Path("/dev/fd").iterdir()))
    # The version gate's git and agy subprocesses would take the first pipes;
    # with it stubbed, nothing between here and the launcher's own pipes
    # calls os.pipe.
    monkeypatch.setattr(cli, "_version_refusal", lambda _args: None)
    monkeypatch.setattr(os, "pipe", pipe)
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    _assert_failed_launch(code, out, tmp_path)
    assert "Too many open files" in str(out["reason"])
    assert len(list(Path("/dev/fd").iterdir())) == before


@pytest.mark.usefixtures("fake_agy", "project")
def test_launch_fails_without_ready(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pidfile = tmp_path / "worker.pid"
    script = f"import os, time; open({str(pidfile)!r}, 'w').write(str(os.getpid())); time.sleep(30)"
    monkeypatch.setattr(background, "_worker_command", lambda *_a: [sys.executable, "-c", script])
    monkeypatch.setattr(background, "READY_WAIT_S", 1.0)
    monkeypatch.setattr(background, "CLEANUP_WAIT_S", 1.0)
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    _assert_failed_launch(code, out, tmp_path)
    assert "did not report ready" in str(out["reason"])
    assert runner.process_start(int(pidfile.read_text()), 5.0) is None


@pytest.mark.usefixtures("fake_agy", "project")
def test_launch_fails_when_the_worker_exits_early(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(background, "_worker_command", lambda *_a: [sys.executable, "-c", "pass"])
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    _assert_failed_launch(code, out, tmp_path)
    assert "exited before it was ready" in str(out["reason"])


@pytest.mark.usefixtures("fake_agy", "project")
def test_worker_output_lands_in_job_stderr(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    script = "import sys; print('to stdout'); print('to stderr', file=sys.stderr)"
    monkeypatch.setattr(background, "_worker_command", lambda *_a: [sys.executable, "-c", script])
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    run_dir = _assert_failed_launch(code, out, tmp_path)
    logged = (run_dir / jobs.STDERR_FILE).read_text().splitlines()
    assert sorted(logged) == ["to stderr", "to stdout"]


class _RecordingStdout:
    """Pass writes through, noting the SIGINT and SIGTERM handlers at each one."""

    def __init__(self, stream: object) -> None:
        self.stream = stream
        self.handlers: list[tuple[object, object]] = []

    def write(self, text: str) -> int:
        self.handlers.append((signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)))
        return self.stream.write(text)  # type: ignore[attr-defined, no-any-return]

    def flush(self) -> None:
        self.stream.flush()  # type: ignore[attr-defined]


@pytest.mark.usefixtures("fake_agy", "project")
def test_launcher_ignores_signals_until_the_line_is_printed(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ignored = (signal.SIG_IGN, signal.SIG_IGN)
    at_record: list[tuple[object, object]] = []
    real_write = jobs.write_record

    def write_record(*args: object) -> None:
        # Mid-launch: the worker is running and the id is not yet printed.
        at_record.append((signal.getsignal(signal.SIGINT), signal.getsignal(signal.SIGTERM)))
        real_write(*args)  # type: ignore[arg-type]

    monkeypatch.setattr(jobs, "write_record", write_record)
    recording = _RecordingStdout(sys.stdout)
    monkeypatch.setattr(sys, "stdout", recording)
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    assert (code, out["status"]) == (0, "started")
    assert at_record == [ignored]
    assert recording.handlers
    assert set(recording.handlers) == {ignored}
    assert finished(str(out["jobId"]))[0] == 0


@pytest.mark.usefixtures("fake_agy", "project")
def test_launch_fails_when_ps_hangs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_ps = tmp_path / "psbin" / "ps"
    fake_ps.parent.mkdir()
    fake_ps.write_text("#!/bin/sh\nexec sleep 30\n")
    fake_ps.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_ps.parent}{os.pathsep}{os.environ['PATH']}")
    started = time.monotonic()
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    assert time.monotonic() - started < background.LAUNCH_DEADLINE_S + 10
    run_dir = _assert_failed_launch(code, out, tmp_path)
    # The real worker claimed the job, then left on end-of-file without agy.
    assert (run_dir / jobs.LOCK_FILE).exists()
    assert not (run_dir / jobs.RESULT_FILE).exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_launch_fails_when_the_record_cannot_be_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object) -> None:
        msg = "disk full"
        raise OSError(msg)

    monkeypatch.setattr(jobs, "write_record", refuse)
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    _assert_failed_launch(code, out, tmp_path)
    assert "disk full" in str(out["reason"])


@pytest.mark.usefixtures("fake_agy", "project")
def test_launch_reaps_when_the_record_cannot_be_removed(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pids: list[int] = []
    real_popen = subprocess.Popen

    def spy(*args: object, **kwargs: object) -> subprocess.Popen[bytes]:
        proc = real_popen(*args, **kwargs)  # type: ignore[call-overload]
        # The first process is the worker; later ones are ps probes.
        pids.append(proc.pid)
        return cast("subprocess.Popen[bytes]", proc)

    real_unlink = Path.unlink

    def unlink(self: Path, *args: object, **kwargs: object) -> None:
        if self.name == jobs.JOB_FILE:
            msg = "read-only file system"
            raise PermissionError(msg)
        real_unlink(self, *args, **kwargs)  # type: ignore[arg-type]

    def refuse(*_args: object) -> None:
        # The record exists by now, so the cleanup has something to remove.
        msg = "disk full"
        raise OSError(msg)

    real_write = jobs.write_record

    def write_then_fail(*a: object) -> None:
        real_write(*a)  # type: ignore[arg-type]
        refuse()

    monkeypatch.setattr(subprocess, "Popen", spy)
    monkeypatch.setattr(jobs, "write_record", write_then_fail)
    monkeypatch.setattr(Path, "unlink", unlink)
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    assert (code, out["status"]) == (5, "error"), out
    assert Path(str(out["runDir"])).is_dir()
    assert "disk full" in str(out["reason"])
    assert "read-only file system" in str(out["reason"])
    assert runner.process_start(pids[0], 5.0) is None


class _BrokenStdout:
    def write(self, _text: str) -> int:
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self) -> None:
        raise BrokenPipeError(32, "Broken pipe")


def _launch_with_broken_stdout(monkeypatch: pytest.MonkeyPatch) -> tuple[int, object]:
    """Launch in this process with a stdout that refuses every write.

    :returns: The exit code and what ``sys.stdout`` was left as.
    """
    real_stdout = sys.stdout
    monkeypatch.setattr(sys, "stdout", _BrokenStdout())
    old = os.umask(0o022)
    os.umask(old)
    try:
        code = cli.main(["ask", "--background", "--", "hi"])
        swapped: object = sys.stdout
    finally:
        os.umask(old)  # cli.main sets umask 077 for the whole test process.
        monkeypatch.setattr(sys, "stdout", real_stdout)
    return code, swapped


def _assert_cancelled_job(err: str) -> None:
    (job_id,) = [i.name for i in runner.runs_root().iterdir()]
    assert job_id in err
    assert "cancelled" in err
    record = jobs.read_record(job_id)
    assert (record.run_dir / jobs.CANCEL_FILE).exists()
    code, out = run_json("wait", job_id, "--timeout", "30")
    assert code == 0, out
    code, out = run_json("result", job_id)
    assert (code, out["status"], out["reason"]) == (143, "interrupted", "the job was cancelled")
    assert out["exitCode"] == 143


@pytest.mark.usefixtures("fake_agy", "project")
def test_unprintable_launch_line_cancels_the_job(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "slow")
    monkeypatch.setenv("FAKE_AGY_SLEEP", "30")
    code, swapped = _launch_with_broken_stdout(monkeypatch)
    assert code == 5
    # Nothing may touch the broken stream again, shutdown flush included.
    assert not isinstance(swapped, _BrokenStdout)
    assert hasattr(swapped, "flush")
    swapped.flush()
    _assert_cancelled_job(capsys.readouterr().err)


@pytest.mark.usefixtures("fake_agy", "project")
def test_unprintable_launch_line_cancels_even_without_devnull(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "slow")
    monkeypatch.setenv("FAKE_AGY_SLEEP", "30")

    def no_devnull(*_args: object, **_kwargs: object) -> object:
        raise OSError(24, "Too many open files")

    # Shadows the builtin for cli only.
    monkeypatch.setattr(cli, "open", no_devnull, raising=False)
    code, swapped = _launch_with_broken_stdout(monkeypatch)
    assert code == 5
    # None, which print() and the shutdown flush both skip.
    assert swapped is None
    _assert_cancelled_job(capsys.readouterr().err)
