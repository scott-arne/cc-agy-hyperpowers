from __future__ import annotations

from pathlib import Path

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
