from __future__ import annotations

import contextlib
import dataclasses
import json
import os
import time
from typing import TYPE_CHECKING, Any, Optional

import pytest

from agy_hp import events, fsafe, locate, review_schema, runner
from conftest import (
    AUTO_DENY_MESSAGE,
    DENY_MESSAGE,
    ev_init,
    ev_result,
    ev_step,
    needs_nofollow_chmod,
    needs_safe_rmtree,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

OK = (ev_init(), ev_result("answer"))


def _result(  # noqa: PLR0913 - keyword-only knobs keep call sites readable
    tmp_path: Path,
    *,
    rc: Optional[int] = 0,
    lines: Sequence[str] = OK,
    stderr: str = "",
    log: str = "",
    timed_out: bool = False,
    sig: Optional[int] = None,
    elapsed: float = 1.0,
) -> runner.RunResult:
    stream = events.parse_stream("\n".join(lines))
    return runner.RunResult(
        run_dir=tmp_path,
        version="1.5.8",
        argv=["agy"],
        outcome=runner.ProcessOutcome(rc, timed_out, sig, elapsed),
        stream=stream,
        text=stream.result_text or "",
        stderr=stderr,
        log_text=log,
    )


def test_ok(tmp_path: Path) -> None:
    c = runner.classify(_result(tmp_path), schema=False, timeout_s=600)
    assert (c.status, c.text, c.denials, c.tools_used) == ("ok", "answer", [], [])


def test_deny_rule_error_step_is_denied(tmp_path: Path) -> None:
    message = DENY_MESSAGE.format(kind="read_file", arg="/w/.env")
    lines = (
        ev_init(),
        ev_step(1, "read_file", "ERROR", {"Path": "/w/.env"}, message),
        ev_result("partial"),
    )
    c = runner.classify(_result(tmp_path, lines=lines), schema=False, timeout_s=600)
    assert (c.status, c.text) == ("denied", "partial")
    assert c.denials == [{"tool": "read_file", "target": "read_file(/w/.env)"}]


def test_auto_denied(tmp_path: Path) -> None:
    message = AUTO_DENY_MESSAGE.format(kind="command")
    lines = (
        ev_init(),
        ev_step(1, "run_command", "ERROR", {"CommandLine": "touch x"}, message),
        ev_result("partial"),
    )
    c = runner.classify(_result(tmp_path, lines=lines), schema=False, timeout_s=600)
    assert c.status == "denied"
    assert c.denials == [{"tool": "run_command", "target": "touch x"}]


def test_non_permission_tool_error_is_not_a_denial(tmp_path: Path) -> None:
    error = 'invalid task ID format: "none"'
    lines = (
        ev_init(),
        ev_step(1, "manage_task", "ERROR", {"TaskId": "none"}, error),
        ev_result("answer"),
    )
    c = runner.classify(_result(tmp_path, lines=lines), schema=False, timeout_s=600)
    assert (c.status, c.denials) == ("ok", [])


def test_done_steps_fill_tools_used(tmp_path: Path) -> None:
    lines = (
        ev_init(),
        ev_step(1, "search_web", "ACTIVE", {"query": "q"}),
        ev_step(1, "search_web", "DONE", {"query": "q"}),
        ev_step(2, "read_file", "DONE", {"Path": "/w/f"}),
        ev_step(3, "read_file", "DONE", {"Path": "/w/g"}),
        ev_step(4, "run_command", "ACTIVE", {"CommandLine": "ls"}),
        ev_result("answer"),
    )
    c = runner.classify(_result(tmp_path, lines=lines), schema=False, timeout_s=600)
    assert (c.status, c.tools_used) == ("ok", ["read_file", "search_web"])


def test_tools_used_survives_failures(tmp_path: Path) -> None:
    lines = (ev_init(), ev_step(1, "search_web", "DONE", {"query": "q"}))
    r = _result(tmp_path, rc=None, timed_out=True, lines=lines)
    c = runner.classify(r, schema=False, timeout_s=600)
    assert (c.status, c.tools_used) == ("timeout", ["search_web"])


def test_auth_failure_is_not_ready(tmp_path: Path) -> None:
    r = _result(tmp_path, rc=1, lines=(), stderr="Error: authentication required. Run 'agy'.")
    c = runner.classify(r, schema=False, timeout_s=600)
    assert c.status == "not-ready"
    assert "agy-hp preflight" in str(c.reason)


def test_model_error_signature_is_not_ready(tmp_path: Path) -> None:
    r = _result(tmp_path, rc=3, lines=(), stderr="error: plan model not specified")
    assert runner.classify(r, schema=False, timeout_s=600).status == "not-ready"


def test_other_failure_is_error(tmp_path: Path) -> None:
    c = runner.classify(
        _result(tmp_path, rc=7, lines=(), stderr="boom"), schema=False, timeout_s=600
    )
    assert c.status == "error"
    assert "boom" in str(c.reason)


def test_print_timeout_is_timeout(tmp_path: Path) -> None:
    lines = (ev_init(), ev_result("", status="ERROR"))
    r = _result(tmp_path, rc=3, lines=lines, elapsed=600.5)
    assert runner.classify(r, schema=False, timeout_s=600).status == "timeout"


def test_late_auth_failure_is_not_ready(tmp_path: Path) -> None:
    r = _result(tmp_path, rc=1, lines=(), stderr="authentication required", elapsed=700.0)
    assert runner.classify(r, schema=False, timeout_s=600).status == "not-ready"


# agy logs this at every start when it authenticates some other way (an
# AGY_BIN wrapper), so it says nothing about why a run failed.
LOGIN_NOISE = (
    "E1117 19:43:54.035781 83 errorreport.go:307] error getting token source: "
    "You are not logged into Antigravity.\n"
)
PLAN_WARNING = "warning: --mode plan has no effect while slash command expansion is disabled.\n"


def test_print_timeout_error_line_is_timeout(tmp_path: Path) -> None:
    stderr = (
        PLAN_WARNING + "error: print timeout after 9m0s with the turn still in progress\n"
        'AGY_ERROR: {"short_error":"print timeout after 9m0s","status":"DEADLINE_EXCEEDED",'
        '"retryable":false,"reason":"print_timeout"}\n'
    )
    r = _result(tmp_path, rc=1, lines=(ev_init(),), stderr=stderr, log=LOGIN_NOISE, elapsed=1.0)
    c = runner.classify(r, schema=False, timeout_s=540)
    assert (c.status, c.reason) == ("timeout", "agy's 540 s print timeout elapsed")


def test_login_noise_in_the_log_is_not_an_auth_failure(tmp_path: Path) -> None:
    r = _result(tmp_path, rc=7, lines=(), stderr="boom", log=LOGIN_NOISE)
    c = runner.classify(r, schema=False, timeout_s=600)
    assert (c.status, c.reason) == ("error", f"agy exited 7: boom (see {tmp_path / 'agy.log'})")


def test_model_error_in_the_log_is_still_not_ready(tmp_path: Path) -> None:
    log = LOGIN_NOISE + "E1117 agent.go:1] plan model not specified\n"
    r = _result(tmp_path, rc=1, lines=(), stderr="boom", log=log)
    assert runner.classify(r, schema=False, timeout_s=600).status == "not-ready"


def test_error_reason_comes_from_the_agy_error_line(tmp_path: Path) -> None:
    stderr = (
        PLAN_WARNING + 'AGY_ERROR: {"short_error":"INVALID_ARGUMENT (code 400): bad schema",'
        '"status":"INVALID_ARGUMENT","retryable":false}\n'
    )
    r = _result(tmp_path, rc=1, lines=(), stderr=stderr, log=LOGIN_NOISE)
    c = runner.classify(r, schema=True, timeout_s=600)
    assert c.status == "error"
    assert c.reason == (
        f"agy exited 1: INVALID_ARGUMENT (code 400): bad schema (see {tmp_path / 'agy.log'})"
    )


@pytest.mark.parametrize("line", ["AGY_ERROR: {broken", "AGY_ERROR: [1]", 'AGY_ERROR: {"x": 1}'])
def test_unusable_agy_error_line_falls_back_to_stderr(tmp_path: Path, line: str) -> None:
    r = _result(tmp_path, rc=1, lines=(), stderr=f"first line\n{line}\n")
    c = runner.classify(r, schema=False, timeout_s=600)
    log = tmp_path / "agy.log"
    assert (c.status, c.reason) == ("error", f"agy exited 1: first line (see {log})")


def test_plan_mode_warning_is_not_the_error(tmp_path: Path) -> None:
    # Every read-only run prints this warning first, so it says nothing about the failure.
    r = _result(tmp_path, rc=1, lines=(), stderr=PLAN_WARNING + "boom\n")
    c = runner.classify(r, schema=False, timeout_s=600)
    assert c.reason == f"agy exited 1: boom (see {tmp_path / 'agy.log'})"


def test_failure_without_any_error_text_still_names_the_log(tmp_path: Path) -> None:
    r = _result(tmp_path, rc=7, lines=(), stderr=PLAN_WARNING)
    c = runner.classify(r, schema=False, timeout_s=600)
    assert (c.status, c.reason) == ("error", f"agy exited 7; see {tmp_path / 'agy.log'}")


AUTH_STDERR = (
    "Error: authentication required. Run 'agy' to log in.\n"
    "error: authentication failed or timed out\n"
)
AUTH_RESULT = ev_result("", status="ERROR", error="authentication failed or timed out")


def test_auth_failure_names_agys_error_and_its_log(tmp_path: Path) -> None:
    # The shape agy 1.5.12 printed when its token refresh could not reach Google.
    r = _result(tmp_path, rc=1, lines=(AUTH_RESULT,), stderr=AUTH_STDERR)
    c = runner.classify(r, schema=False, timeout_s=600)
    assert c.status == "not-ready"
    assert c.reason == (
        "agy reported an authentication or model problem: authentication failed or timed out "
        f"(see {tmp_path / 'agy.log'}); run `agy-hp preflight`"
    )


def test_error_result_after_a_clean_exit_names_agys_error(tmp_path: Path) -> None:
    lines = (ev_init(), ev_result("", status="ERROR", error="API error: connection reset by peer"))
    c = runner.classify(_result(tmp_path, lines=lines), schema=False, timeout_s=600)
    assert (c.status, c.reason) == (
        "error",
        f"agy run failed: API error: connection reset by peer (see {tmp_path / 'agy.log'})",
    )


def test_agy_failure_prefers_the_result_error(tmp_path: Path) -> None:
    stderr = AUTH_STDERR + 'AGY_ERROR: {"short_error":"from the error line"}\n'
    r = _result(tmp_path, rc=1, lines=(AUTH_RESULT,), stderr=stderr)
    assert runner.agy_failure(r) == (
        f"authentication failed or timed out (see {tmp_path / 'agy.log'})"
    )


def test_agy_failure_ignores_the_error_of_a_successful_result(tmp_path: Path) -> None:
    lines = (ev_init(), ev_result("answer", error="stale"))
    assert runner.agy_failure(_result(tmp_path, lines=lines)) is None


def test_agy_failure_reads_stderr_only_after_a_failed_exit(tmp_path: Path) -> None:
    assert runner.agy_failure(_result(tmp_path, stderr="error: noise")) is None
    failed = _result(tmp_path, rc=1, lines=(), stderr="error: real")
    assert runner.agy_failure(failed) == f"error: real (see {tmp_path / 'agy.log'})"


def test_agy_failure_flattens_and_clips_long_errors(tmp_path: Path) -> None:
    error = "head\n" + "x" * 2000 + "\ntail"
    lines = (ev_result("", status="ERROR", error=error),)
    failure = runner.agy_failure(_result(tmp_path, rc=1, lines=lines))
    assert failure is not None
    detail = failure.removesuffix(f" (see {tmp_path / 'agy.log'})")
    assert len(detail) <= runner.AGY_DETAIL_CAP
    assert detail.startswith("head x")
    assert detail.endswith("x tail")
    assert " ... " in detail
    assert "\n" not in detail


def test_watchdog_beats_auth_signature(tmp_path: Path) -> None:
    r = _result(tmp_path, rc=None, timed_out=True, stderr="authentication required")
    assert runner.classify(r, schema=False, timeout_s=600).status == "timeout"


def test_watchdog_timeout(tmp_path: Path) -> None:
    r = _result(tmp_path, rc=None, timed_out=True)
    assert runner.classify(r, schema=False, timeout_s=600).status == "timeout"


@pytest.mark.parametrize("sig", [2, 15])
def test_interrupted(tmp_path: Path, sig: int) -> None:
    c = runner.classify(_result(tmp_path, rc=None, sig=sig), schema=False, timeout_s=600)
    assert (c.status, c.signal_received, c.text) == ("interrupted", sig, None)


def test_no_result_event_is_error(tmp_path: Path) -> None:
    c = runner.classify(_result(tmp_path, lines=(ev_init(),)), schema=False, timeout_s=600)
    assert c.status == "error"
    assert "no result event" in str(c.reason)


def test_empty_answer_is_error(tmp_path: Path) -> None:
    lines = (ev_init(), ev_result("  \n"))
    assert (
        runner.classify(_result(tmp_path, lines=lines), schema=False, timeout_s=600).status
        == "error"
    )


def test_noise_lines_are_ignored(tmp_path: Path) -> None:
    lines = ("Loaded cached credentials.", ev_init(), "[]", ev_result("answer"), "{not json")
    c = runner.classify(_result(tmp_path, lines=lines), schema=False, timeout_s=600)
    assert (c.status, c.text) == ("ok", "answer")


@pytest.mark.parametrize(
    ("answer", "status"), [('{"a": 1}', "ok"), ("[1]", "error"), ("nope", "error")]
)
def test_schema_output_must_be_object(tmp_path: Path, answer: str, status: str) -> None:
    lines = (ev_init(), ev_result(answer))
    assert (
        runner.classify(_result(tmp_path, lines=lines), schema=True, timeout_s=600).status == status
    )


def test_prompt_cap_boundary() -> None:
    assert runner.prompt_size_error("a" * runner.PROMPT_CAP_BYTES) is None
    assert runner.prompt_size_error("a" * (runner.PROMPT_CAP_BYTES + 1)) is not None
    assert runner.PROMPT_CAP_BYTES == 100 * 1024


def test_run_agy_refuses_oversized_prompt(fake_agy: Path, tmp_path: Path) -> None:
    req = runner.RunRequest(
        agy=locate.Resolved(str(fake_agy), "AGY_BIN"),
        overlay={},
        prompt="a" * (runner.PROMPT_CAP_BYTES + 1),
        workdir=tmp_path,
    )
    with pytest.raises(runner.RunRefused) as info:
        runner.run_agy(req)
    assert info.value.status == "usage-error"
    assert not runner.runs_root().exists()


def _timeout_request(fake_agy: Path, tmp_path: Path, timeout_s: int) -> runner.RunRequest:
    return runner.RunRequest(
        agy=locate.Resolved(str(fake_agy), "AGY_BIN"),
        overlay={},
        prompt="hi",
        workdir=tmp_path,
        timeout_s=timeout_s,
    )


@pytest.mark.parametrize("timeout_s", [0, -5, runner.MAX_TIMEOUT_S + 1])
def test_run_agy_refuses_bad_timeout(fake_agy: Path, tmp_path: Path, timeout_s: int) -> None:
    with pytest.raises(runner.RunRefused) as info:
        runner.run_agy(_timeout_request(fake_agy, tmp_path, timeout_s))
    assert info.value.status == "usage-error"
    assert not runner.runs_root().exists()


def test_check_version_passes_a_supported_version(fake_agy: Path) -> None:
    assert runner.check_version(locate.Resolved(str(fake_agy), "AGY_BIN")) == "1.5.8"


def test_check_version_refuses_an_unvalidated_version(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.5.99")
    agy = locate.Resolved(str(fake_agy), "AGY_BIN")
    with pytest.raises(runner.RunRefused) as info:
        runner.check_version(agy)
    assert (info.value.status, info.value.reason, info.value.version) == (
        "not-ready",
        "agy 1.5.99 has not been validated; run /agy-hp:setup to validate it",
        "1.5.99",
    )
    # Validation probes exist to validate such a version.
    assert runner.check_version(agy, validation=True) == "1.5.99"


def test_check_version_refuses_a_version_below_the_floor(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.0.0")
    with pytest.raises(runner.RunRefused) as info:
        runner.check_version(locate.Resolved(str(fake_agy), "AGY_BIN"), validation=True)
    assert info.value.status == "not-ready"
    assert "older than" in info.value.reason


def test_timeout_cap_boundary() -> None:
    assert runner.MAX_TIMEOUT_S == 86400
    assert runner.timeout_error(86400) is None
    assert runner.timeout_error(1) is None
    assert "86400" in str(runner.timeout_error(86401))


def test_write_result_json_is_private(tmp_path: Path) -> None:
    runner.write_result_json(tmp_path, {"status": "ok"})
    path = tmp_path / "result.json"
    assert json.loads(path.read_text()) == {"status": "ok"}
    assert (path.stat().st_mode & 0o777) == 0o600


def _aged(path: Path, days: float) -> None:
    t = time.time() - days * 86400
    os.utime(path, (t, t), follow_symlinks=False)


def test_prune_only_old_matching_real_dirs(tmp_path: Path) -> None:
    old = runner.create_run_dir()
    young = runner.create_run_dir()
    _aged(old, 8)
    root = runner.runs_root()
    odd = root / "not-a-run"
    odd.mkdir()
    _aged(odd, 30)
    target = tmp_path / "target"
    target.mkdir()
    link = root / "20200101T000000Z-deadbeef"
    link.symlink_to(target)
    _aged(link, 30)
    assert runner.prune_runs() == 1
    assert not old.exists()
    assert young.exists()
    assert odd.exists()
    assert link.is_symlink()
    assert target.exists()


def test_prune_without_run_root_is_noop() -> None:
    assert runner.prune_runs() == 0


def test_prune_skips_foreign_root(monkeypatch: pytest.MonkeyPatch) -> None:
    run_dir = runner.create_run_dir()
    _aged(run_dir, 8)
    real_uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: real_uid + 1)
    assert runner.prune_runs() == 0
    assert run_dir.exists()
    assert fsafe.cache_root().exists()


def test_prune_ignores_name_with_trailing_newline() -> None:
    root = fsafe.ensure_private_dir(runner.runs_root())
    odd = root / "20200101T000000Z-deadbeef\n"
    odd.mkdir()
    _aged(odd, 30)
    assert runner.prune_runs() == 0
    assert odd.exists()


def test_prune_skips_symlinked_cache_root(tmp_path: Path) -> None:
    real = tmp_path / "real-cache"
    victim = real / "runs" / "20200101T000000Z-deadbeef"
    victim.mkdir(parents=True)
    _aged(victim, 30)
    cache = fsafe.cache_root()
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.symlink_to(real)
    assert runner.prune_runs() == 0
    assert victim.exists()


def test_prune_skips_group_writable_cache_root() -> None:
    run_dir = runner.create_run_dir()
    _aged(run_dir, 8)
    fsafe.cache_root().chmod(0o770)
    assert runner.prune_runs() == 0
    assert run_dir.exists()


def test_deeply_nested_schema_output_is_error(tmp_path: Path) -> None:
    depth = 10_000_000
    lines = (ev_init(), ev_result('{"a": ' + "[" * depth + "]" * depth + "}"))
    c = runner.classify(_result(tmp_path, lines=lines), schema=True, timeout_s=600)
    assert (c.status, c.text) == ("error", None)


def test_answer_check_reason_wins(tmp_path: Path) -> None:
    lines = (ev_init(), ev_result(json.dumps({"verdict": "approve"})))
    c = runner.classify(
        _result(tmp_path, lines=lines),
        schema=True,
        timeout_s=600,
        answer_check=review_schema.reason,
    )
    assert (c.status, c.reason) == (
        "error",
        "answer does not match the review schema: missing key 'findings' at $",
    )


PROSE_THEN_JSON = 'I could not read the files.\n{"verdict": "approve"}'


def test_answer_text_prefers_structured_output_with_a_schema() -> None:
    stream = events.parse_stream(ev_result(PROSE_THEN_JSON, structured={"verdict": "approve"}))
    assert json.loads(runner.answer_text(stream, schema=True)) == {"verdict": "approve"}


def test_answer_text_keeps_the_response_without_a_schema() -> None:
    stream = events.parse_stream(ev_result(PROSE_THEN_JSON, structured={"verdict": "approve"}))
    assert runner.answer_text(stream, schema=False) == PROSE_THEN_JSON


def test_answer_text_falls_back_to_the_response() -> None:
    stream = events.parse_stream(ev_result('{"a": 1}'))
    assert runner.answer_text(stream, schema=True) == '{"a": 1}'


def test_answer_text_without_a_result_is_empty() -> None:
    assert runner.answer_text(events.parse_stream(ev_init()), schema=True) == ""


def test_answer_check_sees_unparseable_text(tmp_path: Path) -> None:
    lines = (ev_init(), ev_result("not json"))
    c = runner.classify(
        _result(tmp_path, lines=lines),
        schema=True,
        timeout_s=600,
        answer_check=review_schema.reason,
    )
    assert c.reason == "answer does not match the review schema: not an object at $"


def test_cancelled_run_names_the_cancel(tmp_path: Path) -> None:
    result = _result(tmp_path, rc=None, sig=15)
    outcome = dataclasses.replace(result.outcome, cancelled=True)
    cancelled = dataclasses.replace(result, outcome=outcome)
    c = runner.classify(cancelled, schema=False, timeout_s=600)
    assert (c.status, c.reason, c.signal_received) == ("interrupted", "the job was cancelled", 15)
    plain = runner.classify(result, schema=False, timeout_s=600)
    assert plain.reason == "the wrapper received signal 15; agy was terminated"


def test_signal_before_start_says_agy_never_ran(tmp_path: Path) -> None:
    result = _result(tmp_path, rc=None, sig=2, lines=())
    outcome = dataclasses.replace(result.outcome, agy_started=False)
    c = runner.classify(dataclasses.replace(result, outcome=outcome), schema=False, timeout_s=600)
    assert (c.status, c.reason, c.signal_received) == (
        "interrupted",
        "the wrapper received signal 2 before agy started",
        2,
    )


def test_sandbox_refusal_makes_the_run_denied(tmp_path: Path) -> None:
    output = (
        "Command exited with code 1.\n\nCommand output:\nls: /Volumes: Operation not permitted\r\n"
    )
    lines = (
        ev_init(),
        ev_step(1, "run_command", "DONE", {"CommandLine": "ls /Volumes"}, output=output),
        ev_result("partial"),
    )
    c = runner.classify(_result(tmp_path, lines=lines), schema=False, timeout_s=600)
    assert (c.status, c.text) == ("denied", "partial")
    assert c.denials == [{"tool": "run_command", "target": "sandbox(ls /Volumes)"}]


RULE_DENY = DENY_MESSAGE.format(kind="read_file", arg="/w/.env")
DENIED_READ = [{"tool": "read_file", "target": "read_file(/w/.env)"}]


def _denied_step() -> str:
    return ev_step(1, "read_file", "ERROR", {"Path": "/w/.env"}, RULE_DENY)


@pytest.mark.parametrize("tail", [(ev_result(""),), (ev_result("  \n"),), ()])
def test_no_answer_after_a_denial_names_it(tmp_path: Path, tail: tuple[str, ...]) -> None:
    lines = (ev_init(), _denied_step(), *tail)
    c = runner.classify(_result(tmp_path, lines=lines), schema=False, timeout_s=600)
    assert (c.status, c.text) == ("error", None)
    assert c.reason == "agy stopped after a denied tool (read_file(/w/.env)) without an answer"
    assert c.denials == DENIED_READ


def test_agys_own_error_after_a_denial_keeps_its_reason(tmp_path: Path) -> None:
    lines = (ev_init(), _denied_step(), ev_result("", status="ERROR", error="API error: reset"))
    c = runner.classify(_result(tmp_path, lines=lines), schema=False, timeout_s=600)
    assert (c.status, c.reason) == (
        "error",
        f"agy run failed: API error: reset (see {tmp_path / 'agy.log'})",
    )
    assert c.denials == DENIED_READ


def test_no_answer_without_denials_keeps_todays_reasons(tmp_path: Path) -> None:
    empty = runner.classify(
        _result(tmp_path, lines=(ev_init(), ev_result(" "))), schema=False, timeout_s=600
    )
    missing = runner.classify(_result(tmp_path, lines=(ev_init(),)), schema=False, timeout_s=600)
    assert (empty.status, empty.reason, empty.denials) == (
        "error",
        "agy returned an empty answer",
        [],
    )
    assert (missing.status, missing.reason, missing.denials) == (
        "error",
        "agy produced no result event",
        [],
    )


COMMANDS_NOT_READY = (
    "the commands profile has not been validated on agy 1.5.8; run /agy-hp:setup to validate it"
)


def test_check_version_refuses_commands_on_a_binary_not_validated_for_them(
    fake_agy: Path,
) -> None:
    agy = locate.Resolved(str(fake_agy), "AGY_BIN")
    with pytest.raises(runner.RunRefused) as info:
        runner.check_version(agy, commands=True)
    assert (info.value.status, info.value.reason, info.value.version) == (
        "not-ready",
        COMMANDS_NOT_READY,
        "1.5.8",
    )
    assert runner.check_version(agy) == "1.5.8"
    assert runner.check_version(agy, validation=True, commands=True) == "1.5.8"
    locate.record_validated(locate.fingerprint(str(fake_agy), "1.5.8"), profiles=("commands",))
    assert runner.check_version(agy, commands=True) == "1.5.8"


def test_run_agy_refuses_a_commands_request_before_agy_starts(
    fake_agy: Path, tmp_path: Path
) -> None:
    req = runner.RunRequest(
        agy=locate.Resolved(str(fake_agy), "AGY_BIN"),
        overlay={},
        prompt="p",
        workdir=tmp_path,
        commands=True,
    )
    with pytest.raises(runner.RunRefused) as info:
        runner.run_agy(req)
    assert info.value.reason == COMMANDS_NOT_READY
    assert not (tmp_path / "record.json").exists()


@needs_safe_rmtree
@needs_nofollow_chmod
def test_prune_removes_a_run_a_command_made_unremovable() -> None:
    run_dir = runner.create_run_dir()
    locked = run_dir / "workspace" / "locked"
    locked.mkdir(parents=True)
    (locked / "f").write_text("x")
    locked.chmod(0)
    try:
        _aged(run_dir, 8)
        assert runner.prune_runs() == 1
        assert not run_dir.exists()
    finally:
        with contextlib.suppress(FileNotFoundError):
            locked.chmod(0o700)


@needs_safe_rmtree
def test_prune_continues_past_a_directory_it_cannot_remove(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stuck, old = runner.create_run_dir(), runner.create_run_dir()
    locked = stuck / "workspace" / "locked"
    locked.mkdir(parents=True)
    (locked / "f").write_text("x")
    locked.chmod(0)
    real_chmod = os.chmod

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        msg = "refused"
        raise PermissionError(msg)

    monkeypatch.setattr(os, "chmod", refuse)
    try:
        _aged(stuck, 8)
        _aged(old, 8)
        assert runner.prune_runs() == 1
        assert not old.exists()
        assert stuck.exists()
    finally:
        monkeypatch.setattr(os, "chmod", real_chmod)
        with contextlib.suppress(FileNotFoundError):
            real_chmod(locked, 0o700)


def test_run_agy_gives_agy_only_the_requested_environment(fake_agy: Path, tmp_path: Path) -> None:
    record = tmp_path / "env-record.json"
    req = runner.RunRequest(
        agy=locate.Resolved(str(fake_agy), "AGY_BIN"),
        overlay={},
        prompt="p",
        workdir=tmp_path,
        env={"FAKE_AGY_RECORD": str(record), "TMPDIR": str(tmp_path), "KEEP_ME": "1"},
    )
    runner.run_agy(req)
    seen = json.loads(record.read_text())
    assert {"FAKE_AGY_RECORD", "TMPDIR", "KEEP_ME"} <= set(seen["env"])
    assert "HOME" not in seen["env"]
    assert seen["tmpdir"] == str(tmp_path)


def test_run_agy_without_env_keeps_the_callers_environment(fake_agy: Path, tmp_path: Path) -> None:
    req = runner.RunRequest(
        agy=locate.Resolved(str(fake_agy), "AGY_BIN"), overlay={}, prompt="p", workdir=tmp_path
    )
    runner.run_agy(req)
    assert "HOME" in json.loads((tmp_path / "record.json").read_text())["env"]
