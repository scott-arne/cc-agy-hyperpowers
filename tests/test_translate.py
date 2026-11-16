from __future__ import annotations

import fnmatch
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agy_hp import globmatch, translate
from agy_hp.claude_rules import Rule

ROOT = Path("/proj")
HOME = Path("/home/u")
SRC = ROOT / ".claude" / "settings.json"


def _t(*texts: str) -> translate.Translated:
    rules = [Rule(t, "deny", SRC) for t in texts]
    return translate.translate(rules, project_root=ROOT, home=HOME)


@pytest.mark.parametrize(
    ("rule", "deny"),
    [
        ("Read(//etc/passwd)", "read_file(/etc/passwd)"),
        ("Read(~/.ssh)", "read_file(/home/u/.ssh)"),
        ("Read(/conf/x)", "read_file(/proj/.claude/conf/x)"),
        ("Read(./.env)", "read_file(/proj/.env)"),
        ("Read(secrets/a.txt)", "read_file(/proj/secrets/a.txt)"),
        ("Read(~/.aws/*.json)", "read_file(/home/u/.aws)"),
        ("Read(//etc/**/key)", "read_file(/etc)"),
        ("Read", "read_file(/)"),
        ("WebFetch(domain:example.com)", "read_url(example.com)"),
        ("WebFetch", "read_url(regex:.*)"),
    ],
)
def test_translation_table(rule: str, deny: str) -> None:
    out = _t(rule)
    assert out.deny == (deny,)
    assert out.restricted == ()
    assert out.expand == ()


@pytest.mark.parametrize(
    ("rule", "glob"),
    [
        ("Read(.env)", "/**/.env"),
        ("Read(.env.*)", "/**/.env.*"),
        ("Read(**/.env)", "/**/.env"),
        ("Read(**/**/.env)", "/**/.env"),
        ("Read(**/*.pem)", "/**/*.pem"),
        ("Read(**/secrets/key)", "/**/secrets/key"),
        ("Read([ab].env)", "/**/[ab].env"),
        ("Read(./build/**)", "/proj/build/**"),
        ("Read(src/**/secret)", "/proj/src/**/secret"),
        ("Read(/sub/*.txt)", "/proj/.claude/sub/*.txt"),
        ("Read(./*)", "/proj/*"),
    ],
)
def test_globs_inside_the_workspace_are_expanded(rule: str, glob: str) -> None:
    out = _t(rule)
    assert out.expand == (glob,)
    assert out.deny == ()
    assert out.restricted == ()


def test_prefix_covering_the_workspace_is_restricted() -> None:
    rule = "Read(//pro*/x)"
    out = _t(rule)
    assert out.deny == ("read_file(/)",)
    assert out.restricted == (("read_file", rule),)
    assert out.expand == ()


@pytest.mark.parametrize(
    "rule", ["Bash", "Bash(git push:*)", "Edit(./x)", "Write", "NotebookEdit", "mcp__s__t", "Agent"]
)
def test_ignored_rules(rule: str) -> None:
    assert _t(rule) == translate.Translated((), ())


@pytest.mark.parametrize(
    ("rule", "category", "deny"),
    [
        ("Read(**)", "read_file", "read_file(/)"),
        ("Read(**/)", "read_file", "read_file(/)"),
        ("Read(..)", "read_file", "read_file(/)"),
        ("Read(*.{pem,key})", "read_file", "read_file(/)"),
        ("Read(./a/{b,c})", "read_file", "read_file(/)"),
        ("Read(", "read_file", "read_file(/)"),
        ("Read()", "read_file", "read_file(/)"),
        ("Read(./a)\n", "read_file", "read_file(/)"),
        ("WebFetch(domain:*.example.com)", "read_url", "read_url(regex:.*)"),
        ("WebFetch(https://x)", "read_url", "read_url(regex:.*)"),
        ("WebFetch(", "read_url", "read_url(regex:.*)"),
        ("WebFetch(domain:example.com\n)", "read_url", "read_url(regex:.*)"),
    ],
)
def test_fail_closed_by_category(rule: str, category: str, deny: str) -> None:
    out = _t(rule, "Read(./ok)")
    assert deny in out.deny
    assert (category, rule) in out.restricted


def test_duplicates_collapse() -> None:
    assert _t("Read(./a)", "Read(./a)").deny == ("read_file(/proj/a)",)
    assert _t("Read(.env)", "Read(**/.env)").expand == ("/**/.env",)


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        (".env", True),
        ("**/x/y", True),
        ("*.pem", True),
        ("**", True),
        ("~", False),
        ("./x", False),
        ("x/y", False),
        ("/x", False),
        ("//x", False),
        ("~/x", False),
    ],
)
def test_is_any_depth(spec: str, expected: bool) -> None:
    assert translate.is_any_depth(spec) is expected


@pytest.mark.parametrize(
    ("glob", "prefix"),
    [("/a/b/c", "/a/b/c"), ("/a/b*/c", "/a"), ("/a/b/*", "/a/b"), ("/*", "/"), ("/a/[x]y", "/a")],
)
def test_static_prefix(glob: str, prefix: str) -> None:
    assert translate.static_prefix(glob) == prefix


_literal = st.text(alphabet="abc.-_", min_size=1, max_size=4)
_component = st.one_of(_literal, st.just("*"), st.just("**"))


@st.composite
def glob_and_match(draw: st.DrawFn) -> tuple[str, str]:
    parts = draw(st.lists(_component, min_size=1, max_size=5))
    concrete: list[str] = []
    for part in parts:
        if part == "**":
            concrete += draw(st.lists(_literal, min_size=0, max_size=2))
        elif part == "*":
            concrete.append(draw(_literal))
        else:
            concrete.append(part)
    return "/" + "/".join(parts), "/" + "/".join(concrete)


@given(glob_and_match())
def test_prefix_is_a_path_prefix_of_every_match(case: tuple[str, str]) -> None:
    glob, path = case
    # fnmatch's `*` crosses `/`, so it matches a superset of the paths the
    # glob semantics do; the property holds for every one of them.
    if not fnmatch.fnmatchcase(path, glob):
        return
    prefix = translate.static_prefix(glob)
    assert prefix in ("/", path) or path.startswith(prefix + "/")


@pytest.mark.parametrize(
    ("rule", "deny"),
    [
        ("Read(///etc/x)", "read_file(/etc/x)"),
        ("Read(////etc/x)", "read_file(/etc/x)"),
    ],
)
def test_extra_leading_slashes_collapse(rule: str, deny: str) -> None:
    # normpath keeps exactly two leading slashes, which agy would not equate with "/etc/x".
    assert _t(rule).deny == (deny,)


def test_deny_read_with_extra_leading_slashes_collapses() -> None:
    # A sandbox denyRead entry "//etc/x" becomes "Read(///etc/x)".
    rule = Rule("Read(///etc/x)", "denyRead", SRC)
    out = translate.translate([rule], project_root=ROOT, home=HOME)
    assert out.deny == ("read_file(/etc/x)",)


@pytest.mark.parametrize("rule", ["Read(//proj)", "Read(//)"])
def test_literal_rule_naming_the_root_or_an_ancestor_is_restricted(rule: str) -> None:
    out = _t(rule)
    assert out.deny == ("read_file(/proj)" if rule == "Read(//proj)" else "read_file(/)",)
    assert out.restricted == (("read_file", rule),)


def test_literal_rule_inside_the_root_is_not_restricted() -> None:
    out = _t("Read(//proj/secrets)")
    assert out.deny == ("read_file(/proj/secrets)",)
    assert out.restricted == ()


@pytest.mark.parametrize("name", ["a[b]", "a*b", "a?b"])
def test_glob_characters_in_the_root_fail_closed_for_relative_rules(
    tmp_path: Path, name: str
) -> None:
    root = tmp_path / name
    src = root / ".claude" / "settings.json"
    rules = [Rule(r, "deny", src) for r in ("Read(secrets/a)", "Read(./b)", "Read(/c)")]
    out = translate.translate(rules, project_root=root, home=HOME)
    assert out.deny == ("read_file(/)",)
    assert out.expand == ()
    assert out.restricted == tuple(("read_file", r.text) for r in rules)


def test_glob_characters_in_the_root_leave_other_rules_alone(tmp_path: Path) -> None:
    root = tmp_path / "a[b]"
    src = root / ".claude" / "settings.json"
    rules = [Rule(r, "deny", src) for r in ("Read(.env)", "Read(//etc/x)", "Read(~/k)")]
    out = translate.translate(rules, project_root=root, home=HOME)
    assert out.deny == ("read_file(/etc/x)", "read_file(/home/u/k)")
    assert out.expand == ("/**/.env",)
    assert out.restricted == ()


def test_glob_characters_in_home_fail_closed_for_home_rules(tmp_path: Path) -> None:
    home = tmp_path / "h[o]me"
    src = tmp_path / "proj" / ".claude" / "settings.json"
    rules = [Rule(r, "deny", src) for r in ("Read(~/k)", "Read(~)")]
    out = translate.translate(rules, project_root=tmp_path / "proj", home=home)
    assert out.deny == ("read_file(/)",)
    assert out.restricted == tuple(("read_file", r.text) for r in rules)


WS = Path("/tmp/ws")


def _ws(*texts: str) -> translate.Translated:
    rules = [Rule(t, "deny", SRC) for t in texts]
    return translate.translate(rules, project_root=WS, home=HOME)


@pytest.mark.parametrize(
    ("rule", "deny"),
    [
        ("Read(//TMP/ws)", ("read_file(/TMP/ws)", "read_file(/tmp/ws)")),
        ("Read(//tmp/WS)", ("read_file(/tmp/WS)", "read_file(/tmp/ws)")),
        ("Read(//TMP)", ("read_file(/TMP)", "read_file(/tmp)")),
        ("Read(//TMP/*)", ("read_file(/TMP)", "read_file(/tmp)")),
        ("Read(//TMP/W*/x)", ("read_file(/TMP)", "read_file(/tmp)")),
        ("Read(//TMP/WS/*)", ("read_file(/TMP/WS)", "read_file(/tmp/ws)")),
    ],
)
def test_case_variant_root_or_ancestor_is_restricted_on_case_insensitive_volumes(
    monkeypatch: pytest.MonkeyPatch, rule: str, deny: tuple[str, ...]
) -> None:
    # agy matches denies case-sensitively, so the workspace's own spelling
    # must be denied too, as the correctly cased rule would be.
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    out = _ws(rule)
    assert out.deny == deny
    assert out.restricted == (("read_file", rule),)
    assert out.expand == ()


def test_case_variant_inside_the_root_keeps_its_deny(monkeypatch: pytest.MonkeyPatch) -> None:
    # A deeper case-variant prefix stays a plain deny: launch-time case
    # variants already widen it to every spelling below the root, and
    # expanding it instead would narrow it.
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", True)
    out = _ws("Read(//TMP/ws/src)", "Read(//TMP/ws/src/*.env)")
    assert out.deny == ("read_file(/TMP/ws/src)",)
    assert out.restricted == ()
    assert out.expand == ()


@pytest.mark.parametrize(
    ("rule", "deny"),
    [
        ("Read(//TMP/ws)", "read_file(/TMP/ws)"),
        ("Read(//TMP)", "read_file(/TMP)"),
        ("Read(//TMP/*)", "read_file(/TMP)"),
        ("Read(//TMP/WS/*)", "read_file(/TMP/WS)"),
    ],
)
def test_case_variant_root_is_another_path_on_case_sensitive_volumes(
    monkeypatch: pytest.MonkeyPatch, rule: str, deny: str
) -> None:
    monkeypatch.setattr(globmatch, "CASE_INSENSITIVE", False)
    out = _ws(rule)
    assert out.deny == (deny,)
    assert out.restricted == ()
    assert out.expand == ()
