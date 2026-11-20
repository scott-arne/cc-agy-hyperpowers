from __future__ import annotations

import contextlib
import errno
import json
import os
import signal
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from agy_hp import cli, contract, jobs, locate, runner, sandbox

if TYPE_CHECKING:
    from collections.abc import Iterator

SHIM = Path(__file__).resolve().parents[1] / "plugins" / "agy-hp" / "bin" / "agy-hp"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    return proj


def _main_quiet(*args: str) -> int:
    old = os.umask(0o022)
    os.umask(old)
    try:
        return cli.main(list(args))
    finally:
        os.umask(old)  # cli.main sets umask 077 for the whole test process.


def _work_in_process(run_dir: Path, *args: str) -> int:
    """Run a worker in this process; ``go`` is already waiting in its pipe."""
    go_r, go_w = os.pipe()
    ready_r, ready_w = os.pipe()
    os.write(go_w, b"go\n")
    fds = f"{go_r},{ready_w}"
    try:
        return _main_quiet(
            "ask", "--format", "json", "--job", str(run_dir), "--job-fds", fds, *args
        )
    finally:
        os.close(go_w)
        os.close(ready_r)


def _job_result(run_dir: Path) -> dict[str, Any]:
    data = json.loads((run_dir / jobs.RESULT_FILE).read_text())
    assert isinstance(data, dict)
    return data


@pytest.mark.usefixtures("fake_agy", "project")
def test_worker_writes_the_result_to_the_job(capsys: pytest.CaptureFixture[str]) -> None:
    run_dir = runner.create_run_dir()
    assert _work_in_process(run_dir, "--", "hi") == 0
    assert capsys.readouterr().out == ""
    out = _job_result(run_dir)
    assert (out["status"], out["text"], out["runDir"]) == ("ok", "fake answer", str(run_dir))
    assert (run_dir / jobs.RESULT_FILE).stat().st_mode & 0o777 == 0o600


@pytest.mark.usefixtures("fake_agy")
def test_pre_run_failure_is_the_job_result(project: Path, tmp_path: Path) -> None:
    run_dir = runner.create_run_dir()
    code = _work_in_process(run_dir, "--input", str(project / "missing.md"), "--", "hi")
    out = _job_result(run_dir)
    assert (code, out["status"], out["runDir"]) == (2, "usage-error", str(run_dir))
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_cancel_request_before_start_stops_the_worker(tmp_path: Path) -> None:
    run_dir = runner.create_run_dir()
    (run_dir / jobs.CANCEL_FILE).touch()
    assert _work_in_process(run_dir, "--", "hi") == 143
    out = _job_result(run_dir)
    assert (out["status"], out["reason"]) == ("interrupted", "the job was cancelled")
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_signal_right_after_go_reaches_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = runner.create_run_dir()
    real = jobs.claim

    def claim_then_signal(job_dir_text: str, fds_text: str) -> Path:
        path = real(job_dir_text, fds_text)
        # Held by the worker until the result sink is set.
        os.kill(os.getpid(), signal.SIGTERM)
        return path

    monkeypatch.setattr(jobs, "claim", claim_then_signal)
    assert _work_in_process(run_dir, "--", "hi") == 143
    out = _job_result(run_dir)
    assert (out["status"], out["exitCode"], out["runDir"]) == ("interrupted", 143, str(run_dir))
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_cancel_after_agy_exits_keeps_the_result(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = runner.create_run_dir()
    real = runner.classify

    def cancel_then_classify(*args: Any, **kwargs: Any) -> runner.Classified:
        # The barrier: agy has exited and the result is not yet published.
        (run_dir / jobs.CANCEL_FILE).touch()
        return real(*args, **kwargs)

    monkeypatch.setattr(runner, "classify", cancel_then_classify)
    assert _work_in_process(run_dir, "--", "hi") == 0
    capsys.readouterr()
    # The test process stands in for the worker in the record.
    started = runner.process_start(os.getpid(), 5.0)
    assert started is not None
    jobs.write_record(run_dir, "ask", os.getpid(), started)
    assert _main_quiet("cancel", run_dir.name) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["status"], out["text"]) == ("ok", "fake answer")


def _worker(run_dir: Path) -> tuple[subprocess.Popen[str], int, int]:
    go_r, go_w = os.pipe()
    ready_r, ready_w = os.pipe()
    proc = subprocess.Popen(
        [
            str(SHIM),
            "ask",
            "--format",
            "json",
            "--job",
            str(run_dir),
            "--job-fds",
            f"{go_r},{ready_w}",
            "--",
            "hi",
        ],
        pass_fds=(go_r, ready_w),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    os.close(go_r)
    os.close(ready_w)
    return proc, go_w, ready_r


@pytest.mark.usefixtures("fake_agy", "project")
def test_worker_exits_on_go_eof(tmp_path: Path) -> None:
    run_dir = runner.create_run_dir()
    proc, go_w, ready_r = _worker(run_dir)
    assert os.read(ready_r, 16) == b"ready\n"
    os.close(go_w)
    assert proc.wait(timeout=30) == 2
    os.close(ready_r)
    assert not (run_dir / jobs.RESULT_FILE).exists()
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_second_claimant_changes_nothing(tmp_path: Path) -> None:
    run_dir = runner.create_run_dir()
    first, first_go, first_ready = _worker(run_dir)
    assert os.read(first_ready, 16) == b"ready\n"
    second, second_go, second_ready = _worker(run_dir)
    stdout, _stderr = second.communicate(timeout=30)
    assert second.returncode == 2
    assert os.read(second_ready, 16) == b""
    assert "already claimed" in stdout
    for fd in (second_go, second_ready, first_go, first_ready):
        os.close(fd)
    assert first.wait(timeout=30) == 2
    assert sorted(p.name for p in run_dir.iterdir()) == [jobs.LOCK_FILE]
    assert not (tmp_path / "record.json").exists()


@pytest.mark.parametrize("where", ["outside-root", "bad-name", "has-result"])
@pytest.mark.usefixtures("fake_agy", "project")
def test_worker_rejects_bad_job_dirs(tmp_path: Path, where: str) -> None:
    run_dir = runner.create_run_dir()
    if where == "outside-root":
        run_dir = tmp_path / run_dir.name
        run_dir.mkdir()
    elif where == "bad-name":
        run_dir = runner.runs_root() / "not-a-job"
        run_dir.mkdir()
    else:
        (run_dir / jobs.RESULT_FILE).write_text("{}")
    proc, go_w, ready_r = _worker(run_dir)
    stdout, _stderr = proc.communicate(timeout=30)
    assert proc.returncode == 2
    assert os.read(ready_r, 16) == b""
    os.close(go_w)
    os.close(ready_r)
    assert not (run_dir / jobs.LOCK_FILE).exists()
    _assert_usage_error(stdout)


def _assert_usage_error(stdout: str) -> None:
    # The worker prints a claim failure (to job-stderr.txt in a real launch)
    # as the full contract object.
    lines = stdout.splitlines()
    assert len(lines) == 1, lines
    out = json.loads(lines[0])
    assert set(out) == contract.CONTRACT_KEYS
    assert (out["status"], out["exitCode"], out["runDir"]) == ("usage-error", 2, None)
    assert out["reason"]


@pytest.mark.usefixtures("fake_agy", "project")
def test_job_flags_go_together(tmp_path: Path) -> None:
    proc = subprocess.run(
        [str(SHIM), "ask", "--format", "json", "--job", "x", "--", "hi"],
        capture_output=True,
        text=True,
        check=False,
    )
    out = json.loads(proc.stdout)
    assert (proc.returncode, out["status"]) == (2, "usage-error")
    assert not (tmp_path / "record.json").exists()


@pytest.fixture
def pipes() -> Iterator[list[int]]:
    # go_r, go_w, ready_r, ready_w, then any descriptor a test opens itself.
    # A test sets an entry to -1 once something else has closed it, so a
    # reused number is never closed here.
    fds = [*os.pipe(), *os.pipe()]
    yield fds
    for fd in fds:
        if fd >= 0:
            with contextlib.suppress(OSError):
                os.close(fd)


def _fds_text(kind: str, pipes: list[int], tmp_path: Path) -> str:
    go_r, go_w, ready_r, ready_w = pipes[:4]
    if kind == "closed":
        closed_r, closed_w = os.pipe()
        os.close(closed_r)
        os.close(closed_w)
        return f"{closed_r},{ready_w}"
    if kind == "not-a-pipe":
        pipes.append(os.open(tmp_path / "plain", os.O_RDWR | os.O_CREAT, 0o600))
        return f"{go_r},{pipes[-1]}"
    if kind == "same":
        # A FIFO opened read-write passes both direction checks, so only the
        # check for one descriptor named twice can reject it.
        os.mkfifo(tmp_path / "fifo")
        pipes.append(os.open(tmp_path / "fifo", os.O_RDWR))
        return f"{pipes[-1]},{pipes[-1]}"
    return {
        "malformed": f"{go_r};{ready_w}",
        "one-fd": str(go_r),
        "go-not-readable": f"{go_w},{ready_w}",
        "ready-not-writable": f"{go_r},{ready_r}",
    }[kind]


FD_REJECTIONS = [
    ("malformed", "must be two descriptors"),
    ("one-fd", "must be two descriptors"),
    ("closed", "names a closed descriptor"),
    ("not-a-pipe", "is not a pipe"),
    ("same", "one descriptor for both GO and READY"),
    ("go-not-readable", "GO descriptor [0-9]+ is not readable"),
    ("ready-not-writable", "READY descriptor [0-9]+ is not writable"),
]


@pytest.mark.parametrize(("kind", "problem"), FD_REJECTIONS)
def test_bad_job_fds_are_rejected_before_the_claim(
    pipes: list[int], tmp_path: Path, kind: str, problem: str
) -> None:
    run_dir = runner.create_run_dir()
    with pytest.raises(jobs.ClaimError, match=f"^--job-fds.*{problem}"):
        jobs.claim(str(run_dir), _fds_text(kind, pipes, tmp_path))
    assert not (run_dir / jobs.LOCK_FILE).exists()


@pytest.mark.parametrize("kind", ["same", "go-not-readable", "ready-not-writable"])
@pytest.mark.usefixtures("fake_agy", "project")
def test_worker_prints_a_usage_error_for_misdirected_fds(
    pipes: list[int], tmp_path: Path, kind: str
) -> None:
    run_dir = runner.create_run_dir()
    fds = _fds_text(kind, pipes, tmp_path)
    proc = subprocess.run(
        [str(SHIM), "ask", "--format", "json", "--job", str(run_dir), "--job-fds", fds, "--", "hi"],
        pass_fds=pipes,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 2
    _assert_usage_error(proc.stdout)
    assert not (run_dir / jobs.LOCK_FILE).exists()
    assert not (tmp_path / "record.json").exists()


def test_failed_go_read_is_a_claim_error(pipes: list[int], monkeypatch: pytest.MonkeyPatch) -> None:
    go_r, _go_w, _ready_r, ready_w = pipes[:4]

    def failing_read(_fd: int, _limit: int = 16) -> bytes:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(jobs, "_read_line", failing_read)
    run_dir = runner.create_run_dir()
    with pytest.raises(jobs.ClaimError, match="Input/output error"):
        jobs.claim(str(run_dir), f"{go_r},{ready_w}")
    # claim closed both ends it was given.
    pipes[0] = pipes[3] = -1


@pytest.mark.usefixtures("project")
def test_worker_removes_the_copy_before_publishing(
    project: Path, fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "t@example.invalid"],
        ["config", "user.name", "t"],
    ):
        subprocess.run(["git", "-C", str(project), *args], check=True, capture_output=True)
    (project / "a.txt").write_text("one\n")
    monkeypatch.setattr(sandbox, "ENV_PREFIXES", (*sandbox.ENV_PREFIXES, "FAKE_AGY_"))
    locate.record_validated(locate.fingerprint(str(fake_agy), "1.5.8"), profiles=("commands",))
    run_dir = runner.create_run_dir()
    real_write = cli._write_job_result
    copy_seen: list[bool] = []

    def write(path: Path, result: contract.Result) -> int:
        copy_seen.append((run_dir / "workspace").exists())
        return real_write(path, result)

    monkeypatch.setattr(cli, "_write_job_result", write)
    assert _work_in_process(run_dir, "--profile", "commands", "--", "hi") == 0
    assert _job_result(run_dir)["status"] == "ok"
    assert copy_seen == [False]
    cwd = json.loads((tmp_path / "record.json").read_text())["cwd"]
    assert os.path.realpath(cwd) == os.path.realpath(run_dir / "workspace")
