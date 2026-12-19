"""Command-line entry point. It wires the modules together and holds no policy."""

from __future__ import annotations

import argparse
import contextlib
import functools
import json
import os
import signal
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, NoReturn, Optional, cast

from agy_hp import (
    background,
    claude_rules,
    commands_probes,
    config,
    contract,
    events,
    expand,
    fsafe,
    gitdiff,
    guards,
    jobs,
    locate,
    overlay,
    probes,
    readcheck,
    review_schema,
    runner,
    sandbox,
    session_context,
    settings_update,
    translate,
    workcopy,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

REVIEW_PROMPT = (
    "Review the following diff for correctness, edge cases, security issues and style. "
    "Report concrete findings with file paths and line numbers."
)
# Built rather than written literally so this file's own Markdown fence stays intact.
FENCE = "`" * 3
REVIEW_SIZE_HINT = "try a closer --base or fewer or smaller --input files"
# --base is refused together with --staged, so staged mode must not suggest it.
STAGED_REVIEW_SIZE_HINT = "try staging fewer changes or fewer or smaller --input files"
TIMEOUT_HELP = (
    "seconds agy may run, 1 to 86400 (default %(default)s); with the 30 s watchdog "
    "the default ends within a 600 s caller limit, so use --background for longer "
    "runs or when the caller needs a hard bound"
)
BACKGROUND_HELP = (
    "start the run as a detached job, print its id and return; follow it with "
    "status, wait, result and cancel"
)

_LIST_COMMANDS = ("status", "wait")
_JOB_COMMANDS = ("status", "wait", "result", "cancel")
CANCEL_WAIT_S = 15.0
_SIGNALS = {signal.SIGINT, signal.SIGTERM}
NO_REPO_REASON = "the commands profile needs a git repository"
READ_ALL_REASON = "a Claude Read rule denies every path, so agy cannot run commands"
OVERLAY_COMMANDS_REASON = (
    "the commands profile's overlay depends on its copy; read overlay.json in a commands "
    "run's run directory"
)


@dataclass
class _JobSink:
    """Where a job's worker writes its final object instead of stdout."""

    path: Optional[Path] = None


_JOB = _JobSink()
_ALWAYS_JSON = (
    "preflight",
    "validate",
    "config",
    "settings",
    "status",
    "wait",
    "result",
    "cancel",
)


class UsageError(Exception):
    """Bad command-line arguments."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise UsageError(message)


def _parser() -> _Parser:
    parser = _Parser(prog="agy-hp", allow_abbrev=False)
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    # No argparse help on the commands that always print JSON; _dispatch
    # answers -h and --help with a usage-error JSON line.
    for name in ("preflight", "validate"):
        sp = sub.add_parser(name, allow_abbrev=False, add_help=False)
        sp.add_argument("--format", choices=("text", "json"), default="json")
    sp = sub.add_parser("config", allow_abbrev=False, add_help=False)
    sp.add_argument("--triggers", help="comma-separated triggers to turn on, or none")
    # Accepted and ignored: config always prints JSON.
    sp.add_argument("--format", choices=("text", "json"), default="json")
    sp = sub.add_parser("settings", allow_abbrev=False, add_help=False)
    sp.add_argument("--apply", metavar="PLAN_ID")
    # Accepted and ignored: settings always prints JSON.
    sp.add_argument("--format", choices=("text", "json"), default="json")
    for name in _JOB_COMMANDS:
        sp = sub.add_parser(name, allow_abbrev=False, add_help=False)
        # Accepted and ignored: job commands always print JSON.
        sp.add_argument("--format", choices=("text", "json"), default="json")
        if name in _LIST_COMMANDS:
            sp.add_argument("jobs", nargs="+")
        else:
            sp.add_argument("job")
        if name == "wait":
            sp.add_argument(
                "--timeout",
                type=int,
                default=runner.DEFAULT_TIMEOUT_S,
                help="seconds to wait, 1 to 86400 (default %(default)s)",
            )
    for name, default in (("ask", "read-only"), ("review", "sealed"), ("overlay", "read-only")):
        sp = sub.add_parser(name, allow_abbrev=False)
        profile = sp.add_mutually_exclusive_group()
        # review is sealed by default and gets its context from the diff, so
        # it does not offer the commands profile (commands spec "Interface");
        # overlay accepts it only to refuse it with OVERLAY_COMMANDS_REASON.
        choices = overlay.PROFILES if name == "review" else overlay.ASK_PROFILES
        profile.add_argument("--profile", choices=choices, default=default)
        profile.add_argument("--sealed", dest="profile", action="store_const", const="sealed")
        if name == "ask":
            profile.add_argument(
                "--commands", dest="profile", action="store_const", const=overlay.COMMANDS
            )
        if name == "overlay":
            continue
        sp.add_argument("--model")
        sp.add_argument("--effort")
        sp.add_argument("--timeout", type=int, default=runner.DEFAULT_TIMEOUT_S, help=TIMEOUT_HELP)
        sp.add_argument("--schema")
        # None lets the launcher tell an explicit text from an omitted format;
        # the output format itself comes from contract.wants_json.
        sp.add_argument("--format", choices=("text", "json"), default=None)
        sp.add_argument("--background", action="store_true", help=BACKGROUND_HELP)
        sp.add_argument("--input", action="append", default=[])
        sp.add_argument("--job", help=argparse.SUPPRESS)
        sp.add_argument("--job-fds", help=argparse.SUPPRESS)
        if name == "ask":
            sp.add_argument("--prompt-file")
            sp.add_argument("text", nargs="*")
        else:
            # Exclusive in the parser so a background launch refuses the pair
            # at once instead of reporting it as the job's result.
            source = sp.add_mutually_exclusive_group()
            source.add_argument("--base")
            source.add_argument(
                "--staged", action="store_true", help="review only the staged changes"
            )
            sp.add_argument("--focus")
    return parser


@dataclass(frozen=True)
class _Project:
    """Where agy runs (the git top level) and where Claude started."""

    root: Path
    launch_dir: Path
    # False when no git repository contains the launch directory; root is
    # then the launch directory itself.
    in_repo: bool

    def rules(self) -> list[claude_rules.Rule]:
        return claude_rules.load_rules(self.root, launch_dir=self.launch_dir)


def _project() -> _Project:
    start = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd()).resolve()
    top = gitdiff.repo_root(start)
    return _Project(top or start, start, top is not None)


def _launch_check(
    project: _Project,
) -> Callable[[locate.Resolved, Optional[Sequence[str]]], Optional[str]]:
    def check(agy: locate.Resolved, argv: Optional[Sequence[str]]) -> Optional[str]:
        try:
            guards.check_launch(project.rules(), agy, argv)
        except claude_rules.SettingsError as exc:
            return f"Claude settings cannot be read: {exc}"
        except guards.Blocked as exc:
            return exc.reason
        return None

    return check


def _ignore_signals() -> None:
    # Called just before the final output: main's handler would otherwise
    # turn a late SIGINT or SIGTERM into a second line and rewrite the run
    # outcome the first line already reported.
    for s in (signal.SIGINT, signal.SIGTERM):
        signal.signal(s, signal.SIG_IGN)


def _print_final(payload: object) -> None:
    _ignore_signals()
    print(json.dumps(payload))


def _emit(result: contract.Result, as_json: bool, full_text: Optional[str] = None) -> int:
    _ignore_signals()
    if _JOB.path is not None:
        return _write_job_result(_JOB.path, result)
    if as_json:
        print(json.dumps(contract.to_json(result)))
    elif result.status in ("ok", "denied"):
        text = full_text or ""
        sys.stdout.write(text if not text or text.endswith("\n") else text + "\n")
        print(f"[agy-hp] status={result.status} profile={result.profile} run={result.run_dir}")
    else:
        print(f"[agy-hp] status={result.status}: {result.reason}", file=sys.stderr)
    return result.exit_code


def _fail(result: contract.Result, status: str, reason: str, as_json: bool) -> int:
    result.status = status
    result.reason = reason
    return _emit(result, as_json)


def _write_job_result(path: Path, result: contract.Result) -> int:
    payload = (json.dumps(contract.to_json(result)) + "\n").encode()
    try:
        fsafe.atomic_write(path, payload)
    except (OSError, fsafe.UnsafePathError) as exc:
        # The job then reads as lost; job-stderr.txt keeps the cause.
        print(f"[agy-hp] cannot write {path.name}: {exc}", file=sys.stderr)
    return result.exit_code


def _config_object(
    status: str, code: int, reason: Optional[str], path: Optional[Path], triggers: dict[str, bool]
) -> dict[str, object]:
    return {
        "status": status,
        "exitCode": code,
        "reason": reason,
        "path": None if path is None else str(path),
        "triggers": triggers,
    }


def _config_path_or_none() -> Optional[Path]:
    # The error path must print its line even when the path itself is what
    # failed (Path.home() raises without HOME or a passwd entry).
    try:
        return config.config_path()
    except Exception:  # noqa: BLE001 - the JSON contract must hold on every path.
        return None


def _config(args: argparse.Namespace) -> int:
    path = config.config_path()
    status, reason = "ok", None
    # Signals are held from before the write until the line is printed, as in
    # _cancel: an interrupt can then neither leave the temporary file nor skip
    # the directory fsync after the rename, and the line always reports what
    # is on disk. _print_final ignores both signals, so any that arrived in
    # the meantime are discarded when the mask is restored.
    held = signal.pthread_sigmask(signal.SIG_BLOCK, _SIGNALS)
    try:
        try:
            if args.triggers is None:
                triggers = config.read_triggers(path)
            else:
                triggers = config.write_triggers(path, config.parse_list(args.triggers))
        except config.NotDurableError as exc:
            # The rename already happened, so the written settings are what
            # every reader now sees.
            status, reason, triggers = exc.status, exc.reason, exc.triggers
        except config.ConfigError as exc:
            status, reason, triggers = exc.status, exc.reason, config.all_off()
        code = contract.STATUS_EXIT[status]
        _print_final(_config_object(status, code, reason, path, triggers))
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)
    return code


def _settings(args: argparse.Namespace) -> int:
    project = _project()
    launch_dir = project.launch_dir if project.launch_dir != project.root else None
    # Held from before the first write until the line is printed, as in
    # _config: an interrupt can then neither leave a temporary file behind
    # nor lose the written list, the only record of what the apply changed.
    # _print_final ignores both signals, so any that arrived in the meantime
    # are discarded when the mask is restored.
    held = signal.pthread_sigmask(signal.SIG_BLOCK, _SIGNALS)
    try:
        out = settings_update.run(
            project.root,
            launch_dir,
            home=Path.home(),
            managed_root=claude_rules.default_managed_root(),
            shim=str(locate.shim_path()),
            apply_id=args.apply,
        )
        _print_final(out)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)
    return cast("int", out["exitCode"])


def _emit_any(command: str, result: contract.Result, as_json: bool) -> int:
    """Emit ``result`` in the output shape of ``command``."""
    if command == "config":
        path = _config_path_or_none()
        triggers = config.all_off()
        _print_final(_config_object(result.status, result.exit_code, result.reason, path, triggers))
        return result.exit_code
    if command == "settings":
        shim = str(locate.shim_path())
        out = settings_update.result_object(
            result.status, result.reason, shim, None, [], False, exit_code=result.exit_code
        )
        _print_final(out)
        return result.exit_code
    if command in _LIST_COMMANDS:
        _print_final(jobs.jobs_object(result.status, result.exit_code, result.reason, []))
        return result.exit_code
    return _emit(result, as_json)


def _check_values(args: argparse.Namespace) -> None:
    for flag in ("model", "effort"):
        value = getattr(args, flag)
        if value is not None and (not value or value.startswith("-")):
            msg = f"--{flag} needs a value that does not start with '-'"
            raise UsageError(msg)
    if not 1 <= args.timeout <= runner.MAX_TIMEOUT_S:
        msg = f"--timeout must be between 1 and {runner.MAX_TIMEOUT_S} seconds"
        raise UsageError(msg)


def _read_bounded(path: str, patterns: Optional[list[str]], budget: int, hint: str = "") -> bytes:
    """Read a wrapper input without exceeding the remaining prompt budget."""
    suffix = f"; {hint}" if hint else ""
    if budget <= 0:
        # open_checked would still accept an empty file here, and the
        # oversized joined prompt would then fail with a less useful reason.
        msg = f"the 100 KiB prompt budget is used up before {path}{suffix}"
        raise UsageError(msg)
    try:
        return guards.open_checked(path, patterns, max_bytes=budget)
    except guards.Unreadable as exc:
        msg = f"{exc}{suffix}"
        raise UsageError(msg) from exc


def _input_parts(
    paths: list[str], patterns: Optional[list[str]], budget: int, hint: str = ""
) -> list[str]:
    """Read each ``--input`` file into a ``### <path>`` section within ``budget``."""
    parts: list[str] = []
    for path in paths:
        content = _read_bounded(path, patterns, budget, hint).decode("utf-8", "replace")
        part = f"### {path}\n{content}"
        budget -= len(part.encode()) + 2
        parts.append(part)
    return parts


def _ask_prompt(args: argparse.Namespace, patterns: Optional[list[str]]) -> str:
    if bool(args.prompt_file) == bool(args.text):
        msg = "give exactly one of --prompt-file FILE or -- TEXT"
        raise UsageError(msg)
    # The shared budget keeps every read bounded before the runner's own
    # prompt-size check, which stays authoritative for the joined prompt.
    budget = runner.PROMPT_CAP_BYTES
    if args.prompt_file:
        base = _read_bounded(args.prompt_file, patterns, budget).decode("utf-8", "replace")
    else:
        base = " ".join(args.text)
    budget -= len(base.encode())
    return "\n\n".join([base, *_input_parts(args.input, patterns, budget)])


def _review_prompt(
    args: argparse.Namespace, root: Path, patterns: Optional[list[str]]
) -> tuple[str, tuple[str, ...]]:
    diff = gitdiff.build_review_diff(root, args.base, patterns, staged=args.staged)
    focus = f"Focus: {args.focus}\n\n" if args.focus else ""
    head = f"{REVIEW_PROMPT}\n\n{focus}"
    tail = f"Diff:\n{FENCE}diff\n{diff.text}\n{FENCE}\n"
    budget = runner.PROMPT_CAP_BYTES - len(head.encode()) - len(tail.encode())
    hint = STAGED_REVIEW_SIZE_HINT if args.staged else REVIEW_SIZE_HINT
    parts = _input_parts(args.input, patterns, budget, hint)
    prompt = head + "".join(f"{part}\n\n" for part in parts) + tail
    oversize = runner.prompt_size_error(prompt)
    if oversize is not None:
        msg = f"{oversize}; {hint}"
        raise UsageError(msg)
    return prompt, diff.excluded


def _publish_run_dir(result: contract.Result, run_dir: Path) -> None:
    result.run_dir = str(run_dir)
    result.result_path = str(run_dir / "result.md")


@dataclass(frozen=True)
class _ReadGuard:
    """What the post-run read check needs from the launch."""

    root: Path
    denied: frozenset[tuple[int, int]]
    patterns: Optional[list[str]]


def _expand_reads(
    translated: translate.Translated, root: Path, patterns: Optional[list[str]]
) -> tuple[tuple[str, ...], list[dict[str, str]], frozenset[tuple[int, int]]]:
    # Only the read-only profile calls this. With read_file(/) already denied
    # (bare Read or a fail-closed rule) there is nothing left to deny.
    # Otherwise the workspace complement is listed even without an expansion
    # glob, because agy's own workspace boundary has gaps (spec fact 14).
    if translate.READ_ALL in translated.deny:
        return (), [], frozenset()
    found = expand.launch_denies(
        root, translated.expand, patterns or (), literal=expand.literal_paths(translated.deny)
    )
    restricted = [{"category": c, "rule": r} for c, r in found.restricted]
    return found.deny_paths, restricted, found.inodes


@dataclass(frozen=True)
class _Launch:
    """The run inputs that differ between the commands profile and the others."""

    overlay: dict[str, object]
    prompt: str
    workdir: Path
    run_dir: Optional[Path]
    env: Optional[dict[str, str]] = None
    restricted: tuple[dict[str, str], ...] = ()


def _held_run_dir(result: contract.Result, job_dir: Optional[Path]) -> Path:
    # As in runner.run_agy: signals are held while the directory is created
    # and published, so an interruption always reports the directory it left.
    held = signal.pthread_sigmask(signal.SIG_BLOCK, _SIGNALS)
    try:
        run_dir = job_dir if job_dir is not None else runner.create_run_dir()
        _publish_run_dir(result, run_dir)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)
    return run_dir


def _sandboxed(  # noqa: PLR0913 - the launch inputs _execute already holds
    agy: locate.Resolved,
    project: _Project,
    translated: translate.Translated,
    patterns: Optional[list[str]],
    prompt: str,
    *,
    result: contract.Result,
    job_dir: Optional[Path],
) -> _Launch:
    """Make the commands run's copy and its launch inputs."""
    if not project.in_repo:
        raise UsageError(NO_REPO_REASON)
    if translate.READ_ALL in translated.deny:
        # read_file(/) reaches agy's sandbox, so every command would fail.
        raise guards.Blocked(READ_ALL_REASON)
    # Refused before the copy, which an unvalidated binary could only discard.
    runner.check_version(agy, commands=True)
    run_dir = _held_run_dir(result, job_dir)
    noted = sandbox.with_note(prompt, run_dir / workcopy.WORKSPACE)
    oversize = runner.prompt_size_error(noted)
    if oversize is not None:
        raise UsageError(oversize)
    made = workcopy.make_copy(project.root, run_dir, patterns)
    found = expand.complement(made.root)
    if found.failure is not None:
        # Failing closed with read_file(/) would stop every command.
        raise workcopy.CopyError("error", found.failure)  # noqa: EM101 - a status, not a message
    return _Launch(
        overlay.build_commands_overlay(translated.deny, found.paths),
        noted,
        made.root,
        run_dir,
        sandbox.agy_env(os.environ, made.tmpdir),
        made.restricted,
    )


def _execute(
    args: argparse.Namespace, result: contract.Result, job_dir: Optional[Path] = None
) -> tuple[runner.RunResult, Optional[bytes], _ReadGuard]:
    schema: Optional[bytes] = None
    _check_values(args)
    project, home = _project(), Path.home()
    root = project.root
    rules = project.rules()
    agy = locate.resolve_agy()
    result.agy_path = agy.path
    guards.check_launch(rules, agy)
    patterns = guards.read_patterns(rules, project_root=root, home=home)
    restricted: list[dict[str, str]] = []
    if args.command == "ask":
        prompt = _ask_prompt(args, patterns)
    else:
        prompt, excluded = _review_prompt(args, root, patterns)
        restricted += [{"category": "diff", "rule": p} for p in excluded]
    if args.schema == review_schema.NAME:
        schema = review_schema.schema_bytes()
    elif args.schema:
        schema = _read_bounded(args.schema, patterns, runner.PROMPT_CAP_BYTES)
    translated = translate.translate(rules, project_root=root, home=home)
    expanded: tuple[str, ...] = ()
    denied: frozenset[tuple[int, int]] = frozenset()
    restricted += [{"category": c, "rule": r} for c, r in translated.restricted]
    if args.profile == "read-only":
        expanded, walk_restricted, denied = _expand_reads(translated, root, patterns)
        restricted += walk_restricted
    # Set before the profile branch so a launch that fails still reports them.
    result.restricted = list(restricted)
    if args.profile == overlay.COMMANDS:
        launch = _sandboxed(
            agy, project, translated, patterns, prompt, result=result, job_dir=job_dir
        )
    else:
        launch = _Launch(
            overlay.build_overlay(args.profile, translated, expanded), prompt, root, job_dir
        )
    result.restricted.extend(launch.restricted)
    request = runner.RunRequest(
        agy=agy,
        overlay=launch.overlay,
        prompt=launch.prompt,
        workdir=launch.workdir,
        timeout_s=args.timeout,
        model=args.model,
        effort=args.effort,
        schema=schema,
        pre_launch=lambda argv: guards.check_launch(rules, agy, argv),
        on_run_dir=lambda run_dir: _publish_run_dir(result, run_dir),
        run_dir=launch.run_dir,
        cancel_requested=(
            None if job_dir is None else functools.partial(jobs.cancel_requested, job_dir)
        ),
        env=launch.env,
        commands=args.profile == overlay.COMMANDS,
    )
    # The post-run read check's root is the copy in the commands profile, with
    # no launch-time inodes (no glob expansion ran there).
    return runner.run_agy(request), schema, _ReadGuard(launch.workdir, denied, patterns)


_HANDLED = (
    UsageError,
    locate.LocateError,
    runner.RunRefused,
    gitdiff.DiffError,
    workcopy.CopyError,
    claude_rules.SettingsError,
    guards.Blocked,
    guards.ReadRaced,
    fsafe.UnsafePathError,
    events.StreamError,
    OSError,
)


def _error_outcome(exc: Exception) -> tuple[str, str]:
    """Map a pre-run failure to a contract status and reason."""
    if isinstance(exc, UsageError):
        return "usage-error", str(exc)
    if isinstance(
        exc, (locate.LocateError, runner.RunRefused, gitdiff.DiffError, workcopy.CopyError)
    ):
        return exc.status, exc.reason
    if isinstance(exc, claude_rules.SettingsError):
        return "blocked-by-claude", f"Claude settings cannot be read: {exc}"
    if isinstance(exc, guards.Blocked):
        return "blocked-by-claude", exc.reason
    if isinstance(exc, FileNotFoundError):
        return "usage-error", str(exc)
    return "error", str(exc)


def _withhold(result: contract.Result, run_dir: Path, violating: list[str]) -> None:
    # The status overrides whatever the run itself ended in, because the
    # content has already reached the model provider. The unlinked files are
    # the ones that can carry that content.
    reason = f"agy read a path that policy forbids: {violating[0]}"
    result.status = "blocked-by-claude"
    result.text = None
    result.result_path = None
    result.restricted = [
        *result.restricted,
        *({"category": "read_file", "rule": f"post-run: {p}"} for p in violating),
    ]
    try:
        _unlink_run_files(run_dir)
    except OSError as exc:
        # A leftover file must not turn the withheld answer into a generic
        # error; the reason tells the caller something may remain.
        reason += f"; run files could not all be removed: {exc}"
    result.reason = reason


def _unlink_run_files(run_dir: Path) -> None:
    # stderr.txt is included because agy's stderr cannot be checked offline
    # and may echo tool output. Every file is tried even after one fails, so
    # a single stubborn file does not spare the rest.
    failure: Optional[OSError] = None
    for name in ("result.md", "events.jsonl", "agy.log", "stderr.txt"):
        try:
            (run_dir / name).unlink()
        except FileNotFoundError:  # noqa: PERF203 - four unlinks; each must be tried
            pass
        except OSError as exc:
            failure = failure or exc
    if failure is not None:
        raise failure


def _drop_run_output(result: contract.Result) -> None:
    # A run that fails or is interrupted after agy may have started never
    # finished the post-run read check, so nothing it produced is kept.
    if result.run_dir is None:
        return
    result.result_path = None
    with contextlib.suppress(OSError):
        _unlink_run_files(Path(result.run_dir))


def _run_command(
    args: argparse.Namespace,
    as_json: bool,
    result: contract.Result,
    job_dir: Optional[Path] = None,
) -> int:
    result.profile, result.model = args.profile, args.model
    try:
        run, schema, guard = _execute(args, result, job_dir)
    except _HANDLED as exc:
        if isinstance(exc, runner.RunRefused):
            result.agy_version = exc.version
        result.status, result.reason = _error_outcome(exc)
        _finish_dropped(result)
        return _emit(result, as_json)
    result.agy_version = run.version
    _publish_run_dir(result, run.run_dir)
    # The read check runs first so a failure while classifying cannot skip it.
    violating = readcheck.violations(
        run.stream,
        profile=args.profile,
        root=guard.root,
        denied=guard.denied,
        patterns=guard.patterns,
    )
    # The copy goes once the read check has inspected it, on every path.
    workcopy.remove_copy(run.run_dir)
    schema_reason = review_schema.reason if args.schema == review_schema.NAME else None
    classified = runner.classify(
        run, schema=schema is not None, timeout_s=args.timeout, answer_check=schema_reason
    )
    result.status = classified.status
    result.reason = classified.reason
    result.denials = classified.denials
    result.tools_used = classified.tools_used
    result.text = contract.inline_text(classified.text)
    result.signal_received = classified.signal_received
    full_text: Optional[str] = classified.text
    if violating:
        _withhold(result, run.run_dir, violating)
        full_text = None
    elif classified.status == "interrupted":
        # An interrupted run keeps no output, whichever handler saw the signal.
        result.text = full_text = None
        _drop_run_output(result)
    else:
        try:
            fsafe.write_new_file(run.run_dir / "result.md", run.text.encode())
        except (OSError, fsafe.UnsafePathError) as exc:
            result.status, result.text = "error", None
            result.reason = f"cannot write result.md: {exc}"
            _finish_dropped(result)
            return _emit(result, as_json)
    try:
        runner.write_result_json(run.run_dir, contract.to_json(result))
    except (OSError, fsafe.UnsafePathError) as exc:
        result.status, result.text = "error", None
        result.reason = f"cannot write result.json: {exc}"
        return _emit(result, as_json)
    return _emit(result, as_json, full_text)


def _overlay(args: argparse.Namespace) -> int:
    if args.profile == overlay.COMMANDS:
        failed = contract.Result("usage-error", profile=args.profile)
        return _fail(failed, "usage-error", OVERLAY_COMMANDS_REASON, True)
    project = _project()
    root = project.root
    try:
        rules = project.rules()
    except claude_rules.SettingsError as exc:
        failed = contract.Result("error", profile=args.profile)
        return _fail(failed, "blocked-by-claude", f"Claude settings cannot be read: {exc}", True)
    home = Path.home()
    translated = translate.translate(rules, project_root=root, home=home)
    expanded: tuple[str, ...] = ()
    walk_restricted: list[dict[str, str]] = []
    if args.profile == "read-only":
        patterns = guards.read_patterns(rules, project_root=root, home=home)
        expanded, walk_restricted, _inodes = _expand_reads(translated, root, patterns)
    ovl = overlay.build_overlay(args.profile, translated, expanded)
    try:
        agy = locate.resolve_agy()
    except locate.LocateError:
        agy = locate.Resolved("agy", "PATH")
    preview = runner.RunRequest(agy=agy, overlay=ovl, prompt="<prompt>", workdir=root)
    _print_final(
        {
            "profile": args.profile,
            "overlay": ovl,
            "argv": runner.build_argv(preview, Path("<run dir>")),
            "restricted": [
                *({"category": c, "rule": r} for c, r in translated.restricted),
                *walk_restricted,
            ],
        }
    )
    return 0


class _Signalled(BaseException):
    """SIGINT or SIGTERM outside agy's wait.

    A ``BaseException`` so no ``except Exception`` on the way up swallows it.
    The runner installs its own handlers while agy runs and restores these after.
    """

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


def _raise_signalled(signum: int, _frame: object) -> None:
    raise _Signalled(signum)


def _finish_dropped(state: contract.Result) -> None:
    if state.run_dir is not None:
        # A failed or interrupted commands run removes its copy too.
        workcopy.remove_copy(Path(state.run_dir))
    _drop_run_output(state)
    if state.run_dir is not None:
        # The JSON line emitted afterwards still reports the outcome.
        with contextlib.suppress(OSError, fsafe.UnsafePathError):
            runner.write_result_json(Path(state.run_dir), contract.to_json(state))


def _print_jobs(
    records: list[jobs.JobRecord], states: list[jobs.JobState], budget_reason: Optional[str]
) -> int:
    running = any(s.state == "running" for s in states)
    status, reason = ("running", budget_reason) if running and budget_reason else ("ok", None)
    code = contract.STATUS_EXIT[status]
    entries = [jobs.list_entry(r, s) for r, s in zip(records, states)]
    _print_final(jobs.jobs_object(status, code, reason, entries))
    return code


def _print_job_result(state: jobs.JobState) -> int:
    _print_final(state.result)
    code = state.result["exitCode"]
    return code if isinstance(code, int) else contract.STATUS_EXIT["error"]


def _cancel(record: jobs.JobRecord) -> int:
    state = jobs.job_state(record)
    if state.state != "running":
        return _print_job_result(state)
    committed = False
    try:
        # Signals are held while the request is created, so an interrupt is
        # reported against what really happened: no request yet, or one.
        held = signal.pthread_sigmask(signal.SIG_BLOCK, _SIGNALS)
        try:
            jobs.request_cancel(record)
            committed = True
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, held)
        state = jobs.wait_all([record], CANCEL_WAIT_S)[0]
        # Printing stays inside the try: until _print_final ignores signals,
        # an interrupt must still get the commit-point reason.
        return _print_job_result(state)
    except _Signalled as sig:
        if not committed:
            raise
        _ignore_signals()
        reason = f"cancel was requested for job {record.job_id}; it may still be terminating"
        out = contract.Result(
            "interrupted", reason=reason, run_dir=str(record.run_dir), signal_received=sig.signum
        )
        return _emit(out, True)


def _job_command(args: argparse.Namespace) -> int:
    ids: list[str] = args.jobs if args.command in _LIST_COMMANDS else [args.job]
    if args.command == "wait" and not 1 <= args.timeout <= runner.MAX_TIMEOUT_S:
        reason = f"--timeout must be between 1 and {runner.MAX_TIMEOUT_S} seconds"
        return _emit_any(args.command, contract.Result("usage-error", reason=reason), True)
    try:
        records = [jobs.read_record(i) for i in ids]
    except jobs.NoSuchJob as exc:
        failed = contract.Result("usage-error", reason=str(exc))
        return _emit_any(args.command, failed, True)
    if args.command == "status":
        return _print_jobs(records, [jobs.job_state(r) for r in records], None)
    if args.command == "wait":
        states = jobs.wait_all(records, args.timeout)
        return _print_jobs(records, states, f"jobs still running after {args.timeout} s")
    if args.command == "result":
        return _print_job_result(jobs.job_state(records[0]))
    return _cancel(records[0])


def _text_format_given(argv: Sequence[str]) -> bool:
    """Report whether any ``--format text`` or ``--format=text`` precedes ``--``.

    argparse keeps only the last ``--format``, so a repeated flag could hide
    an explicit text request that the worker rewrite would then discard.
    """
    options = list(argv[: argv.index("--")] if "--" in argv else argv)
    return "--format=text" in options or any(
        flag == "--format" and value == "text" for flag, value in zip(options, options[1:])
    )


def _check_job_args(args: argparse.Namespace, argv: Sequence[str]) -> None:
    if args.background and (args.job is not None or args.job_fds is not None):
        msg = "--job and --job-fds are internal and cannot be combined with --background"
        raise UsageError(msg)
    if args.background and (args.format == "text" or _text_format_given(argv)):
        msg = "--background always prints JSON; drop --format text"
        raise UsageError(msg)
    if (args.job is None) != (args.job_fds is None):
        msg = "--job and --job-fds go together"
        raise UsageError(msg)


def _stdout_open() -> bool:
    # Python sets sys.stdout to None when fd 1 is closed at startup.
    if sys.stdout is None:
        return False
    try:
        os.fstat(1)
    except OSError:
        return False
    return True


def _version_refusal(args: argparse.Namespace) -> Optional[contract.Result]:
    """Return the refusal for an agy that cannot run at all, or ``None``.

    A job for such an agy could only end in that refusal, and a caller would
    spend a ``wait`` to learn it. The worker repeats the gate, because agy can
    update itself between launch and run.
    """
    refusal = contract.Result("not-ready", profile=args.profile, model=args.model)
    try:
        agy = locate.resolve_agy()
        refusal.agy_path = agy.path
        # Claude's Bash rules govern `agy --version` too, so the self-check
        # comes before the version read, as in preflight.
        blocked = _launch_check(_project())(agy, None)
        if blocked is not None:
            refusal.status, refusal.reason = "blocked-by-claude", blocked
            return refusal
        runner.check_version(agy, commands=args.profile == overlay.COMMANDS)
    except locate.LocateError as exc:
        refusal.status, refusal.reason = exc.status, exc.reason
        return refusal
    except runner.RunRefused as exc:
        refusal.status, refusal.reason, refusal.agy_version = exc.status, exc.reason, exc.version
        return refusal
    except (OSError, gitdiff.DiffError):
        # agy replaces its binary while it updates, so a failed stat proves
        # nothing about the run, and a project that cannot be read fails the
        # worker the same way; the worker reports what it finds.
        return None
    return None


def _launch(args: argparse.Namespace, argv: list[str]) -> int:  # noqa: PLR0911 - one exit per refusal
    if not _stdout_open():
        # Without stdout the job id cannot reach the caller, and nobody else
        # could ever follow or cancel the job, so nothing is started.
        with contextlib.suppress(OSError, ValueError):
            print("[agy-hp] --background needs an open stdout to print the job id", file=sys.stderr)
        return 2
    failed = contract.Result("error", profile=args.profile, model=args.model)
    try:
        # Besides the version gate below and the commands profile's git
        # check (commands spec "Interface"), only checks that need no
        # filesystem or repository access run here; the rest arrive as the
        # job's result (spec "Detached jobs > Launch").
        _check_values(args)
        if args.profile == overlay.COMMANDS and not _project().in_repo:
            raise UsageError(NO_REPO_REASON)  # noqa: TRY301 - handled below
    except UsageError as exc:
        return _fail(failed, "usage-error", str(exc), True)
    except gitdiff.DiffError as exc:
        return _fail(failed, exc.status, exc.reason, True)
    refusal = _version_refusal(args)
    if refusal is not None:
        return _emit(refusal, True)
    try:
        launched = background.launch(argv, args.command)
    except background.LaunchError as exc:
        failed.run_dir = None if exc.run_dir is None else str(exc.run_dir)
        return _fail(failed, "error", exc.reason, True)
    payload = {
        "status": "started",
        "exitCode": 0,
        "jobId": launched.job_id,
        "runDir": str(launched.run_dir),
    }
    _ignore_signals()
    try:
        # Flushed here so a broken pipe surfaces inside this block and not at
        # interpreter shutdown.
        sys.stdout.write(json.dumps(payload) + "\n")
        sys.stdout.flush()
    except (OSError, ValueError):
        return _cancel_unannounced(launched)
    return 0


def _cancel_unannounced(launched: background.Launched) -> int:
    """Cancel a started job whose id could not be printed; nobody else holds it."""
    reason = "its id could not be printed"
    # The request comes first, so no later failure can leave the job running.
    try:
        jobs.request_cancel(jobs.read_record(launched.job_id))
    except (OSError, jobs.NoSuchJob) as exc:
        note = f"[agy-hp] job {launched.job_id} is still running: {reason}; cancel failed: {exc}"
    else:
        note = f"[agy-hp] job {launched.job_id} was cancelled: {reason}"
    # Later writes and the shutdown flush must not hit the broken stream again.
    try:
        sys.stdout = open(os.devnull, "w")  # noqa: SIM115, PTH123 - lives until exit
    except OSError:
        # print() and the interpreter's shutdown flush both skip a None stdout.
        sys.stdout = None
    with contextlib.suppress(OSError, ValueError):
        print(note, file=sys.stderr)
    return 5


def _worker(args: argparse.Namespace, state: contract.Result) -> int:
    # Signals stay held from before "go" is read until the result sink and
    # run directory are set, so an interrupt that arrives after "go" always
    # ends up in job-result.json (spec "Worker").
    claim_error: Optional[str] = None
    job_dir: Optional[Path] = None
    held = signal.pthread_sigmask(signal.SIG_BLOCK, _SIGNALS)
    try:
        job_dir = jobs.claim(args.job, args.job_fds)
        _JOB.path = job_dir / jobs.RESULT_FILE
        _publish_run_dir(state, job_dir)
    except jobs.ClaimError as exc:
        claim_error = str(exc)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)
    if claim_error is not None:
        # Printed to job-stderr.txt; nothing is written into the job.
        return _emit(contract.Result("usage-error", reason=claim_error), True)
    assert job_dir is not None  # noqa: S101 - set whenever claim_error is None
    return _run_command(args, True, state, job_dir)


def _session_context() -> int:
    """Print the SessionStart hook JSON for the enabled triggers, or nothing.

    A session hook must never disturb session start, so every failure,
    including a config that cannot be read, prints nothing and exits 0.
    """
    with contextlib.suppress(Exception):
        triggers = config.read_triggers(config.config_path())
        text = session_context.build_context(triggers, str(locate.shim_path()))
        if text is not None:
            # One write of the whole line, so a failure cannot leave half an object.
            sys.stdout.write(session_context.hook_output(text) + "\n")
            sys.stdout.flush()
    return 0


def main(argv: Sequence[str]) -> int:
    """Run one agy-hp command.

    ``session-context`` is dispatched before anything else (umask, signal
    handlers, run pruning, argument parsing), because it must read only the
    config and always exit 0; any further arguments are ignored.

    :param argv: Arguments after the program name.
    :returns: The process exit code.
    """
    if argv[:1] == ["session-context"]:
        return _session_context()
    os.umask(0o077)
    command = argv[0] if argv else ""
    # These always print JSON, even for their own usage errors.
    as_json = (
        contract.wants_json(argv)
        or command in _ALWAYS_JSON
        or contract.option_given(argv, "--background")
    )
    state = contract.Result("error")
    previous = {s: signal.signal(s, _raise_signalled) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        return _dispatch(argv, as_json, state)
    except _Signalled as sig:
        # Finish reporting; a second signal must not cut it short.
        _ignore_signals()
        state.status, state.signal_received, state.text = "interrupted", sig.signum, None
        state.reason = f"the wrapper received signal {sig.signum}"
        # The signal can land after agy exited but before the post-run read
        # check finished, so the files that could carry a denied read's
        # content go unconditionally.
        _finish_dropped(state)
        return _emit_any(command, state, as_json)
    except Exception as exc:  # noqa: BLE001 - the JSON contract must hold on every path.
        state.status, state.text = "error", None
        state.reason = f"internal error: {type(exc).__name__}: {exc}"
        _finish_dropped(state)
        return _emit_any(command, state, as_json)
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)
        _JOB.path = None


def _dispatch(  # noqa: PLR0911, PLR0912, C901 - one early return per subcommand
    argv: Sequence[str], as_json: bool, state: contract.Result
) -> int:
    if sys.version_info < (3, 9):  # noqa: UP036 - the shim runs whatever python3 is on PATH
        return _emit(
            contract.Result("not-ready", reason="agy-hp needs Python 3.9 or newer"), as_json
        )
    # Housekeeping only: a concurrent agy-hp run can prune the same
    # directory, and that race must never block this run. A background
    # launch prunes in background.launch, after its argument checks.
    if not contract.option_given(argv, "--background"):
        with contextlib.suppress(OSError, fsafe.UnsafePathError):
            runner.prune_runs()
    # The commands that always print JSON have no help text. The flag is
    # checked before parsing: a job command missing its job id would
    # otherwise report that instead.
    command = argv[0] if argv else ""
    if command in _ALWAYS_JSON and (
        contract.option_given(argv, "-h") or contract.option_given(argv, "--help")
    ):
        reason = f"{command} has no -h or --help; it always prints one JSON line"
        return _emit_any(command, contract.Result("usage-error", reason=reason), as_json)
    try:
        args = _parser().parse_args(list(argv))
    except UsageError as exc:
        failed = contract.Result("usage-error", reason=str(exc))
        return _emit_any(argv[0] if argv else "", failed, as_json)
    if args.command == "preflight":
        check = _launch_check(_project())
        _print_final(locate.preflight(before_launch=lambda agy: check(agy, None)))
        return 0
    if args.command == "validate":
        # Housekeeping, as for the run prune above: only validate leaves
        # probe directories, so only validate prunes them.
        with contextlib.suppress(OSError, fsafe.UnsafePathError):
            commands_probes.prune_probes()
        out = probes.validate_binary(
            before_launch=_launch_check(_project()), commands=commands_probes.run_commands
        )
        _print_final(out)
        return {"ok": 0, "not-installed": 3}.get(str(out["status"]), 5)
    if args.command == "config":
        return _config(args)
    if args.command == "settings":
        return _settings(args)
    if args.command == "overlay":
        return _overlay(args)
    if args.command in _JOB_COMMANDS:
        return _job_command(args)
    try:
        _check_job_args(args, argv)
    except UsageError as exc:
        return _emit(contract.Result("usage-error", reason=str(exc)), as_json)
    if args.background:
        return _launch(args, list(argv))
    if args.job is not None:
        return _worker(args, state)
    return _run_command(args, as_json, state)
