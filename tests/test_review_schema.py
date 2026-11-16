from __future__ import annotations

import json
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agy_hp import review_schema

_text = st.text(max_size=20)
_findings = st.fixed_dictionaries(
    {
        "severity": st.sampled_from(review_schema.SEVERITIES),
        "title": _text,
        "issue": _text,
        "recommendation": _text,
    },
    optional={"file": _text, "line": st.integers(min_value=1, max_value=10**6)},
)
_answers = st.fixed_dictionaries(
    {
        "verdict": st.sampled_from(review_schema.VERDICTS),
        "findings": st.lists(_findings, max_size=4),
        "summary": _text,
    }
)
# (target, operation, key, value): one change that must make an answer invalid.
_MUTATIONS: list[tuple[str, str, str, object]] = [
    *(("top", "drop", key, None) for key in review_schema.TOP_KEYS),
    ("top", "set", "extra", 1),
    ("top", "set", "verdict", "maybe"),
    ("top", "set", "findings", {}),
    ("top", "set", "summary", 3),
    *(("finding", "drop", key, None) for key in review_schema.FINDING_REQUIRED),
    ("finding", "set", "extra", "x"),
    ("finding", "set", "severity", "urgent"),
    ("finding", "set", "line", 0),
    ("finding", "set", "line", True),
    ("finding", "set", "file", 7),
]


@given(_answers)
def test_conforming_answers_pass(answer: dict[str, Any]) -> None:
    assert review_schema.check(answer) is None


@given(_answers, st.data())
def test_single_mutation_is_rejected(answer: dict[str, Any], data: st.DataObject) -> None:
    choices = [m for m in _MUTATIONS if m[0] == "top" or answer["findings"]]
    target, operation, key, value = data.draw(st.sampled_from(choices))
    obj: dict[str, Any] = answer if target == "top" else answer["findings"][0]
    if operation == "drop":
        del obj[key]
    else:
        obj[key] = value
    assert review_schema.check(answer) is not None


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        ([], "not an object at $"),
        (None, "not an object at $"),
        ({"verdict": "approve", "summary": "s"}, "missing key 'findings' at $"),
        (
            {"verdict": "approve", "findings": [], "summary": "s", "zz": 1, "aa": 2},
            "unexpected key 'aa' at $",
        ),
        (
            {"verdict": "maybe", "findings": [], "summary": 1},
            "not one of approve, needs-attention at $.verdict",
        ),
        ({"verdict": "approve", "findings": {}, "summary": "s"}, "not an array at $.findings"),
        ({"verdict": "approve", "findings": [], "summary": 1}, "not a string at $.summary"),
    ],
)
def test_top_level_problems_in_fixed_order(answer: object, problem: str) -> None:
    assert review_schema.check(answer) == problem


def _finding(**changes: object) -> dict[str, object]:
    base: dict[str, object] = {
        "severity": "high",
        "title": "t",
        "file": "a.py",
        "line": 3,
        "issue": "i",
        "recommendation": "r",
    }
    base.update(changes)
    return {key: value for key, value in base.items() if value is not ...}


@pytest.mark.parametrize(
    ("finding", "problem"),
    [
        ("not a dict", "not an object at $.findings[1]"),
        (_finding(title=...), "missing key 'title' at $.findings[1]"),
        (_finding(zz=1, aa=2, severity="x"), "unexpected key 'aa' at $.findings[1]"),
        (
            _finding(severity="x", title=1),
            "not one of critical, high, medium, low at $.findings[1].severity",
        ),
        (_finding(title=1, line=0), "not a string at $.findings[1].title"),
        (_finding(file=7), "not a string at $.findings[1].file"),
        (_finding(line=0), "less than 1 at $.findings[1].line"),
        (_finding(line=True), "not an integer at $.findings[1].line"),
        (_finding(line="3"), "not an integer at $.findings[1].line"),
        (_finding(recommendation=None), "not a string at $.findings[1].recommendation"),
    ],
)
def test_finding_problems_in_fixed_order(finding: object, problem: str) -> None:
    answer = {"verdict": "approve", "findings": [_finding(), finding], "summary": "s"}
    assert review_schema.check(answer) == problem


def test_optional_location_keys() -> None:
    answer = {"verdict": "approve", "findings": [_finding(file=..., line=...)], "summary": "s"}
    assert review_schema.check(answer) is None


def test_reason_wraps_the_problem() -> None:
    assert review_schema.reason({"verdict": "approve"}) == (
        "answer does not match the review schema: missing key 'findings' at $"
    )
    assert review_schema.reason({"verdict": "approve", "findings": [], "summary": ""}) is None


def test_schema_uses_only_supported_keywords() -> None:
    allowed = {"type", "properties", "required", "items", "enum", "minimum", "additionalProperties"}

    def keywords(node: object) -> set[str]:
        if not isinstance(node, dict):
            return set()
        found = set(node) - {"properties"}
        for child in node.get("properties", {}).values():
            found |= keywords(child)
        return found | keywords(node.get("items"))

    assert keywords(review_schema.SCHEMA) <= allowed
    assert json.loads(review_schema.schema_bytes()) == review_schema.SCHEMA


def test_mixed_key_types_report_an_unexpected_key() -> None:
    # Direct callers may pass non-string keys; JSON never does.
    answer: dict[object, object] = {
        "verdict": "approve",
        "findings": [],
        "summary": "s",
        1: "x",
        "z": "y",
    }
    assert review_schema.check(answer) == "unexpected key 1 at $"
    finding: dict[object, object] = dict(_finding().items())
    finding.update({1: "x", "z": "y"})
    nested = {"verdict": "approve", "findings": [finding], "summary": "s"}
    assert review_schema.check(nested) == "unexpected key 1 at $.findings[0]"
