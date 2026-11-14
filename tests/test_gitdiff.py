from __future__ import annotations

import os
import subprocess
import time
from typing import TYPE_CHECKING, Any

import pytest

from agy_hp import gitdiff, guards

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    (r / "a.txt").write_text("one\n")
    _git(r, "add", "a.txt")
    _git(r, "commit", "-q", "-m", "init")
    return r


def test_repo_root(repo: Path, tmp_path: Path) -> None:
    assert gitdiff.repo_root(repo) == repo.resolve()
    outside = tmp_path / "plain"
    outside.mkdir()
    assert gitdiff.repo_root(outside) is None


def test_uncommitted_diff_without_base(repo: Path) -> None:
    (repo / "a.txt").write_text("two\n")
    diff = gitdiff.build_review_diff(repo, None, [])
    assert "+two" in diff.text
    assert diff.excluded == ()


def test_base_diff_includes_commits_and_worktree(repo: Path) -> None:
    _git(repo, "switch", "-q", "-c", "feature")
    (repo / "b.txt").write_text("committed\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "b")
    (repo / "a.txt").write_text("dirty\n")
    diff = gitdiff.build_review_diff(repo, "main", [])
    assert "+committed" in diff.text
    assert "+dirty" in diff.text


def test_untracked_file_included_index_untouched(repo: Path) -> None:
    (repo / "new.txt").write_text("fresh\n")
    diff = gitdiff.build_review_diff(repo, None, [])
    assert "+fresh" in diff.text
    status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert status.strip() == "?? new.txt"


def test_empty_diff_is_usage_error(repo: Path) -> None:
    with pytest.raises(gitdiff.DiffError) as info:
        gitdiff.build_review_diff(repo, None, [])
    assert info.value.status == "usage-error"


def test_not_a_repo(tmp_path: Path) -> None:
    with pytest.raises(gitdiff.DiffError) as info:
        gitdiff.build_review_diff(tmp_path, None, [])
    assert info.value.status == "usage-error"


def test_bad_base(repo: Path) -> None:
    (repo / "a.txt").write_text("x\n")
    for base in ("no-such-ref", "--output=/tmp/x"):
        with pytest.raises(gitdiff.DiffError) as info:
            gitdiff.build_review_diff(repo, base, [])
        assert info.value.status == "usage-error"


def test_matching_paths_excluded(repo: Path) -> None:
    (repo / "a.txt").write_text("changed\n")
    (repo / ".env").write_text("SECRET=1\n")
    pats = [str(repo.resolve() / ".env"), str(repo.resolve() / "a.txt")]
    with pytest.raises(gitdiff.DiffError):
        gitdiff.build_review_diff(repo, None, pats)
    diff = gitdiff.build_review_diff(repo, None, [str(repo.resolve() / ".env")])
    assert "SECRET" not in diff.text
    assert diff.excluded == (".env",)


def test_rename_from_restricted_path_leaks_nothing(repo: Path) -> None:
    shared = "".join(f"shared line {i}\n" for i in range(12))
    (repo / "secret.txt").write_text("TOPSECRET\n" + shared)
    _git(repo, "add", "secret.txt")
    _git(repo, "commit", "-q", "-m", "s")
    _git(repo, "config", "diff.renames", "copies")
    _git(repo, "mv", "secret.txt", "public.txt")
    (repo / "public.txt").write_text("replaced\n" + shared)
    diff = gitdiff.build_review_diff(repo, None, [str(repo.resolve() / "secret.txt")])
    assert "TOPSECRET" not in diff.text
    assert "rename from" not in diff.text
    assert diff.excluded == ("secret.txt",)


def test_malformed_read_rules_refuse_review(repo: Path) -> None:
    (repo / "a.txt").write_text("x\n")
    with pytest.raises(guards.Blocked):
        gitdiff.build_review_diff(repo, None, None)


def test_hostile_config_runs_no_helpers(repo: Path, tmp_path: Path) -> None:
    marker = tmp_path / "marker"
    helper = tmp_path / "helper.sh"
    helper.write_text(f"#!/bin/sh\ntouch {marker}\n")
    helper.chmod(0o755)
    (repo / "b.txt").write_text("b\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-q", "-m", "b")
    _git(repo, "config", "diff.external", str(helper))
    _git(repo, "config", "diff.evil.textconv", str(helper))
    _git(repo, "config", "core.fsmonitor", str(helper))
    # Filter drivers run on working-tree diffs unless neutralised. "ev.il"
    # checks a dotted subsection name, which git allows.
    for name in ("evil", "ev.il"):
        for key in ("clean", "smudge", "process"):
            _git(repo, "config", f"filter.{name}.{key}", str(helper))
        _git(repo, "config", f"filter.{name}.required", "true")
    (repo / ".gitattributes").write_text("* diff=evil\na.txt filter=evil\nb.txt filter=ev.il\n")
    (repo / "a.txt").write_text("changed\n")
    (repo / "b.txt").write_text("b changed\n")
    (repo / "u.txt").write_text("untracked\n")
    diff = gitdiff.build_review_diff(repo, None, [])
    assert "+changed" in diff.text
    assert "+b changed" in diff.text
    assert not marker.exists()


def _helper(tmp_path: Path) -> tuple[Path, Path]:
    marker = tmp_path / "marker"
    helper = tmp_path / "helper.sh"
    helper.write_text(f"#!/bin/sh\ntouch {marker}\n")
    helper.chmod(0o755)
    return helper, marker


def test_driver_name_with_equals_is_disabled(repo: Path, tmp_path: Path) -> None:
    helper, marker = _helper(tmp_path)
    # git splits "-c key=value" at the first "=", so this name needs the
    # environment route.
    _git(repo, "config", "filter.a=b.clean", str(helper))
    (repo / ".gitattributes").write_text("a.txt filter=a=b\n")
    (repo / "a.txt").write_text("changed\n")
    diff = gitdiff.build_review_diff(repo, None, [])
    assert "+changed" in diff.text
    assert not marker.exists()


def test_inherited_git_config_env_cannot_readd_driver(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper, marker = _helper(tmp_path)
    (repo / ".gitattributes").write_text("a.txt filter=env\n")
    (repo / "a.txt").write_text("changed\n")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "filter.env.clean")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(helper))
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", f"'filter.env.clean={helper}'")
    diff = gitdiff.build_review_diff(repo, None, [])
    assert "+changed" in diff.text
    assert not marker.exists()


def test_dirty_submodule_filters_do_not_run(tmp_path: Path) -> None:
    helper, marker = _helper(tmp_path)
    inner = tmp_path / "inner"
    inner.mkdir()
    _git(inner, "init", "-q", "-b", "main")
    _git(inner, "config", "user.email", "t@example.invalid")
    _git(inner, "config", "user.name", "t")
    (inner / "s.txt").write_text("old\n")
    _git(inner, "add", "s.txt")
    _git(inner, "commit", "-q", "-m", "s")
    outer = tmp_path / "outer"
    outer.mkdir()
    _git(outer, "init", "-q", "-b", "main")
    _git(outer, "config", "user.email", "t@example.invalid")
    _git(outer, "config", "user.name", "t")
    (outer / "a.txt").write_text("one\n")
    _git(outer, "add", "a.txt")
    _git(outer, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner), "sm")
    _git(outer, "commit", "-q", "-m", "sm")
    modules = outer / ".git" / "modules" / "sm"
    with (modules / "config").open("a") as f:
        f.write(f'[filter "evil"]\n\tclean = {helper}\n')
    (modules / "info").mkdir(exist_ok=True)
    (modules / "info" / "attributes").write_text("s.txt filter=evil\n")
    # Same size as the committed content, so git must read the file contents.
    (outer / "sm" / "s.txt").write_text("new\n")
    (outer / "a.txt").write_text("two\n")
    diff = gitdiff.build_review_diff(outer, None, [])
    assert "+two" in diff.text
    assert not marker.exists()


def test_subdirectory_root_still_excludes_restricted_paths(repo: Path) -> None:
    (repo / "sub").mkdir()
    (repo / "sub" / ".env").write_text("SECRET=1\n")
    _git(repo, "add", "sub/.env")
    _git(repo, "commit", "-q", "-m", "env")
    (repo / "sub" / ".env").write_text("SECRET=2\n")
    (repo / "a.txt").write_text("changed\n")
    top = str(repo.resolve())
    diff = gitdiff.build_review_diff(repo / "sub", None, [f"{top}/**/.env"])
    assert "SECRET" not in diff.text
    assert "+changed" in diff.text
    assert diff.excluded == ("sub/.env",)


def test_filter_overrides_cover_every_driver(repo: Path) -> None:
    _git(repo, "config", "filter.lfs.clean", "x")
    _git(repo, "config", "filter.a.b.process", "y")
    _git(repo, "config", "filter.a=b.clean", "z")
    opts = dict(gitdiff.filter_overrides(repo))
    for name in ("lfs", "a.b", "a=b"):
        assert opts[f"filter.{name}.clean"] == ""
        assert opts[f"filter.{name}.smudge"] == ""
        assert opts[f"filter.{name}.process"] == ""
        assert opts[f"filter.{name}.required"] == "false"


def test_filter_overrides_empty_without_drivers(repo: Path) -> None:
    assert gitdiff.filter_overrides(repo) == []


def _after_call(
    monkeypatch: pytest.MonkeyPatch, marker_arg: str, action: Callable[[], object]
) -> None:
    real = gitdiff._run
    done: list[bool] = []

    def hooked(root: Path, *args: str, **kw: Any) -> Any:
        result = real(root, *args, **kw)
        if marker_arg in args and not done:
            done.append(True)
            action()
        return result

    monkeypatch.setattr(gitdiff, "_run", hooked)


def test_denied_file_saved_after_name_scan_is_excluded(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / ".env").write_text("SECRET=1\n")
    _git(repo, "add", ".env")
    _git(repo, "commit", "-q", "-m", "env")
    (repo / "a.txt").write_text("changed\n")
    _after_call(monkeypatch, "--name-only", lambda: (repo / ".env").write_text("SECRET=2\n"))
    diff = gitdiff.build_review_diff(repo, None, [str(repo.resolve() / ".env")])
    assert "SECRET" not in diff.text
    assert "+changed" in diff.text


def test_driver_added_between_diffs_is_neutralised(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    helper, marker = _helper(tmp_path)
    (repo / ".gitattributes").write_text("a.txt filter=late\n")
    (repo / "a.txt").write_text("changed\n")
    _after_call(
        monkeypatch,
        "--name-only",
        lambda: _git(repo, "config", "filter.late.clean", str(helper)),
    )
    diff = gitdiff.build_review_diff(repo, None, [])
    assert "+changed" in diff.text
    assert not marker.exists()


def test_diff_over_cap_is_usage_error(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gitdiff, "DIFF_CAP_BYTES", 50)
    (repo / "a.txt").write_text("x" * 500 + "\n")
    with pytest.raises(gitdiff.DiffError) as info:
        gitdiff.build_review_diff(repo, None, [])
    assert info.value.status == "usage-error"
    assert "prompt cap" in info.value.reason


def test_untracked_diffs_are_capped_in_total(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (repo / "u1.txt").write_text("a" * 100 + "\n")
    (repo / "u2.txt").write_text("b" * 100 + "\n")
    assert len(gitdiff.build_review_diff(repo, None, []).text.encode()) > 300
    monkeypatch.setattr(gitdiff, "DIFF_CAP_BYTES", 300)
    with pytest.raises(gitdiff.DiffError) as info:
        gitdiff.build_review_diff(repo, None, [])
    assert info.value.status == "usage-error"


def test_hanging_git_call_times_out(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fifo = tmp_path / "excludes"
    os.mkfifo(fifo)
    _git(repo, "config", "core.excludesFile", str(fifo))
    (repo / "a.txt").write_text("changed\n")
    monkeypatch.setattr(gitdiff, "GIT_TIMEOUT_S", 0.5)
    start = time.monotonic()
    with pytest.raises(gitdiff.DiffError) as info:
        gitdiff.build_review_diff(repo, None, [])
    assert info.value.status == "error"
    assert time.monotonic() - start < 10
