"""Detached job records: ids, validation and state.

A job is its run directory. The launcher writes ``job.json`` once the worker
is ready, and the worker writes ``job-result.json`` when it finishes; that
file's presence is what makes a job done, and ``cancel`` asks the worker to
stop by creating ``job.cancel`` (spec "Detached jobs").
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from agy_hp import contract, fsafe, runner

JOB_FILE = "job.json"
RESULT_FILE = "job-result.json"
LOCK_FILE = "job.lock"
CANCEL_FILE = "job.cancel"
STDERR_FILE = "job-stderr.txt"
JOB_MAX_BYTES = 4 * 1024
RESULT_MAX_BYTES = 1024 * 1024
PS_TIMEOUT_S = 5.0
POLL_S = 0.5
COMMANDS = ("ask", "review")
# [0-9] rather than \d, which also matches non-ASCII digits.
JOB_ID_RE = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}")
LOST_REASON = "the job's wrapper exited without a result"
MALFORMED_REASON = "the job's result file is malformed"
_JOB_KEYS = frozenset({"schema", "jobId", "command", "pid", "pidStart", "createdAt"})


class NoSuchJob(Exception):  # noqa: N818 - contract name, not an error suffix
    """A job id that names no valid job; reported as ``usage-error``."""


@dataclass(frozen=True)
class JobRecord:
    """A validated ``job.json``."""

    job_id: str
    command: str
    pid: int
    pid_start: str
    run_dir: Path


@dataclass(frozen=True)
class JobState:
    """A job's state (``running``, ``done`` or ``lost``) and its result object."""

    state: str
    result: dict[str, object]


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _real_user_dir(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()


def job_dir(job_id: str) -> Path:
    """Return the run directory a job id names, without touching the disk.

    :param job_id: The id printed at launch.
    :returns: The directory path.
    :raises NoSuchJob: If ``job_id`` does not match the job id pattern.
    """
    if not JOB_ID_RE.fullmatch(job_id):
        msg = f"not a job id: {job_id}"
        raise NoSuchJob(msg)
    return runner.runs_root() / job_id


def _parse_record(raw: bytes, job_id: str, run_dir: Path) -> Optional[JobRecord]:
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != _JOB_KEYS:
        return None
    pid, pid_start = data["pid"], data["pidStart"]
    valid = (
        _is_int(data["schema"])
        and data["schema"] == 1
        and data["jobId"] == job_id
        and data["command"] in COMMANDS
        and _is_int(pid)
        and pid > 1
        and isinstance(pid_start, str)
        and bool(pid_start)
        and isinstance(data["createdAt"], str)
    )
    return JobRecord(job_id, data["command"], pid, pid_start, run_dir) if valid else None


def read_record(job_id: str) -> JobRecord:
    """Read and validate a job's ``job.json``.

    :param job_id: The id printed at launch.
    :returns: The record.
    :raises NoSuchJob: If the id, directory or record is missing or invalid.
    """
    path = job_dir(job_id)
    missing = f"no such job: {job_id}"
    if not (_real_user_dir(runner.runs_root()) and _real_user_dir(path)):
        raise NoSuchJob(missing)
    invalid = f"invalid job record: {job_id}"
    try:
        raw = fsafe.read_private_file(path / JOB_FILE, max_bytes=JOB_MAX_BYTES)
    except (fsafe.UnsafePathError, OSError) as exc:
        raise NoSuchJob(invalid) from exc
    if raw is None:
        raise NoSuchJob(missing)
    record = _parse_record(raw, job_id, path)
    if record is None:
        raise NoSuchJob(invalid)
    return record


def write_record(run_dir: Path, command: str, pid: int, pid_start: str) -> None:
    """Write ``job.json`` atomically and privately.

    :param run_dir: The job's run directory.
    :param command: ``ask`` or ``review``.
    :param pid: The worker's PID.
    :param pid_start: The worker's start time from :func:`runner.process_start`.
    """
    data = {
        "schema": 1,
        "jobId": run_dir.name,
        "command": command,
        "pid": pid,
        "pidStart": pid_start,
        "createdAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    fsafe.atomic_write(run_dir / JOB_FILE, (json.dumps(data) + "\n").encode())


def _valid_exit(status: object, code: object) -> bool:
    if not _is_int(code) or not isinstance(status, str) or status == "running":
        return False
    if status == "interrupted":
        return code in contract.SIGNAL_EXIT.values()
    return contract.STATUS_EXIT.get(status) == code


def _read_result(run_dir: Path) -> tuple[bool, Optional[dict[str, object]]]:
    """Return ``(present, result)``; ``result`` is ``None`` when present but malformed."""
    try:
        raw = fsafe.read_private_file(run_dir / RESULT_FILE, max_bytes=RESULT_MAX_BYTES)
    except (fsafe.UnsafePathError, OSError):
        return True, None
    if raw is None:
        return False, None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return True, None
    if (
        not isinstance(data, dict)
        or not set(data) >= contract.CONTRACT_KEYS
        or not _valid_exit(data["status"], data["exitCode"])
    ):
        return True, None
    return True, data


def _synthetic(status: str, run_dir: Path, reason: Optional[str]) -> dict[str, object]:
    return contract.to_json(contract.Result(status, reason=reason, run_dir=str(run_dir)))


def job_state(record: JobRecord, ps_timeout_s: float = PS_TIMEOUT_S) -> JobState:
    """Work out a job's state from its files and its worker's process.

    :param record: A validated record.
    :param ps_timeout_s: Upper bound for the ``ps`` query; at 0 or below no
        query runs and a job without a result counts as running.
    :returns: The state; ``result`` is the stored object for a valid
        ``done`` job, otherwise a synthesised contract object.
    """
    present, stored = _read_result(record.run_dir)
    if not present:
        # Without the start time the reader cannot claim the job is lost,
        # which is final, so an unknown start time counts as running.
        started: Optional[str] = record.pid_start
        if ps_timeout_s > 0:
            try:
                started = runner.process_start(record.pid, ps_timeout_s)
            except (subprocess.TimeoutExpired, OSError):
                started = record.pid_start
        if started == record.pid_start:
            return JobState("running", _synthetic("running", record.run_dir, None))
        # The worker may have finished between the two reads.
        present, stored = _read_result(record.run_dir)
        if not present:
            return JobState("lost", _synthetic("error", record.run_dir, LOST_REASON))
    if stored is None:
        return JobState("done", _synthetic("error", record.run_dir, MALFORMED_REASON))
    return JobState("done", stored)


def wait_all(records: list[JobRecord], budget_s: float) -> list[JobState]:
    """Poll until no job is running or ``budget_s`` seconds pass.

    Each ``ps`` query is capped by the time left, so the whole wait stays
    within the budget plus local file reads, however many jobs there are.

    :param records: The jobs to watch.
    :param budget_s: The longest wait.
    :returns: The last state of each job, in order.
    """
    deadline = time.monotonic() + budget_s
    while True:
        states = [job_state(r, min(PS_TIMEOUT_S, deadline - time.monotonic())) for r in records]
        remaining = deadline - time.monotonic()
        if all(s.state != "running" for s in states) or remaining <= 0:
            return states
        time.sleep(min(POLL_S, remaining))


def request_cancel(record: JobRecord) -> None:
    """Create ``job.cancel``; an existing entry means it was already requested.

    Nothing here signals a process: the worker, which owns agy, acts on the
    file (spec decision "Cancel by request file").

    :param record: The job.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        fd = os.open(record.run_dir / CANCEL_FILE, flags, 0o600)
    except FileExistsError:
        return
    os.close(fd)


def cancel_requested(run_dir: Path) -> bool:
    """Report whether a cancel was requested; any entry by that name counts.

    :param run_dir: The job's run directory.
    :returns: ``True`` when ``job.cancel`` exists, even as a dangling symlink.
    """
    return os.path.lexists(run_dir / CANCEL_FILE)


def list_entry(record: JobRecord, state: JobState) -> dict[str, object]:
    """Return one ``jobs`` entry of the ``status``/``wait`` object.

    :param record: The job.
    :param state: Its state.
    :returns: ``{"jobId", "state", "result"}``.
    """
    result = None if state.state == "running" else state.result["status"]
    return {"jobId": record.job_id, "state": state.state, "result": result}


def jobs_object(
    status: str, exit_code: int, reason: Optional[str], entries: list[dict[str, object]]
) -> dict[str, object]:
    """Return the ``status``/``wait`` output object.

    :param status: ``ok``, ``running``, ``usage-error`` or ``interrupted``.
    :param exit_code: The process exit code.
    :param reason: Why the status is not ``ok``, or ``None``.
    :param entries: One :func:`list_entry` per job; empty on errors.
    :returns: The object with exactly ``status``, ``exitCode``, ``reason``, ``jobs``.
    """
    return {"status": status, "exitCode": exit_code, "reason": reason, "jobs": entries}


_FDS_RE = re.compile(r"([0-9]+),([0-9]+)")
_READABLE = (os.O_RDONLY, os.O_RDWR)
_WRITABLE = (os.O_WRONLY, os.O_RDWR)


class ClaimError(Exception):
    """The worker may not take this job; it exits 2 without writing a result."""


def _parse_fds(text: str) -> tuple[int, int]:
    match = _FDS_RE.fullmatch(text)
    if match is None:
        msg = f"--job-fds must be two descriptors, GO,READY: {text}"
        raise ClaimError(msg)
    fds = int(match.group(1)), int(match.group(2))
    if fds[0] == fds[1]:
        msg = f"--job-fds names one descriptor for both GO and READY: {text}"
        raise ClaimError(msg)
    # Checked here, before job.lock exists, so a misdirected descriptor leaves
    # the directory claimable by the launcher's real worker.
    for fd, wanted, role in ((fds[0], _READABLE, "GO"), (fds[1], _WRITABLE, "READY")):
        try:
            mode = os.fstat(fd).st_mode
            access = fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE
        except OSError as exc:
            msg = f"--job-fds names a closed descriptor: {fd}"
            raise ClaimError(msg) from exc
        if not stat.S_ISFIFO(mode):
            msg = f"--job-fds descriptor {fd} is not a pipe"
            raise ClaimError(msg)
        if access not in wanted:
            direction = "readable" if wanted is _READABLE else "writable"
            msg = f"--job-fds {role} descriptor {fd} is not {direction}"
            raise ClaimError(msg)
    return fds


def _read_line(fd: int, limit: int = 16) -> bytes:
    data = b""
    while not data.endswith(b"\n") and len(data) < limit:
        chunk = os.read(fd, limit - len(data))
        if not chunk:
            break
        data += chunk
    return data


def claim(job_dir_text: str, fds_text: str) -> Path:
    """Claim a job for this worker and wait for the launcher's ``go``.

    The claim (an exclusive ``job.lock``) comes before ``ready``, so only one
    worker can ever report ready for a directory.

    :param job_dir_text: The ``--job`` value.
    :param fds_text: The ``--job-fds`` value, ``GO,READY``.
    :returns: The claimed run directory.
    :raises ClaimError: If the directory or descriptors are unusable, the job
        is already claimed, or the launcher gave up.
    """
    go_fd, ready_fd = _parse_fds(fds_text)
    path = Path(job_dir_text)
    root = runner.runs_root()
    if path != root / path.name or not JOB_ID_RE.fullmatch(path.name):
        msg = f"--job must name a run directory under {root}"
        raise ClaimError(msg)
    if not (_real_user_dir(root) and _real_user_dir(path)):
        msg = f"{path} is not a user-owned run directory"
        raise ClaimError(msg)
    if os.path.lexists(path / RESULT_FILE):
        msg = f"{path} already holds a result"
        raise ClaimError(msg)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        os.close(os.open(path / LOCK_FILE, flags, 0o600))
    except FileExistsError as exc:
        msg = f"{path} is already claimed by another worker"
        raise ClaimError(msg) from exc
    except OSError as exc:
        msg = f"cannot claim {path}: {exc}"
        raise ClaimError(msg) from exc
    try:
        os.write(ready_fd, b"ready\n")
    except OSError as exc:
        msg = f"cannot report ready: {exc}"
        raise ClaimError(msg) from exc
    finally:
        os.close(ready_fd)
    try:
        line = _read_line(go_fd)
    except OSError as exc:
        msg = f"cannot read go: {exc}"
        raise ClaimError(msg) from exc
    finally:
        os.close(go_fd)
    if line != b"go\n":
        msg = "the launcher gave up before the job started"
        raise ClaimError(msg)
    return path
