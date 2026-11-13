from __future__ import annotations

import fnmatch

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agy_hp import globmatch


@pytest.mark.parametrize(
    ("glob", "path", "expected"),
    [
        ("/**/.env", "/.env", True),
        ("/**/.env", "/p/a/b/.env", True),
        ("/**/.env", "/p/.envrc", False),
        ("/p/*.md", "/p/a.md", True),
        ("/p/*.md", "/p/d/a.md", False),
        ("/p/*", "/p/.hidden", True),
        ("/p/?.txt", "/p/a.txt", True),
        ("/p/?.txt", "/p/ab.txt", False),
        ("/p/[ab].env", "/p/b.env", True),
        ("/p/[ab].env", "/p/c.env", False),
        ("/p/src/**/secret", "/p/src/secret", True),
        ("/p/src/**/secret", "/p/src/a/b/secret", True),
        ("/p/src/**/secret", "/p/src/a/secretx", False),
        ("/p/build/**", "/p/build", True),
        ("/p/build/**", "/p/build/x/y", True),
        ("/p/**/**/k", "/p/k", True),
        ("/**", "/", True),
        ("/p/x", "/p/x/y", False),
    ],
)
def test_match_table(glob: str, path: str, expected: bool) -> None:
    assert globmatch.match(glob, path) is expected


@pytest.mark.parametrize(
    ("glob", "path", "expected"),
    [
        ("/h/.ssh", "/h/.ssh/id", True),
        ("/p/**/secrets", "/p/a/secrets/k", True),
        ("/p/*.md", "/p/notes.md/inner", True),
        ("/p/*.md", "/p/d/a.md", False),
        ("/p/x", "/p/xy", False),
        ("/", "/anything", True),
    ],
)
def test_covers_table(glob: str, path: str, expected: bool) -> None:
    assert globmatch.covers(glob, path) is expected


def _reference(glob: list[str], path: list[str]) -> bool:
    # A direct recursive segment matcher, independent of the dynamic program.
    if not glob:
        return not path
    if glob[0] == "**":
        return any(_reference(glob[1:], path[i:]) for i in range(len(path) + 1))
    return bool(path) and fnmatch.fnmatchcase(path[0], glob[0]) and _reference(glob[1:], path[1:])


_name = st.text(alphabet="ab.-", min_size=1, max_size=3).filter(lambda s: s not in (".", ".."))
_glob_segment = st.one_of(
    _name, st.just("*"), st.just("**"), st.just("?"), st.just("[ab]"), st.just(".*"), st.just("a*")
)


@given(st.lists(_glob_segment, max_size=5), st.lists(_name, max_size=5))
def test_match_agrees_with_reference(glob: list[str], path: list[str]) -> None:
    text_glob, text_path = "/" + "/".join(glob), "/" + "/".join(path)
    assert globmatch.match(text_glob, text_path) == _reference(glob, path)


@given(st.lists(_glob_segment, max_size=5), st.lists(_name, max_size=5))
def test_covers_is_match_on_some_ancestor(glob: list[str], path: list[str]) -> None:
    text_glob = "/" + "/".join(glob)
    expected = any(_reference(glob, path[:i]) for i in range(len(path) + 1))
    assert globmatch.covers(text_glob, "/" + "/".join(path)) == expected


@pytest.mark.parametrize("fold", [True, False])
def test_case_folding_switch(monkeypatch: pytest.MonkeyPatch, fold: bool) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", fold)
    assert globmatch.match("/**/.env", "/p/.ENV") is fold
    assert globmatch.match("/P/**/.Env", "/p/a/.ENV") is fold
    assert globmatch.covers("/p/Secrets", "/P/SECRETS/x") is fold
    assert globmatch.match("/**/.env", "/p/.env") is True


def test_normalization_fold_keeps_metacharacters(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    assert globmatch.match("/p/caf\u00e9.*", "/p/cafe\u0301.TXT")
    assert globmatch.match("/p/caf?.txt", "/p/cafe\u0301.txt")
    assert globmatch.match("/p/caf[\u00e9x].txt", "/p/cafe\u0301.txt")
    assert globmatch.match("/p/[a-c]x", "/p/Bx")
    assert globmatch.match("/p/*/x", "/p/a/x")
    assert globmatch.match("/p/*", "/p/a/x") is False
