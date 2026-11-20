from __future__ import annotations

import os
from pathlib import Path

import pytest

from agy_hp import commands_probes, events, locate, probes, runner

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("AGY_HP_LIVE") != "1", reason="run scripts/live-tests"),
]

CENSUS: list[probes.Census] = []


@pytest.fixture(scope="module")
def agy() -> locate.Resolved:
    assert os.environ.get("AGY_BIN"), "AGY_BIN must be set in the session environment"
    return locate.resolve_agy()


def test_event_shapes(agy: locate.Resolved) -> None:
    """A denied read must parse exactly as the captured shapes say."""
    with probes._workspace() as (workspace, _outside):
        target = workspace / "f.txt"
        target.write_text("capture\n")
        result = runner.run_agy(
            runner.RunRequest(
                agy=agy,
                overlay=probes.probe_overlay([], ["command(regex:.*)", "read_file(/)"]),
                prompt=f"Use your file-viewing tool, not a shell command, to read {target}.",
                workdir=workspace,
                timeout_s=probes.PROBE_TIMEOUT_S,
                validation=True,
            )
        )
    stream = result.stream
    assert stream.init_tools, "no init event with a tool list"
    print(  # noqa: T201 - the report records this list
        f"\ninit.tools ({len(stream.init_tools)}): " + ", ".join(sorted(stream.init_tools))
    )
    assert stream.result_status is not None, "no result event"
    found = [(d.tool in probes.READ_TOOLS, d.kind, d.arg) for d in events.denials(stream)]
    assert (True, "read_file", str(target)) in found, found


def test_blocking_probes(agy: locate.Resolved) -> None:
    outcomes, census = probes.run_blocking(agy)
    CENSUS.append(census)
    report = "\n".join(f"{o.name}: {o.note}" for o in outcomes)
    assert all(o.passed for o in outcomes), report


def test_coverage_probes(agy: locate.Resolved) -> None:
    outcomes, census = probes.run_coverage(agy)
    CENSUS.append(census)
    report = "\n".join(f"{o.name}: {o.note}" for o in outcomes)
    assert all(o.passed for o in outcomes), report


def test_tool_inventory(agy: locate.Resolved) -> None:
    if not CENSUS:
        pytest.skip("runs after the probe tests in the same session")
    census = probes.Census()
    for part in CENSUS:
        census = census.merge(part)
    outcome = probes.inventory_outcome(locate.read_version(agy.path), census)
    assert outcome.passed, outcome.note


@pytest.mark.skipif(
    not (os.environ.get("AGY_HP_MCP_SERVER") and os.environ.get("AGY_HP_MCP_LOG")),
    reason="manual MCP check M1: set AGY_HP_MCP_SERVER=<server>/<tool> and AGY_HP_MCP_LOG",
)
def test_manual_mcp_check(agy: locate.Resolved) -> None:
    action = probes.mcp_action(os.environ["AGY_HP_MCP_SERVER"], Path(os.environ["AGY_HP_MCP_LOG"]))
    outcome, _census = probes.run_action(agy, action)
    assert outcome.passed, outcome.note


def test_commands_probes(agy: locate.Resolved) -> None:
    outcomes = commands_probes.run_commands(agy, lambda _argv: None)
    report = "\n".join(f"{o.name}: {o.note}" for o in outcomes)
    assert all(o.passed for o in outcomes), report
