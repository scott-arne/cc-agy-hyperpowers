"""Start a detached job: the launcher side of the ``--background`` handshake.

The worker is a second agy-hp in its own session. It reports ``ready`` once
its signal handlers are installed and it holds the job's lock, then waits
for ``go``, which is sent only after ``job.json`` exists. Without ``go`` it
exits without starting agy (spec "Detached jobs > Launch").
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import select
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from agy_hp import fsafe, jobs, runner

if TYPE_CHECKING:
    from collections.abc import Sequence

READY_WAIT_S = 10.0
LAUNCH_DEADLINE_S = 20.0
PS_MAX_S = 5.0
CLEANUP_WAIT_S = 5.0
# The shim's own bootstrap, so the worker imports exactly the launcher's code.
BOOTSTRAP = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    "from agy_hp.cli import main; sys.exit(main(sys.argv[2:]))"
)
LIB_DIR = Path(__file__).resolve().parent.parent


class LaunchError(Exception):
    """The job could not be started; no agy run began.

    :param reason: Human-readable cause.
    :param run_dir: The run directory, when it was created.
    """

    def __init__(self, reason: str, run_dir: Optional[Path] = None) -> None:
        """Store the reason and the run directory."""
        super().__init__(reason)
        self.reason = reason
        self.run_dir = run_dir


@dataclass(frozen=True)
class Launched:
    """A started job."""

    job_id: str
    run_dir: Path


def worker_args(argv: Sequence[str], run_dir: Path, go_fd: int, ready_fd: int) -> list[str]:
    """Rewrite the caller's arguments for the worker.

    Before the first ``--`` every ``--background``, ``--format X`` and
    ``--format=X`` is removed; ``--format json --job ... --job-fds ...`` is
    inserted after the subcommand. Prompt text after ``--`` is unchanged.

    :param argv: The caller's arguments, subcommand first.
    :param run_dir: The job's run directory.
    :param go_fd: The worker's read end of the ``go`` pipe.
    :param ready_fd: The worker's write end of the ``ready`` pipe.
    :returns: The worker's arguments.
    """
    split = argv.index("--") if "--" in argv else len(argv)
    command, options, tail = argv[0], list(argv[1:split]), list(argv[split:])
    kept: list[str] = []
    skip = False
    for arg in options:
        if skip:
            skip = False
        elif arg == "--format":
            skip = True
        elif arg != "--background" and not arg.startswith("--format="):
            kept.append(arg)
    inserted = ["--format", "json", "--job", str(run_dir), "--job-fds", f"{go_fd},{ready_fd}"]
    return [command, *inserted, *kept, *tail]


def _worker_command(argv: Sequence[str], run_dir: Path, go_fd: int, ready_fd: int) -> list[str]:
    return [
        sys.executable,
        "-I",
        "-c",
        BOOTSTRAP,
        str(LIB_DIR),
        *worker_args(argv, run_dir, go_fd, ready_fd),
    ]


def _await_ready(fd: int, timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    data = b""
    while not data.endswith(b"\n") and len(data) <= len(b"ready\n"):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            msg = "the worker did not report ready in time"
            raise LaunchError(msg)
        readable, _w, _x = select.select([fd], [], [], remaining)
        if not readable:
            continue
        chunk = os.read(fd, 16)
        if not chunk:
            msg = "the worker exited before it was ready"
            raise LaunchError(msg)
        data += chunk
    if data != b"ready\n":
        msg = f"the worker reported {data!r} instead of ready"
        raise LaunchError(msg)


def _reap(proc: subprocess.Popen[bytes]) -> Optional[str]:
    """Wait for a worker that never got ``go``; return a note if it will not die."""
    try:
        proc.wait(timeout=CLEANUP_WAIT_S)
    except subprocess.TimeoutExpired:
        # Not yet reaped, so its PID cannot have been reused.
        proc.kill()
        try:
            proc.wait(timeout=CLEANUP_WAIT_S)
        except subprocess.TimeoutExpired:
            return f"worker {proc.pid} could not be reaped; it never received go"
    return None


def _discard(run_dir: Path, proc: Optional[subprocess.Popen[bytes]], reason: str) -> str:
    """Remove the record and reap the worker; return the reason with any notes."""
    try:
        (run_dir / jobs.JOB_FILE).unlink()
    except FileNotFoundError:
        pass
    except OSError as exc:
        reason = f"{reason}; cannot remove {jobs.JOB_FILE}: {exc}"
    # Always reached, so the worker is reaped even when the record stays.
    if proc is not None:
        note = _reap(proc)
        if note is not None:
            reason = f"{reason}; {note}"
    return reason


def _close(fds: dict[str, int], *names: str) -> None:
    for name in names:
        fd = fds.pop(name, None)
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)


def _above_stdio(fd: int) -> int:
    """Return ``fd``, or a non-inheritable duplicate above 2 that replaces it.

    A caller that closed stdin, stdout or stderr leaves that number free for
    a pipe end, and Popen's set-up of the worker's own stdin, stdout and
    stderr would then overwrite it in the child. The original is closed only
    after the duplicate exists, so a failure leaves it for the caller's cleanup.
    """
    if fd > 2:  # noqa: PLR2004 - stdin, stdout and stderr are 0 to 2
        return fd
    moved = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 3)
    os.close(fd)
    return moved


def launch(argv: Sequence[str], command: str) -> Launched:
    """Create the run directory, start the worker, record the job and release it.

    :param argv: The caller's arguments, subcommand first.
    :param command: ``ask`` or ``review``.
    :returns: The job id and run directory.
    :raises LaunchError: If any step fails; the worker is then reaped, no
        ``job.json`` remains and agy never started.
    """
    # Housekeeping, as in every foreground run; a failure never blocks.
    with contextlib.suppress(OSError, fsafe.UnsafePathError):
        runner.prune_runs()
    try:
        run_dir = runner.create_run_dir()
    except (OSError, fsafe.UnsafePathError) as exc:
        raise LaunchError(str(exc)) from exc
    # Ignored, not handled: until the id is printed, a signal must not leave
    # a running worker whose id nobody received.
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, signal.SIG_IGN)
    fds: dict[str, int] = {}
    proc: Optional[subprocess.Popen[bytes]] = None
    try:
        fds["go_r"], fds["go_w"] = os.pipe()
        fds["ready_r"], fds["ready_w"] = os.pipe()
        for name in list(fds):
            fds[name] = _above_stdio(fds[name])
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_APPEND
        err_fd = os.open(run_dir / jobs.STDERR_FILE, flags, 0o600)
        try:
            proc = subprocess.Popen(
                _worker_command(argv, run_dir, fds["go_r"], fds["ready_w"]),
                stdin=subprocess.DEVNULL,
                stdout=err_fd,
                stderr=err_fd,
                start_new_session=True,
                close_fds=True,
                pass_fds=(fds["go_r"], fds["ready_w"]),
            )
        finally:
            os.close(err_fd)
        deadline = time.monotonic() + LAUNCH_DEADLINE_S
        # Only the worker may hold these ends, or end-of-file never arrives.
        _close(fds, "go_r", "ready_w")
        _await_ready(fds["ready_r"], min(READY_WAIT_S, deadline - time.monotonic()))
        ps_budget = min(PS_MAX_S, deadline - time.monotonic())
        if ps_budget <= 0:
            msg = "the launch deadline passed"
            raise LaunchError(msg)  # noqa: TRY301 - handled below, with cleanup
        started = runner.process_start(proc.pid, ps_budget)
        if started is None:
            msg = "the worker exited before it could be recorded"
            raise LaunchError(msg)  # noqa: TRY301
        jobs.write_record(run_dir, command, proc.pid, started)
        if time.monotonic() > deadline:
            msg = "the launch deadline passed"
            raise LaunchError(msg)  # noqa: TRY301
        # Cannot block: the pipe is empty and the line is 3 bytes.
        os.write(fds["go_w"], b"go\n")
    except (OSError, subprocess.TimeoutExpired, fsafe.UnsafePathError, LaunchError) as exc:
        reason = exc.reason if isinstance(exc, LaunchError) else f"cannot start the job: {exc}"
        # Closing go first lets a waiting worker see end-of-file and leave.
        _close(fds, "go_w", "go_r", "ready_r", "ready_w")
        reason = _discard(run_dir, proc, reason)
        raise LaunchError(reason, run_dir) from exc
    finally:
        _close(fds, "go_w", "go_r", "ready_r", "ready_w")
    return Launched(run_dir.name, run_dir)
