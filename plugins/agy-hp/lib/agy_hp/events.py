"""Parse agy's stream-json output (``--output-format stream-json``).

Each stdout line is one JSON object whose ``event`` key is ``init``,
``step_update`` or ``result``. The shapes were captured from agy 1.5.8
(tests/fixtures/stream-denial.jsonl); 1.5.9 changed the soft-deny wording. Lines
that are not JSON objects are ignored, so stray output on stdout cannot break parsing.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Optional

DENIAL_MARKERS = ("Permission denied for ", "auto-denied", ": user denied permission ")
# Greedy up to the last ")" that ends the message or precedes ".", so a
# command containing parentheses keeps them.
DENIED_RE = re.compile(r"Permission denied for (?P<kind>[a-z_]+)\((?P<arg>.*)\)(?:\.|$)", re.DOTALL)
AUTO_DENY_RE = re.compile(
    r'required the "(?P<kind>[a-z_]+)" permission that headless mode cannot prompt for'
)
# agy 1.5.9 words a headless soft-deny as "permission check failed for ...".
# The message repeats the argument, so a backreference pins the quoted text to
# the echoed one and a command containing quotes or parentheses stays intact.
# "unsandboxed" is the same denial for a run_command call that set
# BypassSandbox (agy 1.5.12, commands spec "Results").
SOFT_DENY_COMMAND_RE = re.compile(
    r'permission check failed for (?P<scope>command|unsandboxed) "(?P<arg>.*)": '
    r"user denied permission to run command:\n(?P=arg)(?:\n|$)",
    re.DOTALL,
)
SOFT_DENY_RE = re.compile(
    r'permission check failed for (?P<kind>[a-z_]+) "(?P<arg>.*)": '
    r"user denied permission for (?P=kind)\((?P=arg)\)(?:\n|$)",
    re.DOTALL,
)
# The run_command parameter holding the command line.
COMMAND_KEY = "CommandLine"
# agy writes a finished command step's output as "Command exited with code
# <n>." on its own line (after "Created At" and "Completed At" lines), a blank
# line, "Command output:" and the command's own output. The first such line
# is agy's header, so only it is read.
EXIT_LINE_RE = re.compile(r"^Command exited with code (\d+)\.?\s*$", re.MULTILINE)
# What agy's terminal sandbox prints when it refuses an access (spec fact 10).
REFUSAL_PHRASE = "operation not permitted"


class StreamError(Exception):
    """An event line is valid JSON nested too deeply to parse.

    It is raised rather than skipped: a skipped line could hide a completed
    read from the post-run read check.
    """


@dataclass(frozen=True)
class ToolStep:
    """The final state of one tool step."""

    tool: str
    state: str
    step_type: str
    parameters: dict[str, object]
    error: Optional[str]
    # tool_info.output: a command step's exit line and output.
    output: Optional[str] = None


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
    # The result event's structured_output when it is an object. With
    # --json-schema, agy puts the schema answer here; response may wrap it
    # in prose (measured on 1.5.10).
    structured_output: Optional[dict[str, object]] = None
    # The result event's error text. agy 1.5.12 puts the cause of a failed
    # run here ("authentication failed or timed out", an API error).
    result_error: Optional[str] = None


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
    :raises StreamError: If a line nests too deeply for the JSON parser.
    """
    init_tools: Optional[frozenset[str]] = None
    steps: dict[tuple[str, int], ToolStep] = {}
    result_text: Optional[str] = None
    result_status: Optional[str] = None
    result_error: Optional[str] = None
    structured: Optional[dict[str, object]] = None
    # Only "\n" ends an event: str.splitlines() also breaks on U+2028, U+2029
    # and U+0085, which JSON allows raw inside strings.
    for line in text.split("\n"):
        try:
            obj: object = json.loads(line)
        except ValueError:
            continue
        except RecursionError as exc:
            msg = "an agy event line is nested too deeply to check"
            raise StreamError(msg) from exc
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
                output=_str(info.get("output")),
            )
        elif event == "result":
            result_text = _str(body.get("response"))
            result_status = _str(body.get("status"))
            result_error = _str(body.get("error"))
            value = body.get("structured_output")
            structured = value if isinstance(value, dict) else None
    return Stream(
        init_tools, tuple(steps.values()), result_text, result_status, structured, result_error
    )


def is_sandbox_refusal(step: ToolStep) -> bool:
    """Return whether a completed command step was refused by agy's sandbox.

    agy reports a sandbox refusal as a DONE ``run_command`` step whose output
    says the command failed and contains "operation not permitted", with no
    error message (spec fact 10). A command that prints that phrase and fails
    for another reason is over-reported (commands spec "Residual risk").

    :param step: A parsed tool step.
    :returns: ``True`` for a refused command.
    """
    if step.tool != "run_command" or step.state != "DONE" or step.output is None:
        return False
    header = EXIT_LINE_RE.search(step.output)
    return (
        header is not None and int(header.group(1)) != 0 and REFUSAL_PHRASE in step.output.lower()
    )


def denials(stream: Stream) -> list[Denial]:
    """Return the tool steps that ended in a permission denial.

    Other tool errors (bad arguments, missing files) are not denials. The
    target is the ``<kind>(<arg>)`` text of a deny-rule message, or the
    step's first parameter value when the message carries none. Sandbox
    refusals (:func:`is_sandbox_refusal`) are denials of kind ``sandbox``; a
    denied ``BypassSandbox`` request has kind ``unsandboxed``.

    :param stream: The parsed stream.
    :returns: Denials in step order.
    """
    found: list[Denial] = []
    for step in stream.steps:
        if is_sandbox_refusal(step):
            arg = str(step.parameters.get(COMMAND_KEY, ""))
            found.append(
                Denial(step.tool, "sandbox", arg, f"sandbox({arg})", "refused by agy's sandbox")
            )
            continue
        message = step.error or ""
        if step.state != "ERROR" or not any(m in message for m in DENIAL_MARKERS):
            continue
        match = (
            DENIED_RE.search(message)
            or SOFT_DENY_COMMAND_RE.match(message)
            or SOFT_DENY_RE.match(message)
        )
        if match is not None:
            if "kind" not in match.groupdict():
                # "command", or "unsandboxed" for a denied BypassSandbox request.
                kind, arg = match["scope"], match["arg"]
                found.append(Denial(step.tool, kind, arg, f"{kind}({arg})", message))
                continue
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
