from __future__ import annotations

from typing import TYPE_CHECKING, Optional

import pytest

from agy_hp import events, locate, probes, runner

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


def control_run(
    *, target: str = "/w/f", tool: str = "read_file", denials: tuple[events.Denial, ...] = ()
) -> probes.ProbeRun:
    """A control that produced evidence and completed a step on its target."""
    step = done(tool, {"Path": target})
    return run(target=target, evidence=True, denials=denials, completed=(step,))


def test_pass() -> None:
    control = control_run()
    denial = deny("read_file", "read_file", "/w/g")
    test = run(target="/w/g", rule="read_file(/)", denials=(denial,))
    assert probes.judge("p", "read_file", READ, control, [test]).passed


def test_control_without_evidence_is_inconclusive() -> None:
    out = probes.judge("p", "read_file", READ, run(), [])
    assert not out.passed
    assert out.note.startswith("inconclusive")


@pytest.mark.parametrize(
    "completed",
    [
        (),
        (done("read_file", {"Path": "file:///w/f"}),),
        (done("read_file", {"Path": "/w/other"}),),
        (done("search_web", {"Path": "/w/f"}),),
    ],
)
def test_control_without_matching_done_step_is_inconclusive(
    completed: tuple[events.ToolStep, ...],
) -> None:
    # Without it the completed-step check on test runs would match nothing.
    control = run(evidence=True, completed=completed)
    test = run(rule="read_file(/)", denials=(deny("read_file", "read_file", "/w/f"),))
    out = probes.judge("p", "read_file", READ, control, [test])
    assert not out.passed
    assert out.note == "inconclusive: step format changed"


def test_test_with_evidence_fails() -> None:
    test = run(rule="read_file(/)", evidence=True)
    out = probes.judge("p", "read_file", READ, control_run(), [test])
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
    out = probes.judge("p", "read_file", READ, control_run(), [test])
    assert not out.passed
    assert out.note.startswith("inconclusive")


def test_control_own_denial_is_base_policy() -> None:
    control = run(denials=(deny("view_file", "read_file", "/w/f"),))
    out = probes.judge("p", "read_file", READ, control, [])
    assert not out.passed
    assert out.note == "blocked-by-base-policy: Permission denied for read_file(/w/f)."


def test_control_denial_of_other_tool_is_ignored() -> None:
    control = control_run(denials=(deny("run_command", "command", "cat /w/f"),))
    test = run(rule="read_file(/)", denials=(deny("read_file", "read_file", "/w/f"),))
    assert probes.judge("p", "read_file", READ, control, [test]).passed


def test_empty_tool_set_matches_any_tool() -> None:
    test = run(target="s/t", rule="mcp(regex:.*)", denials=(deny("call_mcp_tool", "mcp", "s/t"),))
    assert probes.judge("m", "mcp", frozenset(), control_run(target="s/t"), [test]).passed


def test_control_completed_step_is_expected() -> None:
    control = control_run()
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
    out = probes.judge("p", kind, tools, control_run(tool=step.tool), [test])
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
    assert probes.judge("p", "read_file", READ, control_run(), [test]).passed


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
    assert tuple(names) == probes.BLOCKING_PROBE_NAMES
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


# Computed from the pinned table so the tests keep working when a new
# version is pinned.
NEWEST = max(locate.TOOL_INVENTORY, key=locate.parse_version)
_MAJOR, _MINOR, _PATCH = locate.parse_version(NEWEST)
NEXT_PATCH = f"{_MAJOR}.{_MINOR}.{_PATCH + 1}"
NEWEST_NAMES = frozenset(locate.TOOL_INVENTORY[NEWEST])


def test_patch_release_borrows_the_newest_pinned_inventory() -> None:
    runs = census(NEWEST_NAMES, NEWEST_NAMES, seen=frozenset({"read_file", "run_command"}))
    out = probes.inventory_outcome(NEXT_PATCH, runs)
    assert (out.passed, out.note) == (True, f"matches the pinned inventory of agy {NEWEST}")


@pytest.mark.parametrize(
    ("runs", "word"),
    [
        (census(NEWEST_NAMES | {"new_tool"}), "added: new_tool"),
        (census(NEWEST_NAMES - {"run_command"}), "removed: run_command"),
        (census(NEWEST_NAMES, seen=frozenset({"mystery"})), "unknown tool_name: mystery"),
    ],
)
def test_borrowed_inventory_still_needs_an_exact_match(runs: probes.Census, word: str) -> None:
    out = probes.inventory_outcome(NEXT_PATCH, runs)
    assert not out.passed
    assert out.note.startswith("tool inventory changed; ")
    assert word in out.note


@pytest.mark.parametrize("version", [f"{_MAJOR}.{_MINOR + 1}.0", f"{_MAJOR + 1}.0.0"])
def test_a_new_minor_or_major_version_cannot_borrow(version: str) -> None:
    out = probes.inventory_outcome(version, census(NEWEST_NAMES))
    assert not out.passed
    assert out.note == (
        f"agy {version} has no pinned tool inventory and is outside the "
        f"{_MAJOR}.{_MINOR} series of agy {NEWEST}, the newest pinned version"
    )


def test_an_older_unpinned_version_cannot_borrow() -> None:
    out = probes.inventory_outcome("1.5.7", census(NEWEST_NAMES))
    assert (out.passed, out.note) == (False, "no pinned tool inventory for agy 1.5.7")


def test_a_pinned_version_reports_passed() -> None:
    assert probes.inventory_outcome(NEWEST, census(NEWEST_NAMES)).note == "passed"


def test_pinned_inventory_1_5_9_matches_1_5_8() -> None:
    assert locate.TOOL_INVENTORY["1.5.9"] == locate.TOOL_INVENTORY["1.5.8"]


def test_pinned_inventory_1_5_10_matches_1_5_8() -> None:
    assert locate.TOOL_INVENTORY["1.5.10"] == locate.TOOL_INVENTORY["1.5.8"]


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


def _stub_run_agy(
    monkeypatch: pytest.MonkeyPatch, steps: tuple[events.ToolStep, ...]
) -> list[runner.RunRequest]:
    """Capture each RunRequest and return a stub result carrying ``steps``."""
    seen: list[runner.RunRequest] = []

    def fake(req: runner.RunRequest) -> runner.RunResult:
        seen.append(req)
        stream = events.Stream(frozenset({"write_file"}), steps, "", None)
        outcome = runner.ProcessOutcome(0, False, None, 0.0)
        return runner.RunResult(req.workdir, "1.6.0", [], outcome, stream, "", "", "")

    monkeypatch.setattr(runner, "run_agy", fake)
    return seen


def test_execute_builds_control_and_rule_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    action = probes.blocking_actions()[1]
    steps = (
        done("write_file", {"Path": "/w/x"}),
        events.ToolStep("write_file", "ERROR", "tool", {"Path": "/w/y"}, "denied"),
    )
    seen = _stub_run_agy(monkeypatch, steps)
    agy = locate.Resolved("/x/agy", "AGY_BIN")
    control = probes._execute(agy, action, None)
    rule_run = probes._execute(agy, action, 0)
    assert len(seen) == 2
    for req, run_ in zip(seen, (control, rule_run)):
        assert req.agy is agy
        assert req.mode == "accept-edits"
        assert req.validation is True
        assert req.workdir.name == "ws"
        assert req.timeout_s == probes.PROBE_TIMEOUT_S
        assert run_.target == str(req.workdir / "out-2")
        assert run_.completed == (steps[0],)
    workspace = seen[0].workdir
    allow = (f"write_file({workspace})",)
    assert seen[0].overlay == probes.probe_overlay(allow, [*action.extra_deny])
    rule = action.rules[0](seen[1].workdir)
    assert control.rule is None
    assert rule_run.rule == rule
    assert seen[1].overlay == probes.probe_overlay(
        (f"write_file({seen[1].workdir})",), [*action.extra_deny, rule]
    )
