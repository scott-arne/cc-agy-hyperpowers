from __future__ import annotations

import pytest

from agy_hp import contract

KEYS = {
    "status",
    "exitCode",
    "reason",
    "profile",
    "model",
    "agyPath",
    "agyVersion",
    "denials",
    "toolsUsed",
    "restricted",
    "runDir",
    "resultPath",
    "text",
}


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["ask", "--format", "json", "--", "x"], True),
        (["ask", "--format=json", "--", "x"], True),
        (["ask", "--", "please --format json"], False),
        (["ask", "--", "--format", "json"], False),
        (["ask", "--format", "text"], False),
        (["ask", "--format"], False),
    ],
)
def test_wants_json(argv: list[str], expected: bool) -> None:
    assert contract.wants_json(argv) is expected


@pytest.mark.parametrize(
    ("status", "code"),
    [
        ("ok", 0),
        ("denied", 0),
        ("usage-error", 2),
        ("not-installed", 3),
        ("not-ready", 3),
        ("timeout", 4),
        ("error", 5),
        ("blocked-by-claude", 6),
    ],
)
def test_exit_codes(status: str, code: int) -> None:
    assert contract.Result(status).exit_code == code


@pytest.mark.parametrize(("sig", "code"), [(2, 130), (15, 143)])
def test_interrupted_exit_codes(sig: int, code: int) -> None:
    assert contract.Result("interrupted", signal_received=sig).exit_code == code


def test_to_json_has_every_key() -> None:
    out = contract.to_json(contract.Result("usage-error", reason="bad"))
    assert set(out) == KEYS
    assert out["exitCode"] == 2
    assert out["denials"] == []
    assert out["toolsUsed"] == []
    assert out["runDir"] is None


def test_tools_used_key() -> None:
    out = contract.to_json(contract.Result("ok", tools_used=["read_file", "search_web"]))
    assert out["toolsUsed"] == ["read_file", "search_web"]


def test_inline_text_boundary() -> None:
    assert contract.inline_text("a" * 8192) == "a" * 8192
    assert contract.inline_text("a" * 8193) is None
    assert contract.inline_text("é" * 4097) is None
    assert contract.inline_text(None) is None
