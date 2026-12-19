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
    from collections.abc import Mapping
    from pathlib import Path

WATCHDOG_GRACE_S = 30
TERM_GRACE_S = 5.0
# Bounds the leftover-process sweep's ps snapshot and lsof listing.
SWEEP_QUERY_TIMEOUT_S = 10.0
# How long each wait for agy lasts before recorded signals are checked.
WAIT_SLICE_S = 0.1
RUN_NAME_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{8}$")
PROMPT_CAP_BYTES = 100 * 1024
PRUNE_AGE_S = 7 * 86400
# Kept well under PRUNE_AGE_S so pruning can never remove a live run.
MAX_TIMEOUT_S: int = 86400
# The CLI's default --timeout. With WATCHDOG_GRACE_S the agy phase ends
# within 570 s, inside a 600 s caller limit such as Claude Code's Bash cap.
DEFAULT_TIMEOUT_S: int = 540
# agy reports authentication failures as model errors (spec fact 6). These
# are searched in agy.log as well as in the answer and stderr.
MODEL_ERROR_SIGNATURES: tuple[str, ...] = (
    "plan model not specified",
    "is not recognized as a known model",
    "timed out waiting for available models",
)
# The rest are searched only in the answer and stderr. agy.log says "You are
# not logged into Antigravity" at every start when an AGY_BIN wrapper
# authenticates another way, so a log match would make every failure not-ready.
AUTH_SIGNATURES: tuple[str, ...] = (
    "authentication required",
    "not logged in",
    "permission_denied",
    *MODEL_ERROR_SIGNATURES,
)
# agy's last stderr line on a failed run: "AGY_ERROR: " and a JSON object.
AGY_ERROR_PREFIX = "AGY_ERROR: "
# Longest agy error text quoted in a reason. An API error carries the whole
# request URL before its cause, so a clipped text keeps both ends.
AGY_DETAIL_CAP = 400

# Indirections so tests can observe signals without patching os globally.
_kill = os.kill
_killpg = os.killpg


class RunRefused(Exception):  # noqa: N818 - contract name, not an error suffix
    """Raised before agy starts when a run must not proceed.

    :param status: Contract status (``not-ready``, ``usage-error``).
    :param reason: Human-readable cause.
    :param version: The agy version already read, when the refusal follows it.
    """

    def __init__(self, status: str, reason: str, version: Optional[str] = None) -> None:
        """Store the contract status, the human-readable reason and the version."""
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.version = version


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
    # Set by a job's worker: the run directory the launcher created, and the
    # check for a cancel request (spec "Detached jobs").
    run_dir: Optional[Path] = None
    cancel_requested: Optional[Callable[[], bool]] = None
    # agy's whole environment; None inherits the wrapper's. Only the commands
    # profile sets it (commands spec "Launch").
    env: Optional[dict[str, str]] = None
    # A commands-profile run, which needs a binary validated for the profile.
    commands: bool = False


@dataclass(frozen=True)
class ProcessOutcome:
    """How the agy process ended."""

    returncode: Optional[int]
    timed_out: bool
    signal_received: Optional[int]
    elapsed_s: float
    # True when the termination came from a cancel request, not a signal.
    cancelled: bool = False
    # False when the run ended at the check before agy starts, so no agy ran.
    agy_started: bool = True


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

    The overlay goes by path to ``overlay.json`` in the run directory: with
    case-variant denies it can exceed the platform's argv limits (macOS
    ARG_MAX is 1 MiB in total, Linux allows 128 KiB per argument).

    :param req: The run request.
    :param run_dir: Run directory (for the overlay, log file and schema snapshot).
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
        str(run_dir / "overlay.json"),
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


def answer_text(stream: events.Stream, *, schema: bool) -> str:
    """Return the run's answer text.

    With a schema, agy's ``structured_output`` object is the answer when
    present: ``response`` can wrap the same JSON in prose, which would fail
    the JSON check although agy produced a conforming object.

    :param stream: The parsed stream.
    :param schema: Whether the run passed ``--json-schema``.
    :returns: The answer, or ``""`` when there is no result event.
    """
    if schema and stream.structured_output is not None:
        return json.dumps(stream.structured_output, ensure_ascii=False)
    return stream.result_text or ""


def check_version(agy: locate.Resolved, *, validation: bool = False, commands: bool = False) -> str:
    """Return agy's version once it is new enough and validated.

    :param agy: The binary.
    :param validation: Whether the run is a validation probe, which runs
        versions that are not validated yet.
    :param commands: Whether the run uses the commands profile, which also
        needs the binary validated for that profile.
    :returns: The version.
    :raises locate.LocateError: If the version cannot be read.
    :raises RunRefused: If the version is below the floor or not validated.
    :raises OSError: If the binary cannot be fingerprinted, for example
        while agy replaces it during an update.
    """
    version = locate.read_version(agy.path)
    if not locate.meets_floor(version):
        msg = f"agy {version} is older than {locate.MIN_VERSION_TEXT}; run `agy update`"
        raise RunRefused("not-ready", msg, version)  # noqa: EM101
    if validation:
        return version
    fp = locate.fingerprint(agy.path, version)
    if not locate.is_supported(fp):
        msg = f"agy {version} {locate.NOT_VALIDATED_MARKER}; {locate.VALIDATE_HINT}"
        raise RunRefused("not-ready", msg, version)  # noqa: EM101
    if commands and not locate.commands_supported(fp):
        msg = (
            f"the commands profile {locate.NOT_VALIDATED_MARKER} on agy {version}; "
            f"{locate.VALIDATE_HINT}"
        )
        raise RunRefused("not-ready", msg, version)  # noqa: EM101
    return version


def run_agy(req: RunRequest) -> RunResult:
    """Run agy once.

    :param req: The run request.
    :returns: The run result.
    :raises locate.LocateError: If the version cannot be read.
    :raises RunRefused: If the prompt is oversized, the timeout is out of
        range, or the version is below the floor or not validated.
    :raises fsafe.UnsafePathError: If the cache or run root is unsafe.
    :raises events.StreamError: If agy's event stream cannot be parsed.
    """
    oversize = prompt_size_error(req.prompt)
    if oversize is not None:
        raise RunRefused("usage-error", oversize)  # noqa: EM101
    bad_timeout = timeout_error(req.timeout_s)
    if bad_timeout is not None:
        raise RunRefused("usage-error", bad_timeout)  # noqa: EM101
    version = check_version(req.agy, validation=req.validation, commands=req.commands)
    # Signals are held while the directory is created and handed over, so an
    # interruption is never reported without the run directory it belongs to.
    held = signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGTERM})
    try:
        run_dir = req.run_dir if req.run_dir is not None else create_run_dir()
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
    outcome = _run_process(
        argv,
        req.workdir,
        run_dir,
        req.timeout_s + WATCHDOG_GRACE_S,
        req.cancel_requested,
        req.env,
    )
    stream = events.parse_stream(_read(run_dir / "events.jsonl"))
    text = answer_text(stream, schema=req.schema is not None)
    # result.md is left to the caller: the CLI writes it only after its
    # post-run read check, so a withheld answer never reaches the disk.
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


def _ignore_signals() -> None:
    # Termination is bounded (TERM_GRACE_S), so a second Ctrl-C must not
    # abandon a half-killed process tree.
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, signal.SIG_IGN)


# Recorded in _run_process's pending list in place of a signal number.
_CANCEL_MARKER = -1


def _settle(pending: list[int]) -> tuple[Optional[int], bool]:
    """Decide what ended the run from the first recorded entry, then clear the list.

    Signals are ignored first, so a later one cannot change the decision; it
    is dropped like a second Ctrl-C.

    :param pending: Recorded signals and cancel markers, in arrival order.
    :returns: ``(signal_received, cancelled)``; ``(None, False)`` when nothing
        was recorded, which means the watchdog fired.
    """
    _ignore_signals()
    first = pending[0] if pending else None
    pending.clear()
    if first == _CANCEL_MARKER:
        return signal.SIGTERM, True
    return first, False


def _cancel_asked(cancel_requested: Optional[Callable[[], bool]]) -> bool:
    """Call the cancel hook; a hook that raises counts as no request.

    An exception here would unwind past ``terminate_tree`` and orphan agy,
    while agy left running is still bounded by the watchdog.
    """
    if cancel_requested is None:
        return False
    try:
        return cancel_requested()
    except Exception:  # noqa: BLE001 - any failure must leave agy under the watchdog
        return False


def _run_process(  # noqa: PLR0913, PLR0917 - the argument list mirrors the process launch inputs
    argv: list[str],
    cwd: Path,
    run_dir: Path,
    watchdog_s: float,
    cancel_requested: Optional[Callable[[], bool]] = None,
    env: Optional[dict[str, str]] = None,
) -> ProcessOutcome:
    """Start agy in its own session and wait, terminating it on timeout or signal.

    stdout (stream-json events) and stderr go straight to files so a
    surviving descendant can never block the wrapper on a pipe.

    A cancel request found before agy starts keeps it from starting; one found
    while it runs acts exactly like a SIGTERM recorded at that moment. Once agy
    has exited, requests are no longer read. A check that raises counts as
    no request.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    out_fd = os.open(run_dir / "events.jsonl", flags, 0o600)
    err_fd = os.open(run_dir / "stderr.txt", flags, 0o600)
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    # While agy may be running, signals are only recorded: a handler that
    # raised could unwind past terminate_tree and orphan agy, whether it
    # landed while Popen ran, as a timeout was being handled or as a second
    # Ctrl-C. The wait is sliced so a recorded signal is acted on promptly.
    # Blocking signals instead (pthread_sigmask) would hand the mask to agy.
    # A cancel request is recorded as a marker in the same list, so whichever
    # of a signal and the request was appended first is pending[0]. Deciding
    # that after the loop, not at append time, leaves no window in which a
    # handler could run between a check and the append.
    pending: list[int] = []
    start = time.monotonic()
    try:
        for sig in previous:
            signal.signal(sig, lambda signum, _frame: pending.append(signum))
        if _cancel_asked(cancel_requested):
            # The loop's rule applies before agy starts too: a signal recorded
            # while the hook ran came first and is reported instead of the
            # request. Either way agy never starts, and the signal is not
            # raised again by the finally below.
            pending.append(_CANCEL_MARKER)
            received, cancelled = _settle(pending)
            return ProcessOutcome(
                None, False, received, 0.0, cancelled=cancelled, agy_started=False
            )
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=out_fd,
            stderr=err_fd,
            start_new_session=True,
            env=env,
        )
        deadline = time.monotonic() + watchdog_s
        while not pending and proc.returncode is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=min(WAIT_SLICE_S, remaining))
            if (
                proc.returncode is None
                and not pending
                and _cancel_asked(cancel_requested)
                # agy may have exited while the request was being read; a job
                # that finishes first keeps its own result.
                and proc.poll() is None
            ):
                pending.append(_CANCEL_MARKER)
        if not pending and proc.returncode is not None:
            return ProcessOutcome(proc.returncode, False, None, time.monotonic() - start)
        # A signal recorded up to this point wins over the timeout.
        received, cancelled = _settle(pending)
        # A reaped agy is not signalled: its PID and group id may be reused.
        if proc.returncode is None:
            terminate_tree(proc)
        return ProcessOutcome(
            proc.returncode,
            received is None,
            received,
            time.monotonic() - start,
            cancelled=cancelled,
        )
    finally:
        os.close(out_fd)
        os.close(err_fd)
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        # A signal no outcome reported (Popen raised, or agy had already
        # exited) goes to the caller's own handler instead of being lost.
        # Only a real signal is re-raised, never the cancel marker.
        if pending and pending[0] != _CANCEL_MARKER:
            signal.raise_signal(pending[0])


def _ps_env() -> dict[str, str]:
    """Return an environment that makes ``ps`` print ``lstart`` identically everywhere.

    A start time is stored by one process and compared by another, possibly under
    a different locale or timezone, which would otherwise read as a lost job.
    """
    return {**os.environ, "LC_ALL": "C", "TZ": "UTC0"}


def _normalize(lstart: str) -> str:
    return " ".join(lstart.split())


def _proc_state(
    pid: int, timeout_s: Optional[float] = None, *, strict: bool = False
) -> Optional[tuple[str, str]]:
    """Return ``(stat, lstart)`` for ``pid``, or ``None`` if it is gone.

    v1 call sites pass no timeout and keep their behaviour, treating any
    nonzero exit as gone; job code bounds the query and sets ``strict``.

    :param strict: Raise :class:`OSError` unless ``ps`` succeeds or reports an
        absent pid, which is exit 1 with empty stdout and stderr. A signal, any
        other nonzero exit or stderr output marks a failed query instead.
    """
    proc = subprocess.run(
        ["ps", "-o", "stat=,lstart=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout_s,
        env=_ps_env(),
    )
    # Only the exact absent-pid shape counts as gone: a signal-killed ps or any
    # other failure must not make a live job look lost.
    absent = proc.returncode == 1 and not proc.stdout.strip() and not proc.stderr.strip()
    if strict and proc.returncode != 0 and not absent:
        detail = proc.stderr.strip()
        message = f"ps failed (exit {proc.returncode})" + (f": {detail}" if detail else "")
        raise OSError(message)
    line = proc.stdout.strip()
    if proc.returncode != 0 or not line:
        return None
    state, _, lstart = line.partition(" ")
    return state, _normalize(lstart)


def process_start(pid: int, timeout_s: float) -> Optional[str]:
    """Return ``pid``'s start time as ``ps`` reports it, or ``None`` if it is gone.

    A zombie counts as gone: it can no longer act on a job.

    :param pid: Process id.
    :param timeout_s: Upper bound for the ``ps`` query.
    :returns: The normalised start time, or ``None``.
    :raises subprocess.TimeoutExpired: If ``ps`` does not finish in time.
    :raises OSError: If ``ps`` cannot be started or the query fails, which
        is not the same as the pid being absent.
    """
    state = _proc_state(pid, timeout_s, strict=True)
    if state is None or state[0].startswith("Z"):
        return None
    return state[1]


def _snapshot_tree(root: int) -> dict[int, str]:
    """Map every process in ``root``'s descendant tree (and root) to its start time."""
    proc = subprocess.run(
        ["ps", "-A", "-o", "pid=,ppid=,lstart="],
        capture_output=True,
        text=True,
        check=False,
        env=_ps_env(),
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
    remaining = _wait_for_exit(tree)
    _signal_group(proc.pid, signal.SIGKILL)
    for pid, started in remaining.items():
        _signal_pid(pid, started, signal.SIGKILL)
    proc.wait()


def _started_at() -> Optional[dict[int, str]]:
    """Map every process to its start time, or return ``None`` when ``ps`` fails."""
    try:
        proc = subprocess.run(
            ["ps", "-A", "-o", "pid=,lstart="],
            capture_output=True,
            text=True,
            check=False,
            timeout=SWEEP_QUERY_TIMEOUT_S,
            env=_ps_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    started: dict[int, str] = {}
    for line in proc.stdout.splitlines():
        parts = line.split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():  # noqa: PLR2004
            started[int(parts[0])] = _normalize(parts[1])
    return started


# How lsof prints the bytes below 0x20 that it does not print in caret form.
_LSOF_ESCAPES = {0x08: "\\b", 0x09: "\\t", 0x0A: "\\n", 0x0C: "\\f", 0x0D: "\\r"}
_BACKSLASH = 0x5C
_CARET = 0x5E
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
        lsof prints in caret form or a literal ``^``: lsof prints byte 0x01 and
        the two characters ``^A`` alike, so either one in the path could match
        a look-alike directory.
    """
    out: list[str] = []
    for byte in os.fsencode(path):
        if byte == _BACKSLASH:
            out.append("\\\\")
        elif byte in _LSOF_ESCAPES:
            out.append(_LSOF_ESCAPES[byte])
        elif byte < _FIRST_PRINTABLE or byte in (_LAST_BYTE, _CARET):
            return None
        elif byte < _DEL:
            out.append(chr(byte))
        else:
            out.append(f"\\x{byte:02x}")
    return "".join(out)


def _cwds() -> Optional[list[tuple[int, str]]]:
    """List ``(pid, working directory)`` for this user's processes, or ``None`` when lsof fails."""
    try:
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
    except (OSError, subprocess.TimeoutExpired):
        return None
    # lsof exits 1 when part of its selection found nothing, so the output is
    # read whatever the exit status.
    found: list[tuple[int, str]] = []
    pid: Optional[int] = None
    # lsof escapes a newline in a name, so "\n" is the only record separator;
    # splitlines() would also split at Unicode separators (U+2028, NEL, ...)
    # that a directory name can carry, letting a process forge records.
    for line in proc.stdout.split("\n"):
        if line.startswith("p"):
            value = line[1:]
            # str.isdigit() accepts characters such as "²" that int() rejects.
            pid = int(value) if value.isascii() and value.isdigit() else None
        elif line.startswith("n") and pid is not None:
            found.append((pid, line[1:]))
    return found


def terminate_processes_in(root: Path) -> None:
    """Terminate this user's processes whose working directory is ``root`` or inside it.

    agy runs each command's shell in a process group of its own, so a process
    the shell backgrounds escapes :func:`terminate_tree` once the shell exits;
    its working directory is what still ties it to the run (commands spec
    "Leftover processes"). Only processes that ``ps`` recorded before the
    listing are signalled, each after its start time is checked again.

    :param root: The directory to sweep, a commands run's copy.
    """
    # The parent is resolved and the last component kept as spelled: a process
    # left in the copy could replace the copy by a symbolic link, and following
    # it would aim the sweep at the link's target.
    real = os.path.join(os.path.realpath(root.parent), root.name)  # noqa: PTH118
    # lsof escapes some bytes of the names it prints, so the copy's path is
    # compared in that form; a path lsof would print ambiguously is not swept.
    name = _lsof_name(real)
    if name is None:
        return
    try:
        started = _started_at()
        if started is None:
            return
        cwds = _cwds()
        if cwds is None:
            return
        own = os.getpid()
        selected = {
            pid: started[pid]
            for pid, cwd in cwds
            if (cwd == name or cwd.startswith(name + "/")) and pid in started and pid != own
        }
        for pid, start in selected.items():
            _signal_pid(pid, start, signal.SIGTERM)
        for pid, start in _wait_for_exit(selected).items():
            _signal_pid(pid, start, signal.SIGKILL)
    except Exception:  # noqa: BLE001
        # The copy must still be removed, and its removal ignores errors by
        # contract; a refused signal (PermissionError inside a sandbox), a
        # failed ps or output that does not parse ends the sweep instead of
        # the run. BaseException is left alone so a signal still gets through.
        return


@dataclass(frozen=True)
class Classified:
    """A run mapped onto the result contract."""

    status: str
    reason: Optional[str]
    text: Optional[str]
    denials: list[dict[str, str]]
    signal_received: Optional[int]
    tools_used: list[str]


def prompt_size_error(prompt: str) -> Optional[str]:
    """Return a reason if ``prompt`` exceeds the 100 KiB argv cap.

    The cap stays below Linux's 128 KiB single-argument limit.

    :param prompt: The prompt.
    :returns: ``None`` when it fits.
    """
    size = len(prompt.encode("utf-8"))
    if size <= PROMPT_CAP_BYTES:
        return None
    return f"prompt is {size} bytes; the limit is {PROMPT_CAP_BYTES} bytes (100 KiB)"


def timeout_error(timeout_s: int) -> Optional[str]:
    """Return a reason if ``timeout_s`` is outside 1 to ``MAX_TIMEOUT_S``.

    :param timeout_s: The requested timeout in seconds.
    :returns: ``None`` when it is acceptable.
    """
    if timeout_s < 1:
        return f"timeout is {timeout_s} s; it must be at least 1 s"
    if timeout_s > MAX_TIMEOUT_S:
        return f"timeout is {timeout_s} s; the limit is {MAX_TIMEOUT_S} s (24 h)"
    return None


def _agy_error(stderr: str) -> dict[str, object]:
    """Return the object on agy's last ``AGY_ERROR:`` stderr line.

    :param stderr: agy's stderr.
    :returns: The parsed object, or an empty dict when there is no such line
        or it does not hold a JSON object.
    """
    for line in reversed(stderr.splitlines()):
        if line.startswith(AGY_ERROR_PREFIX):
            try:
                parsed: object = json.loads(line[len(AGY_ERROR_PREFIX) :])
            except (ValueError, RecursionError):
                return {}
            return parsed if isinstance(parsed, dict) else {}
    return {}


def _stderr_error(stderr: str) -> Optional[str]:
    # Every read-only run starts stderr with a --mode plan warning, which
    # says nothing about why the run failed.
    for line in stderr.splitlines():
        text = line.strip()
        if text and not text.startswith(("warning:", AGY_ERROR_PREFIX)):
            return text
    return None


def _clip(text: str) -> str:
    flat = " ".join(text.split())
    if len(flat) <= AGY_DETAIL_CAP:
        return flat
    keep = (AGY_DETAIL_CAP - len(" ... ")) // 2
    return f"{flat[:keep]} ... {flat[-keep:]}"


def agy_failure(result: RunResult) -> Optional[str]:
    """Return agy's own account of why a run failed, naming its log.

    agy states a failure in up to three places, tried in this order: the
    ``error`` of a result event whose status is ``ERROR``, then, after a
    non-zero exit, the ``short_error`` of the ``AGY_ERROR:`` stderr line and
    the first stderr line that is not a warning. The log usually holds the
    cause behind it, such as a network error under an authentication failure.

    :param result: The run result.
    :returns: ``"<agy's error> (see <run dir>/agy.log)"``, or ``None`` when
        agy stated no failure.
    """
    stream = result.stream
    detail: Optional[str] = None
    if stream.result_status == "ERROR" and (stream.result_error or "").strip():
        detail = stream.result_error
    elif result.outcome.returncode not in (None, 0):
        short = _agy_error(result.stderr).get("short_error")
        detail = short if isinstance(short, str) and short.strip() else None
        detail = detail or _stderr_error(result.stderr)
    if detail is None:
        return None
    return f"{_clip(detail)} (see {result.run_dir / 'agy.log'})"


def classify(  # noqa: C901, PLR0911, PLR0912, PLR0915 - one flat decision ladder reads clearest
    result: RunResult,
    *,
    schema: bool,
    timeout_s: int,
    answer_check: Optional[Callable[[object], Optional[str]]] = None,
) -> Classified:
    """Map a finished run onto a contract status.

    Denial detection is informational: ``ok`` means no denial was detected,
    not that none happened. Safety comes from the overlay. ``tools_used`` is
    filled on every path after agy ran, so a caller sees a residual tool
    (spec "Residual risk") even when the run failed.

    :param result: The run result.
    :param schema: Whether ``--schema`` was given.
    :param timeout_s: The run's ``--print-timeout`` in seconds.
    :param answer_check: With ``schema``, called with the parsed answer (``None``
        when it is not JSON); a returned reason makes the run ``error``. Without
        it, the v1 rule applies: the answer must parse as a JSON object.
    :returns: The classification.
    """
    outcome = result.outcome
    used = events.tools_used(result.stream)
    if outcome.signal_received is not None:
        if outcome.cancelled:
            reason = "the job was cancelled"
        elif not outcome.agy_started:
            reason = f"the wrapper received signal {outcome.signal_received} before agy started"
        else:
            reason = f"the wrapper received signal {outcome.signal_received}; agy was terminated"
        return Classified("interrupted", reason, None, [], outcome.signal_received, used)
    if outcome.timed_out:
        reason = f"the wrapper watchdog fired after {timeout_s + WATCHDOG_GRACE_S} s"
        return Classified("timeout", reason, None, [], None, used)
    if outcome.returncode != 0:
        agy_error = _agy_error(result.stderr)
        timeout_reason = f"agy's {timeout_s} s print timeout elapsed"
        if agy_error.get("reason") == "print_timeout":
            return Classified("timeout", timeout_reason, None, [], None, used)
        # Auth is checked next: a late auth failure also exceeds the timeout.
        combined = f"{result.text}\n{result.stderr}".lower()
        log = result.log_text.lower()
        failure = agy_failure(result)
        if any(sig in combined for sig in AUTH_SIGNATURES) or any(
            sig in log for sig in MODEL_ERROR_SIGNATURES
        ):
            cause = f": {failure}" if failure else ""
            reason = (
                f"agy reported an authentication or model problem{cause}; run `agy-hp preflight`"
            )
            return Classified("not-ready", reason, None, [], None, used)
        if outcome.elapsed_s >= timeout_s:
            return Classified("timeout", timeout_reason, None, [], None, used)
        if failure is None:
            reason = f"agy exited {outcome.returncode}; see {result.run_dir / 'agy.log'}"
        else:
            reason = f"agy exited {outcome.returncode}: {failure}"
        return Classified("error", reason, None, [], None, used)
    denied = [{"tool": d.tool, "target": d.target} for d in events.denials(result.stream)]
    text = result.text
    if result.stream.result_text is None or not text.strip():
        # After a denial agy sometimes ends its turn with no answer (spec
        # fact 11); naming the denial tells the caller why. Without one, the
        # v1 reasons stand.
        failure = agy_failure(result)
        if failure is not None and (denied or result.stream.result_text is not None):
            reason = f"agy run failed: {failure}"
        elif denied:
            reason = f"agy stopped after a denied tool ({denied[0]['target']}) without an answer"
        elif result.stream.result_text is None:
            reason = "agy produced no result event"
        else:
            reason = "agy returned an empty answer"
        return Classified("error", reason, None, denied, None, used)
    if schema:
        try:
            parsed: object = json.loads(text)
        except (ValueError, RecursionError):
            parsed = None
        if answer_check is not None:
            problem = answer_check(parsed)
            if problem is not None:
                return Classified("error", problem, None, [], None, used)
        elif not isinstance(parsed, dict):
            reason = "agy's output is not a JSON object (schema-invalid)"
            return Classified("error", reason, None, [], None, used)
    if denied:
        reason = "a tool was denied; the answer may be incomplete"
        return Classified("denied", reason, text, denied, None, used)
    return Classified("ok", None, text, [], None, used)


def write_result_json(run_dir: Path, payload: dict[str, object]) -> None:
    """Write ``result.json`` atomically and privately.

    :param run_dir: The run directory.
    :param payload: The JSON result object.
    """
    fsafe.atomic_write(run_dir / "result.json", (json.dumps(payload, indent=2) + "\n").encode())


def prune_runs(now: Optional[float] = None) -> int:
    """Remove run directories older than seven days.

    Only real, user-owned, run-pattern directories directly under a real,
    user-owned run root are removed, and only when ``shutil.rmtree`` resists
    symlink attacks on this platform (:func:`fsafe.prunable_cache`). A run
    whose copy a command made unremovable by its mode bits is removed too
    (:func:`fsafe.remove_tree`).

    :param now: Current time; defaults to ``time.time()``.
    :returns: Number of directories removed.
    """
    if not fsafe.prunable_cache():
        return 0
    current = time.time() if now is None else now
    return fsafe.prune_dirs(runs_root(), RUN_NAME_RE, PRUNE_AGE_S, current)
