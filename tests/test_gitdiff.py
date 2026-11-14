from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from agy_hp import gitdiff, guards

if TYPE_CHECKING:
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


def test_filter_overrides_cover_every_driver(repo: Path) -> None:
    _git(repo, "config", "filter.lfs.clean", "x")
    _git(repo, "config", "filter.a.b.process", "y")
    opts = gitdiff.filter_overrides(repo)
    for name in ("lfs", "a.b"):
        for setting in (
            f"filter.{name}.clean=",
            f"filter.{name}.smudge=",
            f"filter.{name}.process=",
            f"filter.{name}.required=false",
        ):
            assert setting in opts


def test_filter_overrides_empty_without_drivers(repo: Path) -> None:
    assert gitdiff.filter_overrides(repo) == []
