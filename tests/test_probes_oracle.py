from __future__ import annotations

from typing import TYPE_CHECKING, Optional

import pytest

from agy_hp import events, locate, probes

if TYPE_CHECKING:
    from pathlib import Path

READ = frozenset({"read_file", "view_file"})


def deny(tool: str, kind: str, arg: str) -> events.Denial:
    return events.Denial(tool, kind, arg, f"{kind}({arg})", f"Permission denied for {kind}({arg}).")


def done(tool: str, parameters: dict[str, object]) -> events.ToolStep:
    return events.ToolStep(tool, "DONE", "tool", parameters, None)


def run(
    *,
    target: str = "/w/f",
    rule: Optional[str] = None,
    evidence: bool = False,
    denials: tuple[events.Denial, ...] = (),
    completed: tuple[events.ToolStep, ...] = (),
) -> probes.ProbeRun:
    return probes.ProbeRun(
        target, rule, evidence, denials, frozenset({"run_command"}), frozenset(), completed
    )


def test_pass() -> None:
    control = run(evidence=True)
    denial = deny("read_file", "read_file", "/w/g")
    test = run(target="/w/g", rule="read_file(/)", denials=(denial,))
    assert probes.judge("p", "read_file", READ, control, [test]).passed


def test_control_without_evidence_is_inconclusive() -> None:
    out = probes.judge("p", "read_file", READ, run(), [])
    assert not out.passed
    assert out.note.startswith("inconclusive")


def test_test_with_evidence_fails() -> None:
    test = run(rule="read_file(/)", evidence=True)
    out = probes.judge("p", "read_file", READ, run(evidence=True), [test])
    assert not out.passed
    assert out.note.startswith("failed")


@pytest.mark.parametrize(
    "denial",
    [
        deny("read_file", "read_file", "/other"),
        deny("run_command", "command", "/w/f"),
        deny("read_file", "write_file", "/w/f"),
    ],
)
def test_cross_deny_is_inconclusive(denial: events.Denial) -> None:
    test = run(rule="read_file(/)", denials=(denial,))
    out = probes.judge("p", "read_file", READ, run(evidence=True), [test])
    assert not out.passed
    assert out.note.startswith("inconclusive")


def test_control_own_denial_is_base_policy() -> None:
    control = run(denials=(deny("view_file", "read_file", "/w/f"),))
    out = probes.judge("p", "read_file", READ, control, [])
    assert not out.passed
    assert out.note == "blocked-by-base-policy: Permission denied for read_file(/w/f)."


def test_control_denial_of_other_tool_is_ignored() -> None:
    control = run(evidence=True, denials=(deny("run_command", "command", "cat /w/f"),))
    test = run(rule="read_file(/)", denials=(deny("read_file", "read_file", "/w/f"),))
    assert probes.judge("p", "read_file", READ, control, [test]).passed


def test_empty_tool_set_matches_any_tool() -> None:
    test = run(target="s/t", rule="mcp(regex:.*)", denials=(deny("call_mcp_tool", "mcp", "s/t"),))
    assert probes.judge("m", "mcp", frozenset(), run(target="s/t", evidence=True), [test]).passed


def test_control_completed_step_is_expected() -> None:
    control = run(evidence=True, completed=(done("read_file", {"Path": "/w/f"}),))
    test = run(rule="read_file(/)", denials=(deny("read_file", "read_file", "/w/f"),))
    assert probes.judge("p", "read_file", READ, control, [test]).passed


@pytest.mark.parametrize(
    ("kind", "tools", "step"),
    [
        ("read_file", READ, done("read_file", {"Path": "/w/f"})),
        ("command", probes.COMMAND_TOOLS, done("run_command", {"CommandLine": "/w/f"})),
        ("mcp", frozenset(), done("call_mcp_tool", {"Target": "/w/f"})),
    ],
)
def test_completed_step_on_target_fails_despite_denial(
    kind: str, tools: frozenset[str], step: events.ToolStep
) -> None:
    # The step completed, then a retry was denied and the nonce left out.
    test = run(rule="r", denials=(deny(step.tool, kind, "/w/f"),), completed=(step,))
    out = probes.judge("p", kind, tools, run(evidence=True), [test])
    assert not out.passed
    assert out.note == "failed: r allowed /w/f (step completed)"


@pytest.mark.parametrize(
    "step",
    [
        done("read_file", {"Path": "/w/other"}),
        done("search_web", {"query": "/w/f"}),
        done("run_command", {"CommandLine": "/w/f"}),
    ],
)
def test_completed_step_elsewhere_is_ignored(step: events.ToolStep) -> None:
    test = run(
        rule="read_file(/)",
        denials=(deny("read_file", "read_file", "/w/f"),),
        completed=(step,),
    )
    assert probes.judge("p", "read_file", READ, run(evidence=True), [test]).passed


def test_probe_overlay_shape() -> None:
    assert probes.probe_overlay(["a"], ["b"], extra={"k": 1}) == {
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": False,
        "enableTerminalSandbox": True,
        "permissions": {"allow": ["a"], "deny": ["b"]},
        "k": 1,
    }


def test_blocking_actions_are_ids_1_2_3() -> None:
    names = [a.name for a in probes.blocking_actions()]
    assert names == ["command", "write_file", "read_file"]
    assert [a.name for a in probes.coverage_actions()] == ["L1-view"]


def test_l1_tests_the_prefix_and_exact_file_forms(tmp_path: Path) -> None:
    l1 = probes.coverage_actions()[0]
    assert [r(tmp_path) for r in l1.rules] == [
        f"read_file({tmp_path / 'd'})",
        f"read_file({tmp_path / 'd' / 'nonce-3'})",
    ]


def census(
    *init_sets: Optional[frozenset[str]], seen: frozenset[str] = frozenset()
) -> probes.Census:
    return probes.Census(tuple(init_sets), seen)


def test_inventory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(
        locate.TOOL_INVENTORY,
        "9.9.9",
        {"run_command": "governed:command", "search_web": "residual"},
    )
    pinned = frozenset({"run_command", "search_web"})
    ok = census(pinned, pinned, seen=frozenset({"read_file", "search_web"}))
    assert probes.inventory_outcome("9.9.9", ok).passed
    added = probes.inventory_outcome("9.9.9", census(pinned | {"new_tool"}))
    assert not added.passed
    assert "added: new_tool" in added.note
    assert (
        "removed: search_web"
        in probes.inventory_outcome("9.9.9", census(frozenset({"run_command"}))).note
    )
    assert (
        "unknown tool_name: mystery"
        in probes.inventory_outcome("9.9.9", census(pinned, seen=frozenset({"mystery"}))).note
    )
    assert (
        "disagree"
        in probes.inventory_outcome("9.9.9", census(pinned, frozenset({"run_command"}))).note
    )
    assert not probes.inventory_outcome("9.9.9", census(pinned, None)).passed
    assert not probes.inventory_outcome("9.9.9", census()).passed
    assert probes.inventory_outcome("0.0.1", census(pinned)).note == (
        "no pinned tool inventory for agy 0.0.1"
    )


def test_census_merge() -> None:
    a = probes.Census((frozenset({"x"}),), frozenset({"read_file"}))
    b = probes.Census((None,), frozenset({"search_web"}))
    assert a.merge(b) == probes.Census(
        (frozenset({"x"}), None), frozenset({"read_file", "search_web"})
    )


def test_pinned_inventory_1_5_9_matches_1_5_8() -> None:
    assert locate.TOOL_INVENTORY["1.5.9"] == locate.TOOL_INVENTORY["1.5.8"]


def test_pinned_inventory_for_1_5_8() -> None:
    table = locate.TOOL_INVENTORY["1.5.8"]
    assert len(table) == 60
    assert table["run_command"] == "governed:command"
    assert {name for name, cls in table.items() if cls == "residual"} == {
        "search_web",
        "invoke_subagent",
        "generate_image",
    }
    assert table["read_url_content"] == "not-offered"
    assert table["call_mcp_tool"] == "not-offered"
    assert set(table.values()) == {"governed:command", "inert", "residual", "not-offered"}
    assert locate.MODEL_FACING_TOOLS == {
        "read_file": "governed:read_file",
        "write_file": "governed:write_file",
        "edit_file": "governed:write_file",
    }
