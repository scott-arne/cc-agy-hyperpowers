"""Parse agy's stream-json output (``--output-format stream-json``).

Each stdout line is one JSON object whose ``event`` key is ``init``,
``step_update`` or ``result``. The shapes were captured from agy 1.5.8
(tests/fixtures/stream-denial.jsonl). Lines that are not JSON objects are
ignored, so stray output on stdout cannot break parsing.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Optional

DENIAL_MARKERS = ("Permission denied for ", "auto-denied")
# Greedy up to the last ")" that ends the message or precedes ".", so a
# command containing parentheses keeps them.
DENIED_RE = re.compile(r"Permission denied for (?P<kind>[a-z_]+)\((?P<arg>.*)\)(?:\.|$)", re.DOTALL)
AUTO_DENY_RE = re.compile(
    r'required the "(?P<kind>[a-z_]+)" permission that headless mode cannot prompt for'
)


@dataclass(frozen=True)
class ToolStep:
    """The final state of one tool step."""

    tool: str
    state: str
    step_type: str
    parameters: dict[str, object]
    error: Optional[str]


@dataclass(frozen=True)
class Denial:
    """One tool step that ended in a permission denial."""

    tool: str
    kind: str
    arg: str
    target: str
    message: str


@dataclass(frozen=True)
class Stream:
    """What one agy run reported on stdout."""

    init_tools: Optional[frozenset[str]]
    steps: tuple[ToolStep, ...]
    result_text: Optional[str]
    result_status: Optional[str]


def _dict(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _str(value: object) -> Optional[str]:
    return value if isinstance(value, str) else None


def parse_stream(text: str) -> Stream:
    """Parse agy's stream-json stdout.

    A step is a tool step when it carries a ``tool_name``; ``invoke_subagent``
    arrives with ``step_type`` ``subagent`` and still counts. A step's final
    state is the state of its last event, keyed by conversation id and step
    index. The first ``init`` event with a tool list and the last ``result``
    event win.

    :param text: Content of ``events.jsonl``.
    :returns: The parsed stream.
    """
    init_tools: Optional[frozenset[str]] = None
    steps: dict[tuple[str, int], ToolStep] = {}
    result_text: Optional[str] = None
    result_status: Optional[str] = None
    for line in text.splitlines():
        try:
            obj: object = json.loads(line)
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        event = obj.get("event")
        body = _dict(obj.get(event)) if isinstance(event, str) else {}
        if event == "init" and init_tools is None:
            tools = body.get("tools")
            if isinstance(tools, list) and all(isinstance(t, str) for t in tools):
                init_tools = frozenset(tools)
        elif event == "step_update":
            tool, index = body.get("tool_name"), body.get("step_index")
            if not isinstance(tool, str) or not isinstance(index, int) or isinstance(index, bool):
                continue
            info = _dict(body.get("tool_info"))
            steps[(_str(body.get("conversation_id")) or "", index)] = ToolStep(
                tool=tool,
                state=_str(body.get("state")) or "",
                step_type=_str(body.get("step_type")) or "",
                parameters=_dict(info.get("parameters")),
                error=_str(_dict(info.get("error")).get("message")),
            )
        elif event == "result":
            result_text = _str(body.get("response"))
            result_status = _str(body.get("status"))
    return Stream(init_tools, tuple(steps.values()), result_text, result_status)


def denials(stream: Stream) -> list[Denial]:
    """Return the tool steps that ended in a permission denial.

    Other tool errors (bad arguments, missing files) are not denials. The
    target is the ``<kind>(<arg>)`` text of a deny-rule message, or the
    step's first parameter value when the message carries none.

    :param stream: The parsed stream.
    :returns: Denials in step order.
    """
    found: list[Denial] = []
    for step in stream.steps:
        message = step.error or ""
        if step.state != "ERROR" or not any(m in message for m in DENIAL_MARKERS):
            continue
        match = DENIED_RE.search(message)
        if match is not None:
            kind, arg = match.group("kind"), match.group("arg")
            found.append(Denial(step.tool, kind, arg, f"{kind}({arg})", message))
            continue
        auto = AUTO_DENY_RE.search(message)
        arg = str(next(iter(step.parameters.values()), ""))
        found.append(Denial(step.tool, auto.group("kind") if auto else "", arg, arg, message))
    return found


def tools_used(stream: Stream) -> list[str]:
    """Return the sorted, unique names of tools whose steps completed.

    :param stream: The parsed stream.
    :returns: Tool names.
    """
    return sorted({s.tool for s in stream.steps if s.state == "DONE"})


def tools_seen(stream: Stream) -> frozenset[str]:
    """Return the names of every tool step, in any state.

    :param stream: The parsed stream.
    :returns: Tool names.
    """
    return frozenset(s.tool for s in stream.steps)
