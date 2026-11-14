from __future__ import annotations

import os
from typing import TYPE_CHECKING, Optional

import pytest

from agy_hp import events, readcheck
from conftest import ev_step

if TYPE_CHECKING:
    from pathlib import Path


def _stream(*steps: tuple[str, str, Optional[dict[str, object]]]) -> events.Stream:
    lines = [ev_step(i, tool, state, params) for i, (tool, state, params) in enumerate(steps)]
    return events.parse_stream("\n".join(lines))


def _read(path: object, state: str = "DONE") -> tuple[str, str, dict[str, object]]:
    return "read_file", state, {"Path": str(path)}


def _ids(*paths: Path) -> frozenset[tuple[int, int]]:
    return frozenset((p.stat().st_dev, p.stat().st_ino) for p in paths)


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = (tmp_path / "ws").resolve()
    root.mkdir()
    (root / ".env").write_text("secret")
    (root / "ok.txt").write_text("fine")
    return root


def _check(
    stream: events.Stream,
    ws: Path,
    *,
    profile: str = "read-only",
    denied: frozenset[tuple[int, int]] = frozenset(),
    patterns: Optional[list[str]] = None,
) -> list[str]:
    return readcheck.violations(
        stream,
        profile=profile,
        root=ws,
        denied=denied,
        patterns=[] if patterns is None else patterns,
    )


def test_clean_in_workspace_read_passes(ws: Path) -> None:
    assert _check(_stream(_read(ws / "ok.txt")), ws, denied=_ids(ws / ".env")) == []


def test_case_variant_of_a_denied_file(ws: Path) -> None:
    got = _check(_stream(_read(ws / ".ENV")), ws, denied=_ids(ws / ".env"))
    # On a case-sensitive volume the variant does not exist; the stat failure is a violation too.
    assert got == [str(ws / ".ENV")]


def test_symlink_to_a_denied_file(ws: Path) -> None:
    (ws / "alias").symlink_to(ws / ".env")
    assert _check(_stream(_read(ws / "alias")), ws, denied=_ids(ws / ".env")) == [str(ws / "alias")]


def test_hard_link_to_a_denied_file(ws: Path) -> None:
    os.link(ws / ".env", ws / "hard")
    assert _check(_stream(_read(ws / "hard")), ws, denied=_ids(ws / ".env")) == [str(ws / "hard")]


def test_file_outside_the_workspace(ws: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    assert _check(_stream(_read(outside)), ws) == [str(outside)]


def test_symlink_out_of_the_workspace(ws: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    (ws / "out").symlink_to(outside)
    assert _check(_stream(_read(ws / "out")), ws) == [str(ws / "out")]


def test_missing_path_parameter(ws: Path) -> None:
    got = _check(_stream(("read_file", "DONE", {})), ws)
    assert len(got) == 1


def test_unstatable_path(ws: Path) -> None:
    assert _check(_stream(_read(ws / "gone")), ws) == [str(ws / "gone")]


def test_sealed_profile_read(ws: Path) -> None:
    got = _check(_stream(_read(ws / "ok.txt")), ws, profile="sealed")
    assert got == [str(ws / "ok.txt")]


def test_path_matching_a_read_rule(ws: Path) -> None:
    pattern = str(ws / "ok.*")
    assert _check(_stream(_read(ws / "ok.txt")), ws, patterns=[pattern]) == [str(ws / "ok.txt")]


def test_malformed_rules_fail_closed(ws: Path) -> None:
    got = readcheck.violations(
        _stream(_read(ws / "ok.txt")),
        profile="read-only",
        root=ws,
        denied=frozenset(),
        patterns=None,
    )
    assert got == [str(ws / "ok.txt")]


def test_only_completed_read_steps_count(ws: Path, tmp_path: Path) -> None:
    stream = _stream(
        _read(tmp_path / "outside.txt", state="ERROR"),
        ("run_command", "DONE", {"Path": str(tmp_path)}),
        _read(ws / "ok.txt"),
    )
    assert _check(stream, ws) == []


def test_each_violating_path_is_listed_once_in_order(ws: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    stream = _stream(_read(outside), _read(ws / "ok.txt"), _read(ws / "gone"), _read(outside))
    assert _check(stream, ws) == [str(outside), str(ws / "gone")]


def test_relative_path_resolves_against_the_workspace(
    ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A same-named harmless file in the wrapper's cwd must not stand in for
    # the workspace file agy actually read.
    decoy = tmp_path / "elsewhere"
    decoy.mkdir()
    (decoy / ".env").write_text("harmless")
    monkeypatch.chdir(decoy)
    got = _check(_stream(_read(".env")), ws, denied=_ids(ws / ".env"))
    assert got == [".env"]
    assert _check(_stream(_read("ok.txt")), ws, denied=_ids(ws / ".env")) == []
