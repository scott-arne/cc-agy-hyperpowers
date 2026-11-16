"""The review schema shipped with agy-hp (``--schema builtin:review``) and its shape check.

agy 1.5.9's model backend rejects nullable types (``["integer", "null"]``),
so a finding's location keys are optional instead (spec, measured
2026-11-16). The JSON Schema uses only keywords that backend accepted.
"""

from __future__ import annotations

import json
from typing import Optional

NAME = "builtin:review"
VERDICTS = ("approve", "needs-attention")
SEVERITIES = ("critical", "high", "medium", "low")
TOP_KEYS = ("verdict", "findings", "summary")
FINDING_REQUIRED = ("severity", "title", "issue", "recommendation")
FINDING_ORDER = ("severity", "title", "file", "line", "issue", "recommendation")

SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": list(TOP_KEYS),
    "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": list(FINDING_REQUIRED),
                "properties": {
                    "severity": {"type": "string", "enum": list(SEVERITIES)},
                    "title": {"type": "string"},
                    "file": {"type": "string"},
                    "line": {"type": "integer", "minimum": 1},
                    "issue": {"type": "string"},
                    "recommendation": {"type": "string"},
                },
            },
        },
        "summary": {"type": "string"},
    },
}


def schema_bytes() -> bytes:
    """Return the schema as the bytes snapshotted to ``schema.json``.

    :returns: The UTF-8 JSON text.
    """
    return (json.dumps(SCHEMA, indent=2) + "\n").encode()


def _value_problem(key: str, value: object) -> Optional[str]:
    if key == "severity":
        if isinstance(value, str) and value in SEVERITIES:
            return None
        return f"not one of {', '.join(SEVERITIES)}"
    if key == "line":
        # bool is an int subclass, and JSON true must not pass as line 1.
        if isinstance(value, bool) or not isinstance(value, int):
            return "not an integer"
        return None if value >= 1 else "less than 1"
    return None if isinstance(value, str) else "not a string"


def _finding_problem(finding: object, path: str) -> Optional[str]:
    if not isinstance(finding, dict):
        return f"not an object at {path}"
    for key in FINDING_REQUIRED:
        if key not in finding:
            return f"missing key {key!r} at {path}"
    # key=str: a direct caller's dict may mix key types, which plain sorted()
    # cannot compare. String keys keep their usual order.
    extra = sorted(set(finding) - set(FINDING_ORDER), key=str)
    if extra:
        return f"unexpected key {extra[0]!r} at {path}"
    for key in FINDING_ORDER:
        if key in finding:
            problem = _value_problem(key, finding[key])
            if problem is not None:
                return f"{problem} at {path}.{key}"
    return None


def check(answer: object) -> Optional[str]:  # noqa: PLR0911 - one flat ordered ladder
    """Return the first way ``answer`` departs from the schema, or ``None``.

    The checks run in a fixed order (spec "The shipped review schema") so the
    same invalid answer always yields the same problem.

    :param answer: The parsed final answer; ``None`` when it was not JSON.
    :returns: ``"<problem> at <JSON path>"``, or ``None`` when it conforms.
    """
    if not isinstance(answer, dict):
        return "not an object at $"
    for key in TOP_KEYS:
        if key not in answer:
            return f"missing key {key!r} at $"
    extra = sorted(set(answer) - set(TOP_KEYS), key=str)
    if extra:
        return f"unexpected key {extra[0]!r} at $"
    verdict = answer["verdict"]
    if not (isinstance(verdict, str) and verdict in VERDICTS):
        return f"not one of {', '.join(VERDICTS)} at $.verdict"
    findings = answer["findings"]
    if not isinstance(findings, list):
        return "not an array at $.findings"
    for index, finding in enumerate(findings):
        problem = _finding_problem(finding, f"$.findings[{index}]")
        if problem is not None:
            return problem
    if not isinstance(answer["summary"], str):
        return "not a string at $.summary"
    return None


def reason(answer: object) -> Optional[str]:
    """Return the run's error reason when ``answer`` does not conform.

    :param answer: The parsed final answer; ``None`` when it was not JSON.
    :returns: The reason, or ``None`` when it conforms.
    """
    problem = check(answer)
    return None if problem is None else f"answer does not match the review schema: {problem}"
