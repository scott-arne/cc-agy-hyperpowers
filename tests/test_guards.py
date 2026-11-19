from __future__ import annotations

import os
from pathlib import Path

import pytest

from agy_hp import globmatch, guards, locate
from agy_hp.claude_rules import Rule

SRC = Path("/proj/.claude/settings.json")


def _agy(tmp_path: Path) -> locate.Resolved:
    real = tmp_path / "real" / "agy-wrapper"
    real.parent.mkdir()
    real.write_text("#!/bin/sh\n")
    real.chmod(0o755)
    link = tmp_path / "link"
    link.symlink_to(real)
    return locate.Resolved(str(link), "AGY_BIN")


@pytest.mark.parametrize(
    ("rule", "blocked"),
    [
        ("Bash", True),
        ("Bash(agy:*)", True),
        ("Bash(agy *)", True),
        ("Bash(agy --version)", True),
        ("Bash(agy models)", True),
        ("Bash(*agy*)", True),
        ('Bash("agy":*)', True),
        ("Bash(git:*)", False),
        ("Read(./x)", False),
    ],
)
def test_self_check_table(tmp_path: Path, rule: str, blocked: bool) -> None:
    agy = _agy(tmp_path)
    rules = [Rule(rule, "deny", SRC)]
    if blocked:
        with pytest.raises(guards.Blocked):
            guards.check_launch(rules, agy, None, env={"AGY_BIN": agy.path})
    else:
        guards.check_launch(rules, agy, None, env={"AGY_BIN": agy.path})


def test_self_check_real_path_and_literal_agy_bin(tmp_path: Path) -> None:
    agy = _agy(tmp_path)
    real = os.path.realpath(agy.path)
    for text in (f"Bash({real})", f"Bash({agy.path}:*)"):
        with pytest.raises(guards.Blocked):
            guards.check_launch([Rule(text, "deny", SRC)], agy, None, env={"AGY_BIN": agy.path})


def test_self_check_matches_run_argv(tmp_path: Path) -> None:
    agy = _agy(tmp_path)
    rules = [Rule("Bash(agy-wrapper -p*)", "deny", SRC)]
    guards.check_launch(rules, agy, None, env={})
    with pytest.raises(guards.Blocked):
        guards.check_launch(rules, agy, [agy.path, "-p", "hi", "--settings", "{}"], env={})


def test_ask_rule_blocks_with_hint(tmp_path: Path) -> None:
    agy = _agy(tmp_path)
    with pytest.raises(guards.Blocked) as info:
        guards.check_launch([Rule("Bash(agy:*)", "ask", SRC)], agy, None, env={})
    assert "Bash(" in info.value.reason
    assert str(locate.shim_path()) in info.value.reason


def test_deny_read_rules_do_not_affect_self_check(tmp_path: Path) -> None:
    agy = _agy(tmp_path)
    guards.check_launch([Rule("Read(//x)", "denyRead", SRC)], agy, None, env={})


def _patterns(tmp_path: Path, *texts: str) -> list[str]:
    rules = [Rule(t, "deny", tmp_path / "proj" / ".claude" / "settings.json") for t in texts]
    got = guards.read_patterns(rules, project_root=tmp_path / "proj", home=tmp_path / "home")
    assert got is not None
    return got


def test_wrapper_read_blocks_matching_paths(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".env").write_text("SECRET=1\n")
    pats = _patterns(tmp_path, "Read(**/.env)")
    with pytest.raises(guards.Blocked):
        guards.open_checked(str(proj / ".env"), pats)


def test_wrapper_read_any_depth(tmp_path: Path) -> None:
    nested = tmp_path / "proj" / "a" / "b"
    nested.mkdir(parents=True)
    top, deep = tmp_path / "proj" / ".env.local", nested / ".env.local"
    for f in (top, deep):
        f.write_text("S=1\n")
    for rule in ("Read(.env.*)", "Read(**/.env.*)"):
        pats = _patterns(tmp_path, rule)
        for f in (top, deep):
            with pytest.raises(guards.Blocked):
                guards.open_checked(str(f), pats)


def test_wrapper_read_middle_double_star(tmp_path: Path) -> None:
    src = tmp_path / "proj" / "src"
    (src / "a" / "secret").mkdir(parents=True)
    blocked = [src / "a" / "secret" / "k", src / "x"]
    blocked[1].mkdir()
    blocked[1] = blocked[1] / "secret"
    allowed = src / "a" / "secretx"
    for f in (*blocked, allowed):
        f.write_text("s")
    pats = _patterns(tmp_path, "Read(src/**/secret)")
    for f in blocked:
        with pytest.raises(guards.Blocked):
            guards.open_checked(str(f), pats)
    assert guards.open_checked(str(allowed), pats) == b"s"


def test_wrapper_read_star_stays_in_one_segment(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    (proj / "d").mkdir(parents=True)
    top, nested = proj / "a.md", proj / "d" / "b.md"
    for f in (top, nested):
        f.write_text("m")
    pats = _patterns(tmp_path, "Read(./*.md)")
    with pytest.raises(guards.Blocked):
        guards.open_checked(str(top), pats)
    assert guards.open_checked(str(nested), pats) == b"m"


def test_brace_set_refuses_every_wrapper_read(tmp_path: Path) -> None:
    rules = [Rule("Read(*.{pem,key})", "deny", SRC)]
    assert guards.read_patterns(rules, project_root=tmp_path, home=tmp_path) is None


def test_wrapper_read_directory_rule_covers_children(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    key = home / ".ssh" / "id"
    key.write_text("k")
    with pytest.raises(guards.Blocked):
        guards.open_checked(str(key), _patterns(tmp_path, "Read(~/.ssh)"))


def test_wrapper_read_symlink_both_ways(tmp_path: Path) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_text("s")
    link = tmp_path / "proj" / "link.txt"
    link.parent.mkdir()
    link.symlink_to(secret)
    with pytest.raises(guards.Blocked):
        guards.open_checked(str(link), _patterns(tmp_path, f"Read(/{secret})"))
    with pytest.raises(guards.Blocked):
        guards.open_checked(str(secret), _patterns(tmp_path, f"Read(/{link})"))


def test_wrapper_read_symlink_to_glob_named_dir(tmp_path: Path) -> None:
    real = tmp_path / "a[b]"
    lookalike = tmp_path / "ab"
    for d in (real, lookalike):
        d.mkdir()
        (d / "secret").write_text("s")
    link = tmp_path / "link"
    link.symlink_to(real)
    pats = _patterns(tmp_path, f"Read(/{link}/secret)")
    with pytest.raises(guards.Blocked):
        guards.open_checked(str(real / "secret"), pats)
    # The resolved directory's brackets are literal, not a character class.
    assert guards.open_checked(str(lookalike / "secret"), pats) == b"s"


def test_wrapper_read_allows_unmatched(tmp_path: Path) -> None:
    ok = tmp_path / "proj" / "notes.md"
    ok.parent.mkdir()
    ok.write_text("hello")
    assert guards.open_checked(str(ok), _patterns(tmp_path, "Read(./.env)")) == b"hello"


def test_malformed_read_rule_refuses_everything(tmp_path: Path) -> None:
    rules = [Rule("Read(", "deny", SRC)]
    assert guards.read_patterns(rules, project_root=tmp_path, home=tmp_path) is None
    f = tmp_path / "f"
    f.write_text("x")
    with pytest.raises(guards.Blocked):
        guards.open_checked(str(f), None)


def test_bare_read_blocks_everything(tmp_path: Path) -> None:
    f = tmp_path / "f"
    f.write_text("x")
    with pytest.raises(guards.Blocked):
        guards.open_checked(str(f), _patterns(tmp_path, "Read"))


def test_replaced_between_check_and_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "f"
    target.write_text("original")
    other = tmp_path / "other"
    other.write_text("swapped")
    real_open = guards._open_fd

    def swapping_open(path: str, flags: int) -> int:
        other.replace(target)
        return real_open(path, flags)

    monkeypatch.setattr(guards, "_open_fd", swapping_open)
    with pytest.raises(guards.ReadRaced):
        guards.open_checked(str(target), [])


def test_symlink_retargeted_after_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    allowed = tmp_path / "allowed"
    allowed.write_text("fine")
    secret = tmp_path / "secret"
    secret.write_text("TOPSECRET")
    link = tmp_path / "link"
    link.symlink_to(allowed)
    real_open = guards._open_fd

    def retarget_then_open(path: str, flags: int) -> int:
        link.unlink()
        link.symlink_to(secret)
        return real_open(path, flags)

    monkeypatch.setattr(guards, "_open_fd", retarget_then_open)
    with pytest.raises(guards.ReadRaced):
        guards.open_checked(str(link), [str(secret)])


def test_wrapper_read_blocks_case_variant_when_folding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / ".env").write_text("SECRET=1\n")
    pats = _patterns(tmp_path, "Read(**/.env)")
    # On a case-sensitive volume the variant does not exist, so only the
    # pattern check is under test: it must refuse before any read.
    with pytest.raises(guards.Blocked):
        guards.open_checked(str(proj / ".ENV"), pats)


def test_program_names_include_resolved_path_itself(tmp_path: Path) -> None:
    agy = _agy(tmp_path)
    assert agy.path in guards.program_names(agy, {})
    names = guards.program_names(agy, {"AGY_BIN": agy.path})
    assert len(names) == len(set(names))


def test_wrapper_read_blocks_decomposed_name_when_folding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    proj = tmp_path / "proj"
    proj.mkdir()
    # The file exists only under the NFD spelling; the deny is written in NFC.
    (proj / "café.txt").write_text("SECRET=1\n")
    pats = _patterns(tmp_path, "Read(**/café.txt)")
    with pytest.raises(guards.Blocked):
        guards.open_checked(str(proj / "café.txt"), pats)


@pytest.mark.parametrize("name", ["a[b]", "a*b", "a?b"])
def test_relative_rule_under_a_glob_named_root_refuses_wrapper_reads(
    tmp_path: Path, name: str
) -> None:
    root = tmp_path / name
    src = root / ".claude" / "settings.json"
    for text in ("Read(secrets/a)", "Read(./b)", "Read(/c)"):
        rules = [Rule(text, "deny", src)]
        assert guards.read_patterns(rules, project_root=root, home=tmp_path) is None


def test_glob_named_root_leaves_absolute_and_any_depth_rules_usable(tmp_path: Path) -> None:
    root = tmp_path / "a[b]"
    src = root / ".claude" / "settings.json"
    rules = [Rule(t, "deny", src) for t in ("Read(.env)", "Read(//etc/x)")]
    assert guards.read_patterns(rules, project_root=root, home=tmp_path) is not None


def test_refused_wrapper_read_message_names_glob_characters() -> None:
    with pytest.raises(guards.Blocked) as info:
        guards.open_checked("/x", None)
    assert "glob character" in info.value.reason


def test_open_checked_within_refuses_a_path_resolving_outside(tmp_path: Path) -> None:
    inside, outside = tmp_path / "proj", tmp_path / "elsewhere"
    inside.mkdir()
    outside.mkdir()
    (outside / "f").write_text("x")
    (inside / "link").symlink_to(outside / "f")
    (inside / "g").write_text("y")
    real = os.path.realpath(inside)
    with pytest.raises(guards.ReadRaced):
        guards.open_checked(str(inside / "link"), [], within=real)
    assert guards.open_checked(str(inside / "g"), [], within=real) == b"y"


def test_open_checked_too_large_is_an_unreadable_subclass(tmp_path: Path) -> None:
    f = tmp_path / "f"
    f.write_text("abc")
    with pytest.raises(guards.TooLarge):
        guards.open_checked(str(f), [], max_bytes=2)
    assert issubclass(guards.TooLarge, guards.Unreadable)


def test_unusable_read_rules_reason_is_shared() -> None:
    with pytest.raises(guards.Blocked) as info:
        guards.open_checked("/x", None)
    assert info.value.reason == guards.READ_RULES_UNUSABLE
