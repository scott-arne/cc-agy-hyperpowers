from __future__ import annotations

import os
import subprocess
import threading
import time
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from agy_hp import gitdiff, guards

if TYPE_CHECKING:
    from collections.abc import Callable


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


def _partial_clone(tmp_path: Path) -> tuple[Path, Path]:
    """Return a blob-less clone whose base-side blob is missing, and a marker.

    Fetching the missing blob would run an upload-pack helper that creates
    the marker. The clone also allows the file transport in its own config,
    so a ``protocol.allow=never`` style defence alone would not stop it.
    """
    _, marker = _helper(tmp_path)
    src = tmp_path / "src"
    src.mkdir()
    _git(src, "init", "-q", "-b", "main")
    _git(src, "config", "user.email", "t@example.invalid")
    _git(src, "config", "user.name", "t")
    _git(src, "config", "uploadpack.allowFilter", "true")
    (src / "a.txt").write_text("one\n")
    _git(src, "add", "a.txt")
    _git(src, "commit", "-q", "-m", "one")
    (src / "a.txt").write_text("two\n")
    _git(src, "commit", "-q", "-am", "two")
    dst = tmp_path / "dst"
    clone = ["git", "-c", "protocol.file.allow=always", "clone", "-q", "--filter=blob:none"]
    subprocess.run([*clone, f"file://{src}", str(dst)], check=True, capture_output=True)
    upload = tmp_path / "upload.sh"
    upload.write_text(f'#!/bin/sh\ntouch {marker}\nexec git-upload-pack "$@"\n')
    upload.chmod(0o755)
    _git(dst, "config", "remote.origin.uploadpack", str(upload))
    _git(dst, "config", "protocol.file.allow", "always")
    missing = subprocess.run(
        ["git", "-C", str(dst), "rev-list", "--objects", "--missing=print", "--all"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    # The checkout fetched only HEAD's blob, so the first commit's is missing.
    assert any(line.startswith("?") for line in missing.splitlines())
    (dst / "a.txt").write_text("three\n")
    return dst, marker


def test_partial_clone_missing_blob_fails_closed(tmp_path: Path) -> None:
    dst, marker = _partial_clone(tmp_path)
    with pytest.raises(gitdiff.DiffError) as info:
        gitdiff.build_review_diff(dst, "HEAD~1", [])
    assert info.value.status == "error"
    assert not marker.exists()


def test_partial_clone_fails_closed_when_lazy_fetch_switch_is_ignored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Git before 2.44 ignores GIT_NO_LAZY_FETCH; the transport block must
    # still stop the fetch.
    dst, marker = _partial_clone(tmp_path)
    real = gitdiff._child_env

    def old_git_env(overrides: Any) -> dict[str, str]:
        env = real(overrides)
        env.pop("GIT_NO_LAZY_FETCH", None)
        return env

    monkeypatch.setattr(gitdiff, "_child_env", old_git_env)
    with pytest.raises(gitdiff.DiffError) as info:
        gitdiff.build_review_diff(dst, "HEAD~1", [])
    assert info.value.status == "error"
    assert not marker.exists()


def test_untracked_nested_repo_is_skipped(repo: Path) -> None:
    # ls-files lists a nested repository as "sub/"; diffing /dev/null against
    # a directory compares sub/null, a path the Read check never saw.
    (repo / "a.txt").write_text("two\n")
    sub = repo / "sub"
    sub.mkdir()
    _git(sub, "init", "-q")
    (sub / "null").write_text("NESTED-SECRET\n")
    diff = gitdiff.build_review_diff(repo, None, [str(repo.resolve() / "sub" / "null")])
    assert "NESTED-SECRET" not in diff.text
    assert "+two" in diff.text


def test_staged_diff_has_only_the_index(repo: Path) -> None:
    (repo / "a.txt").write_text("staged\n")
    _git(repo, "add", "a.txt")
    (repo / "a.txt").write_text("unstaged\n")
    (repo / "new.txt").write_text("untracked\n")
    (repo / "added.txt").write_text("staged new file\n")
    _git(repo, "add", "added.txt")
    diff = gitdiff.build_review_diff(repo, None, [], staged=True)
    assert "+staged" in diff.text
    assert "+staged new file" in diff.text
    assert "unstaged" not in diff.text
    assert "untracked" not in diff.text


def test_staged_diff_excludes_read_rule_paths(repo: Path) -> None:
    (repo / "a.txt").write_text("visible\n")
    (repo / ".env").write_text("SECRET=1\n")
    _git(repo, "add", "a.txt", ".env")
    diff = gitdiff.build_review_diff(repo, None, [str(repo.resolve() / ".env")], staged=True)
    assert "SECRET" not in diff.text
    assert "+visible" in diff.text
    assert diff.excluded == (".env",)


def test_denied_file_staged_after_the_scans_is_excluded(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "a.txt").write_text("visible\n")
    _git(repo, "add", "a.txt")

    def stage_denied() -> None:
        (repo / ".env").write_text("SECRET=1\n")
        _git(repo, "add", ".env")

    # Fires after the last scan of the index, before the content diff.
    _after_call(monkeypatch, "ls-files", stage_denied)
    diff = gitdiff.build_review_diff(repo, None, [str(repo.resolve() / ".env")], staged=True)
    assert "SECRET" not in diff.text
    assert "+visible" in diff.text


def test_denied_file_staged_after_the_scans_is_excluded_without_staged(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "a.txt").write_text("visible\n")

    def stage_denied() -> None:
        (repo / ".env").write_text("SECRET=1\n")
        _git(repo, "add", ".env")

    # Fires after the tracked-file listing, before the untracked listing and
    # the content diff.
    _after_call(monkeypatch, "ls-files", stage_denied)
    diff = gitdiff.build_review_diff(repo, None, [str(repo.resolve() / ".env")])
    assert "SECRET" not in diff.text
    assert "+visible" in diff.text


def _commit_denied(repo: Path) -> None:
    (repo / ".env").write_text("SECRET=1\n")
    _git(repo, "add", ".env")
    _git(repo, "commit", "-q", "-m", "denied")


@pytest.mark.parametrize("staged", [False, True])
def test_denied_file_committed_after_the_scans_is_excluded(
    repo: Path, monkeypatch: pytest.MonkeyPatch, staged: bool
) -> None:
    # The private index copy lacks a file committed during the review. Diffed
    # against a HEAD that moved to include it, the file would appear as a
    # deletion carrying its whole content, with no exclusion for it.
    (repo / "a.txt").write_text("visible\n")
    if staged:
        _git(repo, "add", "a.txt")
    _after_call(monkeypatch, "ls-files", lambda: _commit_denied(repo))
    diff = gitdiff.build_review_diff(repo, None, [str(repo.resolve() / ".env")], staged=staged)
    assert "SECRET" not in diff.text
    assert "+visible" in diff.text


def test_review_leaves_the_repository_index_untouched(repo: Path) -> None:
    (repo / "a.txt").write_text("changed\n")
    (repo / "new.txt").write_text("untracked\n")
    index = repo / ".git" / "index"
    before = index.read_bytes()
    diff = gitdiff.build_review_diff(repo, None, [])
    assert "+changed" in diff.text
    assert "+untracked" in diff.text
    assert index.read_bytes() == before
    assert not (repo / ".git" / "index.lock").exists()


def test_symlinked_index_is_refused_without_staged(repo: Path) -> None:
    (repo / "a.txt").write_text("changed\n")
    index = repo / ".git" / "index"
    index.unlink()
    index.symlink_to("/dev/zero")
    with pytest.raises(gitdiff.DiffError) as info:
        gitdiff.build_review_diff(repo, None, [])
    assert info.value.status == "error"
    assert "is a symlink or cannot be opened" in info.value.reason


def test_same_size_edit_in_the_index_second_is_seen(repo: Path) -> None:
    # Git content-checks an entry only when its mtime is not older than the
    # index file's, so the copy must carry the index's mtime.
    _git(repo, "config", "core.trustctime", "false")
    t = 1_700_000_000 * 10**9
    a = repo / "a.txt"
    a.write_text("one\n")
    os.utime(a, ns=(t, t))
    _git(repo, "add", "a.txt")
    a.write_text("two\n")
    os.utime(a, ns=(t, t))
    os.utime(repo / ".git" / "index", ns=(t, t))
    diff = gitdiff.build_review_diff(repo, None, [])
    assert "+two" in diff.text


def test_empty_index_is_usage_error(repo: Path) -> None:
    (repo / "a.txt").write_text("unstaged only\n")
    (repo / "new.txt").write_text("untracked\n")
    with pytest.raises(gitdiff.DiffError) as info:
        gitdiff.build_review_diff(repo, None, [], staged=True)
    assert (info.value.status, info.value.reason) == ("usage-error", "no staged changes to review")


def test_staged_review_leaves_the_repository_index_untouched(repo: Path) -> None:
    (repo / "a.txt").write_text("staged\n")
    _git(repo, "add", "a.txt")
    index = repo / ".git" / "index"
    before = index.read_bytes()
    gitdiff.build_review_diff(repo, None, [], staged=True)
    assert index.read_bytes() == before
    assert not (repo / ".git" / "index.lock").exists()


def _staged_review_error(repo: Path, timeout: float = 10.0) -> gitdiff.DiffError:
    """Run a staged review in a thread so a regression fails instead of hanging."""
    outcome: list[BaseException] = []

    def work() -> None:
        try:
            gitdiff.build_review_diff(repo, None, [], staged=True)
        except BaseException as exc:  # noqa: BLE001 - handed to the asserting thread
            outcome.append(exc)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        # O_RDWR on the FIFO succeeds without a peer and wakes a blocked reader.
        with suppress(OSError):
            os.close(os.open(repo / ".git" / "index", os.O_RDWR | os.O_NONBLOCK))
        thread.join(5)
        pytest.fail("staged review hung on the index")
    assert len(outcome) == 1
    assert isinstance(outcome[0], gitdiff.DiffError)
    return outcome[0]


def _replace_index(repo: Path) -> Path:
    (repo / "a.txt").write_text("staged\n")
    _git(repo, "add", "a.txt")
    index = repo / ".git" / "index"
    index.unlink()
    return index


def test_fifo_index_is_refused_without_blocking(repo: Path) -> None:
    os.mkfifo(_replace_index(repo))
    err = _staged_review_error(repo)
    assert err.status == "error"
    assert "index" in err.reason


def test_symlinked_index_to_a_device_is_refused(repo: Path) -> None:
    _replace_index(repo).symlink_to("/dev/zero")
    err = _staged_review_error(repo)
    assert err.status == "error"
    assert "index" in err.reason


def test_symlinked_index_to_a_regular_file_is_refused(repo: Path) -> None:
    index = _replace_index(repo)
    target = repo / "elsewhere"
    target.write_bytes(b"x")
    index.symlink_to(target)
    assert _staged_review_error(repo).status == "error"


def test_symlink_to_a_valid_index_is_refused_by_nofollow(repo: Path) -> None:
    (repo / "a.txt").write_text("staged\n")
    _git(repo, "add", "a.txt")
    index = repo / ".git" / "index"
    real = repo / "realindex"
    index.rename(real)
    index.symlink_to(real)
    err = _staged_review_error(repo)
    assert err.status == "error"
    assert "symlink or cannot be opened" in err.reason


def test_staged_diff_over_cap_does_not_suggest_base(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gitdiff, "DIFF_CAP_BYTES", 50)
    (repo / "a.txt").write_text("x" * 500 + "\n")
    _git(repo, "add", "a.txt")
    with pytest.raises(gitdiff.DiffError) as info:
        gitdiff.build_review_diff(repo, None, [], staged=True)
    assert info.value.status == "usage-error"
    assert "prompt cap" in info.value.reason
    assert "--base" not in info.value.reason


def test_oversized_index_is_refused(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (repo / "a.txt").write_text("staged\n")
    _git(repo, "add", "a.txt")
    monkeypatch.setattr(gitdiff, "INDEX_CAP_BYTES", 8)
    err = _staged_review_error(repo)
    assert err.status == "error"
    assert "index" in err.reason


def test_index_copy_matches_the_index_across_chunks(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (repo / "a.txt").write_text("staged\n")
    _git(repo, "add", "a.txt")
    monkeypatch.setattr(gitdiff, "_COPY_CHUNK_BYTES", 7)
    source = repo / ".git" / "index"
    with gitdiff._index_snapshot(repo.resolve()) as env:
        copy = Path(env["GIT_INDEX_FILE"])
        assert copy.read_bytes() == source.read_bytes()
        assert copy.stat().st_mode & 0o777 == 0o600


def test_missing_index_leaves_no_copy(repo: Path) -> None:
    (repo / ".git" / "index").unlink()
    with gitdiff._index_snapshot(repo.resolve()) as env:
        assert not Path(env["GIT_INDEX_FILE"]).exists()


def test_staged_with_base_is_usage_error(repo: Path) -> None:
    (repo / "a.txt").write_text("x\n")
    _git(repo, "add", "a.txt")
    with pytest.raises(gitdiff.DiffError) as info:
        gitdiff.build_review_diff(repo, "main", [], staged=True)
    assert info.value.status == "usage-error"


def test_staged_diff_before_the_first_commit(tmp_path: Path) -> None:
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    _git(fresh, "init", "-q", "-b", "main")
    (fresh / "first.txt").write_text("first\n")
    _git(fresh, "add", "first.txt")
    diff = gitdiff.build_review_diff(fresh, None, [], staged=True)
    assert "+first" in diff.text


def test_staged_review_works_before_the_first_commit(tmp_path: Path) -> None:
    # With an unborn HEAD there is no commit to pin; --cached alone compares
    # the index copy against the empty tree.
    r = tmp_path / "fresh"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    (r / "a.txt").write_text("first\n")
    _git(r, "add", "a.txt")
    diff = gitdiff.build_review_diff(r, None, [], staged=True)
    assert "+first" in diff.text


@pytest.mark.parametrize("staged", [False, True])
def test_replace_ref_made_after_the_scans_is_ignored(
    repo: Path, monkeypatch: pytest.MonkeyPatch, staged: bool
) -> None:
    # git diff <oid> honours refs/replace/<oid>, so a replacement created
    # during the review could swap in a tree holding a denied file.
    (repo / "a.txt").write_text("visible\n")
    if staged:
        _git(repo, "add", "a.txt")
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    def replace_head() -> None:
        side = repo.parent / "side"
        _git(repo.parent, "clone", "-q", str(repo), str(side))
        (side / ".env").write_text("SECRET=1\n")
        _git(side, "add", ".env")
        _git(
            side,
            "-c",
            "user.email=t@example.invalid",
            "-c",
            "user.name=t",
            "commit",
            "-q",
            "-m",
            "x",
        )
        _git(repo, "fetch", "-q", str(side), "HEAD")
        _git(repo, "replace", head, "FETCH_HEAD")

    _after_call(monkeypatch, "ls-files", replace_head)
    diff = gitdiff.build_review_diff(repo, None, [str(repo.resolve() / ".env")], staged=staged)
    assert "SECRET" not in diff.text
    assert "+visible" in diff.text


def test_first_commit_during_a_review_cannot_leak_a_denied_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An unborn HEAD is pinned to the empty tree: a first commit after the pin
    # and a commit of a denied file after the scans must not reach the diff.
    r = tmp_path / "fresh"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    (r / "a.txt").write_text("first\n")
    _git(r, "add", "a.txt")
    # hash-object computes the empty tree once HEAD is known to be unborn.
    _after_call(monkeypatch, "hash-object", lambda: _git(r, "commit", "-q", "-m", "first"))
    _after_call(monkeypatch, "ls-files", lambda: _commit_denied(r))
    diff = gitdiff.build_review_diff(r, None, [str(r.resolve() / ".env")])
    assert "SECRET" not in diff.text
    assert "+first" in diff.text


def test_head_naming_a_missing_commit_is_an_error(repo: Path) -> None:
    # Only an unborn branch falls back to the empty tree; a branch whose
    # commit cannot be read must not be reviewed as if nothing were committed.
    (repo / "a.txt").write_text("changed\n")
    (repo / ".git" / "refs" / "heads" / "main").write_text("12" * 20 + "\n")
    with pytest.raises(gitdiff.DiffError) as info:
        gitdiff.build_review_diff(repo, None, [])
    assert info.value.status == "error"
    assert "HEAD" in info.value.reason


def _split_repo(tmp_path: Path, *, version: int = 2, object_format: str = "sha1") -> Path:
    """Return a repository whose index links to a shared index under .git."""
    r = tmp_path / "split"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main", f"--object-format={object_format}")
    _git(r, "config", "user.email", "t@example.invalid")
    _git(r, "config", "user.name", "t")
    _git(r, "config", "core.splitIndex", "true")
    _git(r, "config", "index.version", str(version))
    for n in range(20):
        (r / f"f{n:02}.txt").write_text(f"{n}\n")
    (r / "a.txt").write_text("one\n")
    _git(r, "add", ".")
    _git(r, "commit", "-q", "-m", "init")
    (r / "a.txt").write_text("staged\n")
    _git(r, "add", "a.txt")
    if version == 3:
        # Git writes version 3 only for an entry with extended flags.
        (r / "ita.txt").write_text("intent\n")
        _git(r, "add", "-N", "ita.txt")
    (r / "f00.txt").write_text("unstaged\n")
    assert _shared_index(r).is_file()
    return r


def _shared_index(repo: Path, env: dict[str, str] | None = None) -> Path:
    out = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--shared-index-path"],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, **(env or {})},
    ).stdout.strip()
    # An unsplit index can still name the null hash, which git ignores.
    if not out or out.rstrip("0").endswith("sharedindex."):
        return Path()
    return repo / out


@pytest.mark.parametrize("staged", [False, True])
@pytest.mark.parametrize(
    ("version", "object_format"), [(2, "sha1"), (3, "sha1"), (4, "sha1"), (2, "sha256")]
)
def test_split_index_review_matches_the_unsplit_review(
    tmp_path: Path, staged: bool, version: int, object_format: str
) -> None:
    r = _split_repo(tmp_path, version=version, object_format=object_format)
    # Git would fall back to the shared index under .git if the link were
    # missed, so the copy itself must no longer name one.
    with gitdiff._index_snapshot(r.resolve()) as env:
        assert _shared_index(r, env) == Path()
    split = gitdiff.build_review_diff(r, None, [], staged=staged)
    _git(r, "-c", "core.splitIndex=false", "update-index", "--no-split-index")
    assert _shared_index(r) == Path()
    assert split == gitdiff.build_review_diff(r, None, [], staged=staged)
    assert "+staged" in split.text


def test_index_snapshot_of_a_split_index_is_self_contained(tmp_path: Path) -> None:
    r = _split_repo(tmp_path)
    source = r / ".git" / "index"
    with gitdiff._index_snapshot(r.resolve()) as env:
        copy = Path(env["GIT_INDEX_FILE"])
        assert _shared_index(r, env) == Path()
        assert copy.stat().st_mtime_ns == source.stat().st_mtime_ns
        assert not list(copy.parent.glob("sharedindex.*"))


@pytest.mark.parametrize("staged", [False, True])
def test_split_index_review_writes_nothing_under_git_dir(tmp_path: Path, staged: bool) -> None:
    r = _split_repo(tmp_path)
    git_dir = r / ".git"
    # A zero threshold makes every index write create a new shared index, and
    # an old mtime shows whether git freshened the existing one.
    _git(r, "config", "splitIndex.maxPercentChange", "0")
    shared = _shared_index(r)
    t = 1_700_000_000 * 10**9
    os.utime(shared, ns=(t, t))
    # A stat-only change makes git refresh, and so rewrite, the index it reads.
    time.sleep(1)
    (r / "f01.txt").touch()
    before = sorted(p.name for p in git_dir.iterdir())
    gitdiff.build_review_diff(r, None, [], staged=staged)
    assert sorted(p.name for p in git_dir.iterdir()) == before
    assert shared.stat().st_mtime_ns == t


def test_shared_index_removed_after_the_snapshot_is_not_needed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = _split_repo(tmp_path)
    shared = _shared_index(r)
    # The filter-driver listing is the first call after the snapshot.
    _after_call(monkeypatch, "--get-regexp", shared.unlink)
    diff = gitdiff.build_review_diff(r, None, [])
    assert not shared.exists()
    assert "+staged" in diff.text


def _split_review_error(repo: Path, shared: Path) -> gitdiff.DiffError:
    """Run a review in a thread so a shared index that blocks fails the test."""
    outcome: list[BaseException] = []

    def work() -> None:
        try:
            gitdiff.build_review_diff(repo, None, [])
        except BaseException as exc:  # noqa: BLE001 - handed to the asserting thread
            outcome.append(exc)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(10)
    if thread.is_alive():
        with suppress(OSError):
            os.close(os.open(shared, os.O_RDWR | os.O_NONBLOCK))
        thread.join(5)
        pytest.fail("review hung on the shared index")
    assert len(outcome) == 1
    assert isinstance(outcome[0], gitdiff.DiffError)
    return outcome[0]


def test_fifo_shared_index_is_refused_without_blocking(tmp_path: Path) -> None:
    r = _split_repo(tmp_path)
    shared = _shared_index(r)
    shared.unlink()
    os.mkfifo(shared)
    err = _split_review_error(r, shared)
    assert err.status == "error"
    assert "shared index" in err.reason


def test_symlinked_shared_index_is_refused(tmp_path: Path) -> None:
    r = _split_repo(tmp_path)
    shared = _shared_index(r)
    real = r / "realshared"
    shared.rename(real)
    shared.symlink_to(real)
    err = _split_review_error(r, shared)
    assert err.status == "error"
    assert "symlink or cannot be opened" in err.reason


def test_index_and_shared_index_share_half_the_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = _split_repo(tmp_path)
    shared = _shared_index(r)
    # Git writes the merged index beside both copies, so the two inputs get
    # half the cap.
    both = (r / ".git" / "index").stat().st_size + shared.stat().st_size
    monkeypatch.setattr(gitdiff, "INDEX_CAP_BYTES", 2 * both - 1)
    err = _split_review_error(r, shared)
    assert err.status == "error"
    assert "larger than" in err.reason
    monkeypatch.setattr(gitdiff, "INDEX_CAP_BYTES", 2 * both)
    assert "+staged" in gitdiff.build_review_diff(r, None, []).text


def test_missing_shared_index_is_an_error(tmp_path: Path) -> None:
    r = _split_repo(tmp_path)
    shared = _shared_index(r)
    shared.unlink()
    err = _split_review_error(r, shared)
    assert err.status == "error"
    assert "shared index" in err.reason


def test_unsplit_index_with_link_in_a_path_is_reviewed(repo: Path) -> None:
    # The bytes "link" in a path name send the copy through the merge, which
    # must leave an unsplit index as it was.
    (repo / "linked.txt").write_text("staged\n")
    _git(repo, "add", "linked.txt")
    (repo / "a.txt").write_text("unstaged\n")
    diff = gitdiff.build_review_diff(repo, None, [])
    assert "+staged" in diff.text
    assert "+unstaged" in diff.text


def test_index_git_cannot_merge_is_an_error(repo: Path) -> None:
    # The bytes "link" send the copy through the merge; a failure other than
    # a missing shared index is reported, not retried.
    (repo / "a.txt").write_text("changed\n")
    (repo / ".git" / "index").write_bytes(b"DIRX\0\0\0\x02\0\0\0\0link" + b"\0" * 20)
    with pytest.raises(gitdiff.DiffError) as info:
        gitdiff.build_review_diff(repo, None, [])
    assert info.value.status == "error"
    assert "update-index failed" in info.value.reason


def test_split_index_over_half_the_cap_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = _split_repo(tmp_path)
    size = (r / ".git" / "index").stat().st_size
    monkeypatch.setattr(gitdiff, "INDEX_CAP_BYTES", 2 * size - 2)
    err = _split_review_error(r, _shared_index(r))
    assert err.status == "error"
    assert "half the cap" in err.reason


def test_list_worktree_lists_tracked_and_untracked_once(repo: Path) -> None:
    (repo / ".gitignore").write_text("ignored.txt\n")
    (repo / "ignored.txt").write_text("i\n")
    (repo / "new.txt").write_text("n\n")
    assert sorted(gitdiff.list_worktree(repo)) == [".gitignore", "a.txt", "new.txt"]
