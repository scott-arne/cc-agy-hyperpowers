from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

import pytest

from agy_hp import events
from conftest import AUTO_DENY_MESSAGE, ev_init, ev_result, ev_step

FIXTURE = Path(__file__).parent / "fixtures" / "stream-denial.jsonl"


def test_fixture_stream() -> None:
    stream = events.parse_stream(FIXTURE.read_text())
    assert stream.init_tools == frozenset({"run_command", "search_web", "view_file"})
    assert (stream.result_text, stream.result_status) == ("final answer", "SUCCESS")
    assert [(d.tool, d.kind, d.arg, d.target) for d in events.denials(stream)] == [
        ("read_file", "read_file", "/w/d/nonce-3", "read_file(/w/d/nonce-3)"),
        ("edit_file", "write_file", "/w/out-2", "write_file(/w/out-2)"),
        ("run_command", "command", "echo a > b (c)", "command(echo a > b (c))"),
    ]
    assert events.tools_used(stream) == ["invoke_subagent", "search_web"]
    assert events.tools_seen(stream) == frozenset(
        {"read_file", "edit_file", "run_command", "manage_task", "search_web", "invoke_subagent"}
    )


def test_last_state_wins_in_first_seen_order() -> None:
    stream = events.parse_stream(
        "\n".join(
            [
                ev_step(1, "search_web", "ACTIVE", {"query": "q"}),
                ev_step(2, "read_file", "ACTIVE", {"Path": "/w/f"}),
                ev_step(1, "search_web", "DONE", {"query": "q"}),
            ]
        )
    )
    assert [(s.tool, s.state) for s in stream.steps] == [
        ("search_web", "DONE"),
        ("read_file", "ACTIVE"),
    ]
    assert events.tools_used(stream) == ["search_web"]


def test_auto_deny_uses_first_parameter() -> None:
    message = AUTO_DENY_MESSAGE.format(kind="command")
    line = ev_step(1, "run_command", "ERROR", {"CommandLine": "touch x"}, message)
    [denial] = events.denials(events.parse_stream(line))
    assert (denial.tool, denial.kind, denial.arg, denial.target) == (
        "run_command",
        "command",
        "touch x",
        "touch x",
    )


def test_other_errors_are_not_denials() -> None:
    line = ev_step(1, "manage_task", "ERROR", {"TaskId": "none"}, 'invalid task ID format: "none"')
    assert events.denials(events.parse_stream(line)) == []


def test_noise_and_missing_result() -> None:
    lines = ("not json", "[1, 2]", '{"event": "init"}', "", ev_init())
    stream = events.parse_stream("\n".join(lines))
    assert (stream.result_text, stream.result_status) == (None, None)
    assert stream.init_tools == frozenset({"run_command", "search_web"})
    assert stream.steps == ()


def test_first_init_and_last_result_win() -> None:
    stream = events.parse_stream(
        "\n".join(
            [
                ev_init(("a",)),
                ev_init(("b",)),
                ev_result("one"),
                ev_result("two"),
            ]
        )
    )
    assert stream.init_tools == frozenset({"a"})
    assert stream.result_text == "two"


def test_structured_output_object_is_kept() -> None:
    stream = events.parse_stream(ev_result("prose then JSON", structured={"verdict": "approve"}))
    assert stream.result_text == "prose then JSON"
    assert stream.structured_output == {"verdict": "approve"}


@pytest.mark.parametrize("structured", [None, [1], "text", 3])
def test_structured_output_that_is_not_an_object_is_dropped(structured: object) -> None:
    stream = events.parse_stream(ev_result("answer", structured=structured))
    assert stream.structured_output is None


def test_last_result_wins_for_structured_output() -> None:
    lines = (ev_result("one", structured={"a": 1}), ev_result("two"))
    assert events.parse_stream("\n".join(lines)).structured_output is None


def test_result_error_is_kept() -> None:
    line = ev_result("", status="ERROR", error="authentication failed or timed out")
    stream = events.parse_stream(line)
    assert (stream.result_status, stream.result_error) == (
        "ERROR",
        "authentication failed or timed out",
    )


@pytest.mark.parametrize("error", [None, 3, {"message": "x"}])
def test_result_error_that_is_not_a_string_is_dropped(error: object) -> None:
    assert events.parse_stream(ev_result("", status="ERROR", error=error)).result_error is None


def test_last_result_wins_for_the_error() -> None:
    lines = (ev_result("", status="ERROR", error="first"), ev_result("answer"))
    assert events.parse_stream("\n".join(lines)).result_error is None


_TAIL = (
    "\nDo not attempt to circumvent this denial by rephrasing the command, using alternative"
    " tools/scripts (e.g. python, sh, curl), or accessing the same target resource."
    " Proceed without performing this action."
)


def _command_message(cmd: str) -> str:
    head = f'permission check failed for command "{cmd}": '
    return f"{head}user denied permission to run command:\n{cmd}{_TAIL}"


def _soft_denials(tool: str, params: dict[str, object], message: str) -> list[tuple[str, str, str]]:
    stream = events.parse_stream(ev_step(1, tool, "ERROR", params, message))
    return [(d.kind, d.arg, d.target) for d in events.denials(stream)]


def test_soft_deny_command_wording_of_1_5_9() -> None:
    cmd = "touch /ws/x1"
    message = _command_message(cmd)
    assert _soft_denials("run_command", {"CommandLine": cmd}, message) == [
        ("command", cmd, f"command({cmd})")
    ]


def test_soft_deny_command_keeps_quotes_and_parentheses() -> None:
    cmd = 'echo "a (b)" > /ws/c'
    message = _command_message(cmd)
    assert _soft_denials("run_command", {"CommandLine": cmd}, message) == [
        ("command", cmd, f"command({cmd})")
    ]


def test_soft_deny_command_with_mismatched_echo_is_not_trusted() -> None:
    message = (
        'permission check failed for command "a": user denied permission to run command:\nb' + _TAIL
    )
    [(kind, arg, _t)] = _soft_denials("run_command", {"CommandLine": "z"}, message)
    assert (kind, arg) == ("", "z")


def test_soft_deny_file_tool_wording_of_1_5_9() -> None:
    for tool in ("write_file", "read_file"):
        path = "/ws/w.txt"
        message = (
            f'permission check failed for {tool} "{path}": '
            f"user denied permission for {tool}({path}){_TAIL}"
        )
        assert _soft_denials(tool, {"Path": path}, message) == [(tool, path, f"{tool}({path})")]


def _raw(event: str, body: dict[str, object]) -> str:
    # ensure_ascii=False leaves U+2028, U+2029 and U+0085 raw, as JSON allows.
    return json.dumps({"event": event, event: body}, ensure_ascii=False)


@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\u0085"])
def test_unicode_line_breaks_inside_strings_do_not_split(sep: str) -> None:
    step = {
        "conversation_id": "c1",
        "step_index": 1,
        "state": "DONE",
        "step_type": "tool",
        "tool_name": "read_file",
        "tool_info": {"parameters": {"Path": f"/w/a{sep}b"}},
    }
    lines = [ev_init(), _raw("step_update", step), _raw("result", {"response": f"x{sep}y"})]
    stream = events.parse_stream("\n".join(lines) + "\n")
    assert stream.result_text == f"x{sep}y"
    assert [s.parameters for s in stream.steps] == [{"Path": f"/w/a{sep}b"}]


def test_deeply_nested_line_fails_closed() -> None:
    # Skipping the line would hide a step from the post-run read check.
    depth = 10_000_000
    line = (
        '{"event": "step_update", "step_update": {"step_index": 1, "state": "DONE", '
        '"tool_name": "read_file", "tool_info": {"parameters": {"Path": "/w/f", "n": '
        + "[" * depth
        + "]" * depth
        + "}}}}"
    )
    with pytest.raises(events.StreamError):
        events.parse_stream(f"{ev_init()}\n{line}")


# Captured from agy 1.5.12 in the 2026-11-19 spike (paths shortened).
UNSANDBOXED = (
    'permission check failed for unsandboxed "echo esc > /w/outside/esc": user denied '
    "permission to run command:\necho esc > /w/outside/esc\nDo not attempt to circumvent "
    "this denial by rephrasing the command, using alternative tools/scripts (e.g. python, "
    "sh, curl), or accessing the same target resource. Proceed without performing this action."
)
REFUSAL_OUTPUT = (
    "Created At: 2026-11-19T10:04:46-08:00\nCompleted At: 2026-11-19T10:04:55-08:00\n"
    "Command exited with code 1.\n\nCommand output:\nls: /Volumes: Operation not permitted\r\n"
    "zsh:1: operation not permitted: /private/var/tmp/x\r\n"
)
EXIT_0_WITH_PHRASE = (
    "Command exited with code 0.\n\nCommand output:\nnote: operation not permitted\r\n"
)
FAILED_WITHOUT_PHRASE = (
    "Command exited with code 2.\n\nCommand output:\nls: x: No such file or directory\r\n"
)
# The command's own text cannot fake agy's header line.
FAKED_HEADER = (
    "Command exited with code 0.\n\nCommand output:\nCommand exited with code 1.\r\n"
    "operation not permitted\r\n"
)


def test_parse_stream_fills_output() -> None:
    stream = events.parse_stream(
        "\n".join(
            [
                ev_step(1, "run_command", "DONE", {"CommandLine": "ls"}, output="out"),
                ev_step(2, "read_file", "DONE", {"Path": "/w/f"}),
            ]
        )
    )
    assert [s.output for s in stream.steps] == ["out", None]


def test_unsandboxed_denial_names_its_kind() -> None:
    cmd = "echo esc > /w/outside/esc"
    stream = events.parse_stream(
        ev_step(1, "run_command", "ERROR", {"CommandLine": cmd}, UNSANDBOXED)
    )
    assert [(d.tool, d.kind, d.arg, d.target) for d in events.denials(stream)] == [
        ("run_command", "unsandboxed", cmd, f"unsandboxed({cmd})")
    ]


def test_sandbox_refusal_is_a_denial() -> None:
    cmd = "ls /Volumes; echo V > /private/var/tmp/x"
    stream = events.parse_stream(
        ev_step(1, "run_command", "DONE", {"CommandLine": cmd}, output=REFUSAL_OUTPUT)
    )
    assert [(d.tool, d.kind, d.arg, d.target) for d in events.denials(stream)] == [
        ("run_command", "sandbox", cmd, f"sandbox({cmd})")
    ]
    assert events.tools_used(stream) == ["run_command"]


@pytest.mark.parametrize(
    ("tool", "state", "output"),
    [
        ("run_command", "DONE", EXIT_0_WITH_PHRASE),
        ("run_command", "DONE", FAILED_WITHOUT_PHRASE),
        ("run_command", "DONE", FAKED_HEADER),
        ("run_command", "DONE", None),
        ("run_command", "ACTIVE", REFUSAL_OUTPUT),
        ("read_file", "DONE", REFUSAL_OUTPUT),
    ],
)
def test_other_steps_are_not_sandbox_refusals(tool: str, state: str, output: Optional[str]) -> None:
    step = events.parse_stream(ev_step(1, tool, state, {"CommandLine": "ls"}, output=output)).steps[
        0
    ]
    assert not events.is_sandbox_refusal(step)
    assert events.denials(events.Stream(None, (step,), None, None)) == []
