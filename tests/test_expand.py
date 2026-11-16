from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest

from agy_hp import expand, globmatch

# The symlinked /tmp of macOS is the case the spelling test needs.
TMP = Path("/tmp")


def _expand(
    root: Path, *globs: str, read: tuple[str, ...] = (), cap: int = expand.ENTRY_CAP
) -> expand.Expansion:
    return expand.expand(root, globs, (*globs, *read), cap=cap)


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = (tmp_path / "ws").resolve()
    (root / "a" / "b").mkdir(parents=True)
    for rel in (".env", "a/.env", "a/b/.env", "a/b/.envrc", "notes.md"):
        (root / rel).write_text("x")
    (root / ".gitignore").write_text(".env\n")
    return root


def test_nested_dot_and_ignored_matches(ws: Path) -> None:
    got = _expand(ws, "/**/.env")
    assert got.failure is None
    assert got.paths == (str(ws / ".env"), str(ws / "a" / ".env"), str(ws / "a" / "b" / ".env"))
    assert got.deny_paths == got.paths
    assert got.restricted == ()


def test_matched_directory_is_one_deny_and_not_descended(ws: Path) -> None:
    (ws / "a" / "b" / "secrets").mkdir()
    (ws / "a" / "b" / "secrets" / "secrets").write_text("x")
    got = _expand(ws, "/**/secrets")
    assert got.paths == (str(ws / "a" / "b" / "secrets"),)


def test_middle_double_star(ws: Path) -> None:
    (ws / "src" / "x").mkdir(parents=True)
    (ws / "src" / "secret").write_text("x")
    (ws / "src" / "x" / "secret").write_text("x")
    (ws / "src" / "x" / "secretx").write_text("x")
    got = _expand(ws, f"{ws}/src/**/secret")
    assert got.paths == (str(ws / "src" / "secret"), str(ws / "src" / "x" / "secret"))


def test_glob_matching_the_root_denies_the_root(ws: Path) -> None:
    assert _expand(ws, f"{ws}/**").paths == (str(ws),)


def test_matching_symlink_denies_itself_and_its_workspace_target(ws: Path) -> None:
    (ws / "config.txt").write_text("x")
    (ws / "a" / "secret.pem").symlink_to(ws / "config.txt")
    got = _expand(ws, "/**/*.pem")
    assert got.paths == (str(ws / "a" / "secret.pem"), str(ws / "config.txt"))


def test_matching_symlink_denies_its_target_under_a_case_variant_root(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On APFS the link target may spell the root in another case and still lie inside it.
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    (ws / "config.txt").write_text("x")
    (ws / "a" / "secret.pem").symlink_to(ws.parent / ws.name.upper() / "config.txt")
    got = _expand(ws, "/**/*.pem")
    assert str(ws / "config.txt") in got.paths


def test_symlink_to_covered_target_is_denied_by_its_own_path(ws: Path, tmp_path: Path) -> None:
    outside = tmp_path / "home" / ".ssh"
    outside.mkdir(parents=True)
    (outside / "id").write_text("k")
    (ws / "key").symlink_to(outside / "id")
    got = _expand(ws, "/**/.env", read=(str(outside.resolve()),))
    assert str(ws / "key") in got.paths
    assert all(not p.startswith(str(tmp_path / "home")) for p in got.paths)


def test_symlinked_directory_outside_is_not_followed(ws: Path, tmp_path: Path) -> None:
    outside = tmp_path / "out"
    outside.mkdir()
    (outside / ".env").write_text("x")
    (ws / "link").symlink_to(outside, target_is_directory=True)
    got = _expand(ws, "/**/.env")
    assert str(ws / "link" / ".env") not in got.paths
    assert str(outside / ".env") not in got.paths


def test_symlinked_root_is_matched_under_both_spellings(ws: Path, tmp_path: Path) -> None:
    alias = tmp_path / "alias"
    alias.symlink_to(ws, target_is_directory=True)
    got = expand.expand(alias, (f"{alias}/notes.md",), (f"{alias}/notes.md",))
    assert got.paths == tuple(sorted((str(alias / "notes.md"), str(ws / "notes.md"))))


def test_entry_cap_fails_closed(ws: Path) -> None:
    got = _expand(ws, "/**/.env", cap=3)
    assert got.failure is not None
    assert got.failure.startswith("glob expansion: more than 3 entries")
    assert got.deny_paths == ("/",)
    assert got.restricted == (("read_file", got.failure),)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads unreadable directories")
def test_unreadable_directory_fails_closed(ws: Path) -> None:
    locked = ws / "a" / "b"
    locked.chmod(0)
    try:
        got = _expand(ws, "/**/.env")
    finally:
        locked.chmod(0o755)
    assert got.failure is not None
    assert "cannot read" in got.failure
    assert got.deny_paths == ("/",)


def _tree(tmp_path: Path) -> Path:
    base = tmp_path.resolve()
    (base / "a" / "ws").mkdir(parents=True)
    (base / "a" / "sibdir").mkdir()
    (base / "a" / "sib.txt").write_text("x")
    (base / "a" / "ws" / "inside.txt").write_text("x")
    (base / "top.txt").write_text("x")
    return base


def test_complement_denies_siblings_at_every_level(tmp_path: Path) -> None:
    base = _tree(tmp_path)
    ws = base / "a" / "ws"
    got = expand.complement(ws)
    assert got.failure is None
    for path in (base / "a" / "sibdir", base / "a" / "sib.txt", base / "top.txt"):
        assert str(path) in got.paths
    assert any(Path(p).parent == Path("/") for p in got.paths)
    for path in (Path("/"), base, base / "a", ws):
        assert str(path) not in got.paths
    assert not [p for p in got.paths if p.startswith(f"{ws}/")]
    assert list(got.paths) == sorted(set(got.paths))


def test_complement_covers_both_spellings_of_a_symlinked_ancestor(tmp_path: Path) -> None:
    base = _tree(tmp_path)
    alias = base / "alias"
    alias.symlink_to(base / "a", target_is_directory=True)
    got = expand.complement(alias / "ws")
    for path in (base / "a" / "sib.txt", alias / "sib.txt", alias / "sibdir", base / "top.txt"):
        assert str(path) in got.paths
    for path in (alias, base / "a", alias / "ws", base / "a" / "ws"):
        assert str(path) not in got.paths


@pytest.mark.skipif(not TMP.is_symlink(), reason="/tmp is not a symlink here")
def test_complement_spells_tmp_siblings_both_ways() -> None:
    with tempfile.TemporaryDirectory(dir=TMP) as raw:
        spelled = Path(raw)
        (spelled / "ws").mkdir()
        (spelled / "other").write_text("x")
        real = spelled.resolve()
        got = expand.complement(spelled / "ws")
    assert str(spelled / "other") in got.paths
    assert str(real / "other") in got.paths
    assert not {str(TMP), str(real.parent), str(spelled), str(real)} & set(got.paths)


def test_complement_of_root_is_empty() -> None:
    assert expand.complement(Path("/")) == expand.Expansion(())


@pytest.mark.skipif(os.geteuid() == 0, reason="root lists unreadable directories")
def test_complement_listing_error_fails_closed(tmp_path: Path) -> None:
    base = _tree(tmp_path)
    (base / "a").chmod(0o311)
    try:
        got = expand.complement(base / "a" / "ws")
    finally:
        (base / "a").chmod(0o755)
    assert got.failure is not None
    assert got.failure.startswith(f"workspace complement: cannot read {base / 'a'}:")
    assert got.deny_paths == ("/",)
    assert got.restricted == (("read_file", got.failure),)


def test_complement_cap_fails_closed(tmp_path: Path) -> None:
    got = expand.complement(_tree(tmp_path) / "a" / "ws", cap=2)
    assert got.failure == "workspace complement: more than 2 entries"
    assert got.deny_paths == ("/",)


def test_launch_denies_merge_the_complement_and_the_walk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A fixed complement keeps the test independent of other processes'
    # entries in the shared temporary directory.
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", False)
    ws = _tree(tmp_path) / "a" / "ws"
    (ws / ".env").write_text("x")
    fixed = expand.Expansion(("/elsewhere/x",), None, 3)
    monkeypatch.setattr(expand, "complement", lambda _root, **_kw: fixed)
    got = expand.launch_denies(ws, ("/**/.env",), ("/**/.env",))
    assert got == expand.Expansion(("/elsewhere/x", str(ws / ".env")), None, 5)
    assert expand.launch_denies(ws, (), ()) == fixed


def test_launch_denies_share_one_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _tree(tmp_path) / "a" / "ws"
    monkeypatch.setattr(
        expand, "complement", lambda _root, *, cap: expand.Expansion(("/elsewhere/x",), None, cap)
    )
    got = expand.launch_denies(ws, ("/**/.env",), ("/**/.env",), cap=4)
    assert got.failure == f"glob expansion: more than 4 entries under {ws}"
    assert got.deny_paths == ("/",)


def test_launch_denies_stop_at_a_failed_complement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed = expand.Expansion((), "workspace complement: cannot read /x: denied")

    def no_walk(*_args: object, **_kwargs: object) -> expand.Expansion:
        msg = "the walk must not run after a failed complement"
        raise AssertionError(msg)

    monkeypatch.setattr(expand, "complement", lambda _root, **_kw: failed)
    monkeypatch.setattr(expand, "expand", no_walk)
    assert expand.launch_denies(_tree(tmp_path), ("/**/.env",), ("/**/.env",)) == failed


def test_expansion_denies_case_variant_when_folding(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    (ws / "a" / "c").mkdir()
    (ws / "a" / "c" / ".ENV").write_text("x")
    got = _expand(ws, "/**/.env")
    assert str(ws / "a" / "c" / ".ENV") in got.paths


def test_expansion_denies_decomposed_name_when_folding(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    (ws / "a" / "c").mkdir()
    (ws / "a" / "c" / "café.txt").write_text("x")
    got = _expand(ws, "/**/caf\u00e9.txt")
    assert str(ws / "a" / "c" / "café.txt") in got.paths


def test_below_matches_the_root_under_full_case_folding(monkeypatch: pytest.MonkeyPatch) -> None:
    # APFS opens "stra\u00dfe" as "strasse", so either spelling of the root holds the path.
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    assert expand._below("/p/STRASSE/x", "/p/stra\u00dfe") == "x"
    assert expand._below("/p/stra\u00dfe/x", "/p/STRASSE") == "x"
    assert expand._below("/p/\u03c2/x", "/p/\u03a3") == "x"
    assert expand._below("/p/other/x", "/p/stra\u00dfe") is None


def _stat_id(path: Path) -> tuple[int, int]:
    info = path.stat()
    return info.st_dev, info.st_ino


def _launch(
    ws: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    globs: tuple[str, ...] = (),
    literal: tuple[str, ...] = (),
    cap: int = expand.ENTRY_CAP,
) -> expand.Expansion:
    # A fixed empty complement keeps the counts independent of the host's directories.
    monkeypatch.setattr(expand, "complement", lambda _root, **_kw: expand.Expansion((), None, 0))
    return expand.launch_denies(ws, globs, globs, cap=cap, literal=literal)


def _spellings(rel: str) -> set[str]:
    letters = [i for i, c in enumerate(rel) if c.isascii() and c.isalpha()]
    out = set()
    for mask in range(1 << len(letters)):
        chars = list(rel)
        for bit, i in enumerate(letters):
            if mask >> bit & 1:
                chars[i] = chars[i].swapcase()
        out.add("".join(chars))
    return out


def test_case_variants_of_a_literal_rule(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    got = _launch(ws, monkeypatch, literal=(str(ws / ".env"),))
    spellings = _spellings(".env")
    assert len(spellings) == 8
    assert set(got.paths) == {str(ws / s) for s in spellings} - {str(ws / ".env")}
    assert got.visited == 7


def test_case_variants_of_a_matched_glob_vary_directory_letters(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    got = _launch(ws, monkeypatch, globs=("/**/.env",))
    assert str(ws / "A" / "B" / ".ENV") in got.paths
    assert str(ws / "a" / "B" / ".eNv") in got.paths
    # a/b/.env has 5 ASCII letters: 31 new spellings, none of them the original.
    assert str(ws / "a" / "b" / ".env") in got.paths
    assert {p for p in got.paths if p.lower() == str(ws / "a" / "b" / ".env").lower()} == {
        str(ws / s) for s in _spellings("a/b/.env")
    }


def test_case_variants_cover_both_root_spellings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    real = (tmp_path / "real").resolve()
    real.mkdir()
    (real / ".env").write_text("x")
    link = tmp_path / "link"
    link.symlink_to(real)
    got = _launch(link, monkeypatch, globs=("/**/.env",))
    for root in (str(link), str(real)):
        assert f"{root}/.ENV" in got.paths
        assert f"{root}/.eNv" in got.paths


def test_case_variants_of_a_literal_spelling_the_root_in_another_case(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    odd = str(ws).swapcase() + "/.env"
    got = _launch(ws, monkeypatch, literal=(odd,))
    spellings = _spellings(".env")
    # Re-rooted under the spelled root; the odd-case literal is already denied.
    assert {str(ws / s) for s in spellings} <= set(got.paths)
    assert odd not in got.paths


def test_case_variants_skipped_when_case_sensitive(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", False)
    got = _launch(ws, monkeypatch, literal=(str(ws / ".env"),))
    assert got.paths == ()


def test_case_variants_ignore_paths_outside_the_workspace(
    ws: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    got = _launch(ws, monkeypatch, literal=(str(tmp_path / "other" / ".env"),))
    assert got.paths == ()


def test_case_variant_cap_counts_new_entries(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    assert _launch(ws, monkeypatch, literal=(str(ws / ".env"),), cap=7).failure is None
    got = _launch(ws, monkeypatch, literal=(str(ws / ".env"),), cap=6)
    assert got.failure is not None
    assert got.deny_paths == ("/",)


def test_case_variant_cap_is_checked_before_generating(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    # 2**60 spellings: generating them would never finish.
    got = _launch(ws, monkeypatch, literal=(str(ws / ("a" * 60)),))
    assert got.failure is not None
    assert "case variants" in got.failure
    assert got.deny_paths == ("/",)


def test_launch_denies_record_inodes_of_denied_files(
    ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", False)
    (ws / "link").symlink_to(ws / "notes.md")
    got = _launch(ws, monkeypatch, globs=("/**/.env", "/link"), literal=(str(ws / "notes.md"),))
    assert {_stat_id(ws / ".env"), _stat_id(ws / "a" / ".env"), _stat_id(ws / "notes.md")} <= (
        got.inodes
    )
    # Directories are not recorded: only files can be read.
    assert _stat_id(ws / "a") not in got.inodes


def test_literal_paths_picks_exact_read_denies() -> None:
    deny = ("read_file(/w/.env)", "read_file(/)", "read_file(regex:.*)", "read_url(x)", "x")
    assert expand.literal_paths(deny) == ("/w/.env",)
