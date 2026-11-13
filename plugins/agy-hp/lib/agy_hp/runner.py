"""Run agy under an overlay with a private run directory and a bounded lifetime."""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import signal
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Callable, Optional

from agy_hp import events, fsafe, locate

if TYPE_CHECKING:
    from pathlib import Path
    from types import FrameType

WATCHDOG_GRACE_S = 30
TERM_GRACE_S = 5.0
RUN_NAME_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{8}$")

# Indirections so tests can observe signals without patching os globally.
_kill = os.kill
_killpg = os.killpg


class RunRefused(Exception):  # noqa: N818 - contract name, not an error suffix
    """Raised before agy starts when a run must not proceed.

    :param status: Contract status (``not-ready``, ``usage-error``).
    :param reason: Human-readable cause.
    """

    def __init__(self, status: str, reason: str) -> None:
        """Store the contract status and the human-readable reason."""
        super().__init__(reason)
        self.status = status
        self.reason = reason


class _Interrupted(BaseException):
    """Raised from the signal handler so a blocking wait unwinds promptly."""

    def __init__(self, signum: int) -> None:
        """Remember which signal interrupted the wait."""
        super().__init__(signum)
        self.signum = signum


@dataclass(frozen=True)
class RunRequest:
    """Everything needed for one agy run."""

    agy: locate.Resolved
    overlay: dict[str, object]
    prompt: str
    workdir: Path
    timeout_s: int = 600
    model: Optional[str] = None
    effort: Optional[str] = None
    schema: Optional[bytes] = None
    # Every profile run uses "plan"; only the write probe overrides it.
    mode: str = "plan"
    validation: bool = False
    pre_launch: Optional[Callable[[list[str]], None]] = None
    on_run_dir: Optional[Callable[[Path], None]] = None


@dataclass(frozen=True)
class ProcessOutcome:
    """How the agy process ended."""

    returncode: Optional[int]
    timed_out: bool
    signal_received: Optional[int]
    elapsed_s: float


@dataclass(frozen=True)
class RunResult:
    """A finished run and what it produced."""

    run_dir: Path
    version: str
    argv: list[str]
    outcome: ProcessOutcome
    stream: events.Stream
    # result.response, or "" when agy produced no result event.
    text: str
    stderr: str
    log_text: str


def runs_root() -> Path:
    """Return ``~/.cache/agy-hp/runs``.

    :returns: The run root path.
    """
    return fsafe.cache_root() / "runs"


def create_run_dir() -> Path:
    """Create a fresh private run directory under a verified run root.

    :returns: The new directory.
    :raises fsafe.UnsafePathError: If the cache root or run root is unsafe.
    """
    fsafe.ensure_private_dir(fsafe.cache_root())
    root = fsafe.ensure_private_dir(runs_root())
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    for _ in range(5):
        candidate = root / f"{stamp}-{secrets.token_hex(4)}"
        try:
            candidate.mkdir(mode=0o700)
        except FileExistsError:
            continue
        return candidate
    msg = "could not create a unique run directory"
    raise fsafe.UnsafePathError(msg)


def build_argv(req: RunRequest, run_dir: Path) -> list[str]:
    """Build agy's argv; callers can influence only model, effort and schema.

    :param req: The run request.
    :param run_dir: Run directory (for the log file and schema snapshot).
    :returns: The argv list.
    """
    # A prompt starting with "-" could be read as a flag by agy's parser; a
    # leading newline keeps it a plain value without changing its meaning.
    prompt = "\n" + req.prompt if req.prompt.startswith("-") else req.prompt
    argv = [
        req.agy.path,
        "-p",
        prompt,
        "--settings",
        json.dumps(req.overlay, sort_keys=True),
        "--sandbox",
        "--mode",
        req.mode,
        "--disable-slash-commands",
        "--print-timeout",
        f"{req.timeout_s}s",
        "--log-file",
        str(run_dir / "agy.log"),
        "--output-format",
        "stream-json",
    ]
    if req.model is not None:
        argv += ["--model", req.model]
    if req.effort is not None:
        argv += ["--effort", req.effort]
    if req.schema is not None:
        argv += ["--json-schema", str(run_dir / "schema.json")]
    return argv


def _dump(obj: object) -> bytes:
    return (json.dumps(obj, indent=2, sort_keys=True) + "\n").encode()


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return ""


def run_agy(req: RunRequest) -> RunResult:
    """Run agy once.

    :param req: The run request.
    :returns: The run result.
    :raises locate.LocateError: If the version cannot be read.
    :raises RunRefused: If the version is below the floor or not validated.
    :raises fsafe.UnsafePathError: If the cache or run root is unsafe.
    """
    version = locate.read_version(req.agy.path)
    if not locate.meets_floor(version):
        msg = f"agy {version} is older than {locate.MIN_VERSION_TEXT}; run `agy update`"
        raise RunRefused("not-ready", msg)  # noqa: EM101
    if not req.validation and not locate.is_supported(locate.fingerprint(req.agy.path, version)):
        msg = f"agy {version} has not been validated; run `agy-hp validate`"
        raise RunRefused("not-ready", msg)  # noqa: EM101
    # Signals are held while the directory is created and handed over, so an
    # interruption is never reported without the run directory it belongs to.
    held = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
    try:
        run_dir = create_run_dir()
        if req.on_run_dir is not None:
            req.on_run_dir(run_dir)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)
    argv = build_argv(req, run_dir)
    fsafe.write_new_file(run_dir / "prompt.md", req.prompt.encode())
    fsafe.write_new_file(run_dir / "overlay.json", _dump(req.overlay))
    fsafe.write_new_file(run_dir / "argv.json", _dump([*argv[:2], "@prompt.md", *argv[3:]]))
    if req.schema is not None:
        fsafe.write_new_file(run_dir / "schema.json", req.schema)
    if req.pre_launch is not None:
        req.pre_launch(argv)
    outcome = _run_process(argv, req.workdir, run_dir, req.timeout_s + WATCHDOG_GRACE_S)
    stream = events.parse_stream(_read(run_dir / "events.jsonl"))
    text = stream.result_text or ""
    # The plain answer sits next to the raw events for anyone reading the run directory.
    fsafe.write_new_file(run_dir / "result.md", text.encode())
    return RunResult(
        run_dir=run_dir,
        version=version,
        argv=argv,
        outcome=outcome,
        stream=stream,
        text=text,
        stderr=_read(run_dir / "stderr.txt"),
        log_text=_read(run_dir / "agy.log"),
    )


def _raise_interrupted(signum: int, _frame: Optional[FrameType]) -> None:
    raise _Interrupted(signum)


def _ignore_signals() -> None:
    # Termination is bounded (TERM_GRACE_S), so a second Ctrl-C must not
    # abandon a half-killed process tree.
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, signal.SIG_IGN)


def _run_process(argv: list[str], cwd: Path, run_dir: Path, watchdog_s: float) -> ProcessOutcome:
    """Start agy in its own session and wait, terminating it on timeout or signal.

    stdout (stream-json events) and stderr go straight to files so a
    surviving descendant can never block the wrapper on a pipe.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    out_fd = os.open(run_dir / "events.jsonl", flags, 0o600)
    err_fd = os.open(run_dir / "stderr.txt", flags, 0o600)
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    start = time.monotonic()
    try:
        for sig in previous:
            signal.signal(sig, _raise_interrupted)
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=out_fd,
            stderr=err_fd,
            start_new_session=True,
        )
        try:
            returncode = proc.wait(timeout=watchdog_s)
        except subprocess.TimeoutExpired:
            _ignore_signals()
            terminate_tree(proc)
            return ProcessOutcome(proc.returncode, True, None, time.monotonic() - start)
        except _Interrupted as exc:
            _ignore_signals()
            terminate_tree(proc)
            return ProcessOutcome(proc.returncode, False, exc.signum, time.monotonic() - start)
        return ProcessOutcome(returncode, False, None, time.monotonic() - start)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        os.close(out_fd)
        os.close(err_fd)


def _normalize(lstart: str) -> str:
    return " ".join(lstart.split())


def _proc_state(pid: int) -> Optional[tuple[str, str]]:
    """Return ``(stat, lstart)`` for ``pid``, or ``None`` if it is gone."""
    proc = subprocess.run(
        ["ps", "-o", "stat=,lstart=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    )
    line = proc.stdout.strip()
    if proc.returncode != 0 or not line:
        return None
    state, _, lstart = line.partition(" ")
    return state, _normalize(lstart)


def _snapshot_tree(root: int) -> dict[int, str]:
    """Map every process in ``root``'s descendant tree (and root) to its start time."""
    proc = subprocess.run(
        ["ps", "-A", "-o", "pid=,ppid=,lstart="],
        capture_output=True,
        text=True,
        check=False,
    )
    children: dict[int, list[int]] = {}
    started: dict[int, str] = {}
    for line in proc.stdout.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].isdigit():  # noqa: PLR2004
            continue
        pid, ppid = int(parts[0]), int(parts[1])
        children.setdefault(ppid, []).append(pid)
        started[pid] = _normalize(parts[2])
    tree: dict[int, str] = {}
    stack = [root]
    while stack:
        pid = stack.pop()
        if pid in tree or pid not in started:
            continue
        tree[pid] = started[pid]
        stack.extend(children.get(pid, []))
    return tree


def _alive(pid: int, started: str) -> bool:
    state = _proc_state(pid)
    return state is not None and state[1] == started and not state[0].startswith("Z")


def _signal_pid(pid: int, started: str, sig: int) -> None:
    # Re-read the start time right before signalling: a different start
    # time means the PID now belongs to an unrelated process.
    state = _proc_state(pid)
    if state is None or state[1] != started:
        return
    with contextlib.suppress(ProcessLookupError):
        _kill(pid, sig)


def _signal_group(pgid: int, sig: int) -> None:
    try:
        _killpg(pgid, sig)
    except ProcessLookupError:
        pass
    except PermissionError:
        # macOS reports EPERM, not ESRCH, when the group's only member is the
        # exited but still unreaped leader. Any other EPERM is a real failure.
        state = _proc_state(pgid)
        if state is not None and not state[0].startswith("Z"):
            raise


def terminate_tree(proc: subprocess.Popen[bytes]) -> None:
    """Terminate agy, its process group and its snapshotted descendants.

    agy is reaped only after the group signals: while it is unreaped its
    process-group id cannot be reused, so group signals cannot reach an
    unrelated group.

    :param proc: The running agy process (started with a new session).
    """
    tree = _snapshot_tree(proc.pid)
    _signal_group(proc.pid, signal.SIGTERM)
    for pid, started in tree.items():
        _signal_pid(pid, started, signal.SIGTERM)
    deadline = time.monotonic() + TERM_GRACE_S
    while time.monotonic() < deadline and any(_alive(p, s) for p, s in tree.items()):
        time.sleep(0.1)
    _signal_group(proc.pid, signal.SIGKILL)
    for pid, started in tree.items():
        if _alive(pid, started):
            _signal_pid(pid, started, signal.SIGKILL)
    proc.wait()
