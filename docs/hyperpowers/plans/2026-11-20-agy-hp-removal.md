# agy-hp removal Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use hyperpowers:subagent-driven-development (recommended) or hyperpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. A correction added during execution that alters one of the spec's decisions names it: `Correction (<date>), decision <N> (<title>):`.

**Spec:** `docs/hyperpowers/specs/2026-11-20-agy-hp-removal-design.md`

**Goal:** Remove copies and probe directories that a command made unremovable by changing mode bits, prune leftover probe directories, and stop calling the plugin "Read-only".

**Architecture:** A new `fsafe.remove_tree` tries `shutil.rmtree`, and on failure restores owner `rwx` on every directory through directory descriptors with nofollow chmod, then retries once. `fsafe.prune_dirs` takes over the run prune's loop so `runner.prune_runs` and a new `commands_probes.prune_probes` share it; `validate` calls the probe prune. The manifests and `pyproject.toml` get new descriptions.

**Tech Stack:** Python 3.9+ standard library (`os.fwalk`, `os.chmod(dir_fd=..., follow_symlinks=False)`, `shutil.rmtree`); pytest, ruff, mypy for development.

## Global Constraints

- Python 3.9+ standard library only at runtime behind the `bin/agy-hp` shim.
- Dev tooling: pytest, Hypothesis, ruff with `ruff format` (`select = ["ALL"]`, line length 100), `mypy --strict` over `lib/` and `tests/`, shellcheck. Test functions carry type annotations (mypy strict covers `tests/`).
- reST docstrings; no secrets in the repository; never `--dangerously-skip-permissions` or caller-supplied agy flags.
- agy-hp never edits Claude Code settings files.
- Before each commit: `git diff --cached | python3 ~/.claude/scripts/realval-scan.py` must print `hits: 0`. Commit messages carry no `Co-Authored-By` or other attribution lines.
- Run tests outside the Bash sandbox with `.venv/bin/pytest` from the repository root. Known load flakes: `ps` timeouts in `tests/test_jobs.py` and a background-launch timeout in `test_background_cancel_leaves_no_agy`; re-run a failure alone before treating it as real.
- Every test that sets a mode restores owner permissions in a `finally` (or fixture teardown), suppressing `FileNotFoundError`, so pytest can remove its temporary directories.
- **Merge-expected files:** none

## Grounding

- Naming, docstrings and refusal style in `fsafe`: `plugins/agy-hp/lib/agy_hp/fsafe.py:30-53` (`ensure_private_dir`: reST docstring, `contextlib.suppress`, `os.lstat` plus `stat.S_ISDIR`/`st_uid` checks).
- The prune loop being moved: `plugins/agy-hp/lib/agy_hp/runner.py:911-957` (`prune_runs`: platform check, cache-root check, root `lstat`, `scandir` with `RUN_NAME_RE.fullmatch`, per-entry `continue` on `OSError`).
- Copy removal: `plugins/agy-hp/lib/agy_hp/workcopy.py:333-356` (`remove_copy`: `lstat`, `terminate_processes_in`, gated rmtree).
- Probe workspace: `plugins/agy-hp/lib/agy_hp/commands_probes.py:429-448` (`probes_root`, `_workspace` with rmtree in `finally`).
- CLI housekeeping that must never block a run: `plugins/agy-hp/lib/agy_hp/cli.py:1025-1030` (`contextlib.suppress(OSError, fsafe.UnsafePathError)` around `runner.prune_runs()`); the `validate` branch: `plugins/agy-hp/lib/agy_hp/cli.py:1049-1054`.
- Test shape for prunes and locked directories: `tests/test_runner_outcomes.py:389-410` (`_aged`, old/young/odd/symlink cases) and `tests/test_runner_outcomes.py:631-643` (mode-0 directory restored in `finally`).
- Test shape for `fsafe`: `tests/test_fsafe.py:15-35`.
- Copy removal test: `tests/test_workcopy.py:265-271`; probe workspace removal test: `tests/test_commands_probes.py:328-349` (`_simulated_agy`) and `tests/test_commands_probes.py:403-406`.
- CLI validate test: `tests/test_cli.py:1301-1325` (`validate_binary` monkeypatched, `cli.main(["validate"])`).
- Manifest description tests: `tests/test_commands.py:96-108` and `tests/test_commands.py:174-179`.
- Imports used only in annotations go under `if TYPE_CHECKING:` (ruff TC003): `plugins/agy-hp/lib/agy_hp/runner.py:17-22`.

---

### Task 1: `fsafe.remove_tree` restores owner permissions and retries once

**Risk tier:** high — changes permissions inside a tree a command controlled; a wrong call follows a swapped link outside it.

**Depends on:** none

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/fsafe.py` (imports at lines 10-15; new functions after `read_private_file`)
- Test: `tests/test_fsafe.py`

**Interfaces:**
- Produces: `fsafe.remove_tree(path: Path) -> bool` — True when `path` no longer exists; never raises `OSError` or `NotImplementedError`; returns False without touching anything when `shutil.rmtree.avoids_symlink_attacks` is false.

**Mirror:** `plugins/agy-hp/lib/agy_hp/fsafe.py:30-53`, docstring layout and `lstat` checks.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_fsafe.py`. Extend the imports to:

```python
from __future__ import annotations

import contextlib
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from agy_hp import fsafe

if TYPE_CHECKING:
    from collections.abc import Iterator
```

Then append:

```python
# Saved before any test patches os.chmod, so teardown can always restore modes.
_REAL_CHMOD = os.chmod

needs_safe_rmtree = pytest.mark.skipif(
    not shutil.rmtree.avoids_symlink_attacks,
    reason="remove_tree removes nothing where rmtree is open to symlink attacks",
)


def _unlock(*dirs: Path) -> None:
    # Parents first, so each later path is reachable.
    for d in dirs:
        with contextlib.suppress(FileNotFoundError):
            _REAL_CHMOD(d, 0o700)


@pytest.fixture
def locked_tree(tmp_path: Path) -> Iterator[Path]:
    """A tree with directories at mode 000 and 500, which plain rmtree cannot remove."""
    tree = tmp_path / "tree"
    (tree / "a" / "b").mkdir(parents=True)
    (tree / "a" / "b" / "f").write_text("x")
    (tree / "c").mkdir()
    (tree / "c" / "g").write_text("y")
    _REAL_CHMOD(tree / "a" / "b", 0)
    _REAL_CHMOD(tree / "a", 0o500)
    _REAL_CHMOD(tree / "c", 0)
    yield tree
    _unlock(tree, tree / "a", tree / "a" / "b", tree / "c")


@needs_safe_rmtree
def test_remove_tree_removes_directories_at_mode_000_and_500(locked_tree: Path) -> None:
    assert fsafe.remove_tree(locked_tree) is True
    assert not os.path.lexists(locked_tree)


@needs_safe_rmtree
def test_remove_tree_removes_a_tree_whose_root_is_at_mode_000(locked_tree: Path) -> None:
    _REAL_CHMOD(locked_tree, 0)
    assert fsafe.remove_tree(locked_tree) is True
    assert not os.path.lexists(locked_tree)


@needs_safe_rmtree
def test_remove_tree_leaves_a_linked_outside_directory_alone(
    locked_tree: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("k")
    _REAL_CHMOD(outside, 0o750)
    (locked_tree / "link").symlink_to(outside)
    assert fsafe.remove_tree(locked_tree) is True
    assert (outside.stat().st_mode & 0o777) == 0o750
    assert (outside / "keep").read_text() == "k"


def test_remove_tree_does_nothing_where_rmtree_is_unsafe(
    locked_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plain = locked_tree.parent / "plain"
    plain.mkdir()
    monkeypatch.setattr(shutil.rmtree, "avoids_symlink_attacks", False)
    assert fsafe.remove_tree(plain) is False
    assert plain.is_dir()


@needs_safe_rmtree
def test_remove_tree_reports_a_tree_it_cannot_unlock(
    locked_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unsupported(*_args: Any, **_kwargs: Any) -> None:
        msg = "chmod: follow_symlinks unavailable on this platform"
        raise NotImplementedError(msg)

    monkeypatch.setattr(os, "chmod", unsupported)
    assert fsafe.remove_tree(locked_tree) is False
    assert os.path.lexists(locked_tree)


@needs_safe_rmtree
def test_remove_tree_removes_an_ordinary_tree_without_chmod(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = tmp_path / "plain"
    (tree / "d").mkdir(parents=True)
    (tree / "d" / "f").write_text("x")
    calls: list[object] = []

    def record(*args: Any, **_kwargs: Any) -> None:
        calls.append(args)

    monkeypatch.setattr(os, "chmod", record)
    assert fsafe.remove_tree(tree) is True
    assert not os.path.lexists(tree)
    assert calls == []


@needs_safe_rmtree
@pytest.mark.parametrize("error", [NotImplementedError, PermissionError])
def test_remove_tree_reports_a_walk_that_fails(
    locked_tree: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def broken(*_args: Any, **_kwargs: Any) -> Iterator[tuple[str, list[str], list[str], int]]:
        msg = "walk failed"
        raise error(msg)

    monkeypatch.setattr(os, "fwalk", broken)
    assert fsafe.remove_tree(locked_tree) is False
    assert os.path.lexists(locked_tree)


@needs_safe_rmtree
def test_remove_tree_survives_a_failing_close(
    locked_tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Only the parent descriptor's close fails; rmtree closes its own too.
    parent_fds: list[int] = []
    real_open, real_close = os.open, os.close

    def open_(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        fd = real_open(path, flags, *args, **kwargs)
        if path == locked_tree.parent:
            parent_fds.append(fd)
        return fd

    def close(fd: int) -> None:
        real_close(fd)
        if fd in parent_fds:
            msg = "close failed"
            raise OSError(msg)

    monkeypatch.setattr(os, "open", open_)
    monkeypatch.setattr(os, "close", close)
    assert fsafe.remove_tree(locked_tree) is True
    assert parent_fds


def test_remove_tree_of_a_missing_path_is_true(tmp_path: Path) -> None:
    if not shutil.rmtree.avoids_symlink_attacks:
        pytest.skip("remove_tree returns False before looking on this platform")
    assert fsafe.remove_tree(tmp_path / "missing") is True
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_fsafe.py -q -k remove_tree`
Expected: FAIL with `AttributeError: module 'agy_hp.fsafe' has no attribute 'remove_tree'`.

- [ ] **Step 3: Implement**

In `plugins/agy-hp/lib/agy_hp/fsafe.py`, add `import shutil` to the imports (keep them sorted: `contextlib`, `os`, `secrets`, `shutil`, `stat`). Append:

```python
def remove_tree(path: Path) -> bool:
    """Remove a directory tree a command may have changed.

    A command in a ``commands`` run can set a directory in its copy to mode
    000 or 500, which makes ``shutil.rmtree`` fail. When rmtree fails, owner
    ``rwx`` is restored on every directory and rmtree is retried once
    (removal spec "Removal restores owner permissions and retries once").
    Every chmod goes through a directory descriptor with nofollow, so a link
    a still-running process swaps in cannot redirect it outside the tree.

    :param path: The tree to remove; its parent must be a directory agy-hp
        created and owns.
    :returns: True when ``path`` no longer exists. False when it remains,
        and always False, without touching anything, when ``shutil.rmtree``
        does not resist symlink attacks on this platform.
    """
    if not shutil.rmtree.avoids_symlink_attacks:
        return False
    try:
        shutil.rmtree(path)
    except OSError:
        pass
    else:
        return True
    _restore_owner_permissions(path)
    shutil.rmtree(path, ignore_errors=True)
    return _gone(path)


def _gone(path: Path) -> bool:
    # os.path.lexists reports False on any OSError, which would count a
    # tree behind an unreadable parent as removed.
    try:
        os.lstat(path)
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def _chmod_owner_rwx(name: str, dir_fd: int) -> bool:
    try:
        os.chmod(name, 0o700, dir_fd=dir_fd, follow_symlinks=False)
    except (OSError, NotImplementedError):
        # NotImplementedError: a glibc too old for nofollow fchmodat.
        return False
    return True


def _ignore_walk_error(_exc: OSError) -> None:
    return None


def _restore_owner_permissions(path: Path) -> None:
    try:
        st = os.lstat(path)
    except OSError:
        return
    if not stat.S_ISDIR(st.st_mode):
        return
    try:
        parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return
    try:
        root_done = _chmod_owner_rwx(path.name, parent_fd)
    finally:
        with contextlib.suppress(OSError):
            os.close(parent_fd)
    if not root_done:
        return
    # remove_tree promises callers no OSError or NotImplementedError, so the
    # walk itself is guarded as well as each chmod.
    with contextlib.suppress(OSError, NotImplementedError):
        # topdown: each level's directories are opened up before fwalk
        # descends into them.
        for _root, dirs, _files, root_fd in os.fwalk(
            path, topdown=True, follow_symlinks=False, onerror=_ignore_walk_error
        ):
            for name in dirs:
                _chmod_owner_rwx(name, root_fd)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_fsafe.py -q`
Expected: all pass.

- [ ] **Step 5: Type-check and format**

Run: `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp/fsafe.py tests/test_fsafe.py` and `ruff format plugins/agy-hp/lib/agy_hp/fsafe.py tests/test_fsafe.py`
Expected: `Success: no issues found`; ruff reports nothing left to fix.

- [ ] **Step 6: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/fsafe.py tests/test_fsafe.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: restore owner permissions and retry when a tree cannot be removed"
```

---

### Task 2: `fsafe.prune_dirs` and `fsafe.prunable_cache`; `prune_runs` uses them

**Risk tier:** high — security surface: changes which directories the run prune deletes, and deletes trees a command controlled.

**Depends on:** Task 1

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/fsafe.py` (append; add `re` under `TYPE_CHECKING`)
- Modify: `plugins/agy-hp/lib/agy_hp/runner.py:911-957` (`prune_runs`); drop `import shutil` if nothing else in `runner.py` uses it
- Test: `tests/test_fsafe.py`, `tests/test_runner_outcomes.py:631-643`

**Interfaces:**
- Consumes: `fsafe.remove_tree(path: Path) -> bool` (Task 1).
- Produces: `fsafe.prune_dirs(root: Path, name_re: re.Pattern[str], max_age_s: float, now: float) -> int` and `fsafe.prunable_cache() -> bool`. `runner.prune_runs(now: Optional[float] = None) -> int` keeps its signature.

**Mirror:** `plugins/agy-hp/lib/agy_hp/runner.py:911-957`, the loop and checks to move unchanged apart from the removal call.

- [ ] **Step 1: Write the failing tests**

In `tests/test_fsafe.py`, add `import re` and `import time` to the imports, then append:

```python
def _aged(path: Path, seconds: float) -> None:
    t = time.time() - seconds
    os.utime(path, (t, t), follow_symlinks=False)


@needs_safe_rmtree
def test_prune_dirs_removes_only_old_matching_real_dirs(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    old, young, other = root / "x-1", root / "x-2", root / "y-1"
    for d in (old, young, other):
        d.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    link = root / "x-3"
    link.symlink_to(target)
    for p in (old, other, link):
        _aged(p, 100)
    assert fsafe.prune_dirs(root, re.compile(r"^x-\d$"), 50, time.time()) == 1
    assert not old.exists()
    assert young.exists()
    assert other.exists()
    assert link.is_symlink()
    assert target.exists()


def test_prune_dirs_without_a_root_is_zero(tmp_path: Path) -> None:
    assert fsafe.prune_dirs(tmp_path / "missing", re.compile(r"^x$"), 0, time.time()) == 0


def test_prune_dirs_refuses_a_symlinked_root(tmp_path: Path) -> None:
    real = tmp_path / "real"
    victim = real / "x-1"
    victim.mkdir(parents=True)
    _aged(victim, 100)
    link = tmp_path / "link"
    link.symlink_to(real)
    assert fsafe.prune_dirs(link, re.compile(r"^x-\d$"), 50, time.time()) == 0
    assert victim.exists()


def test_prunable_cache_is_false_without_a_cache() -> None:
    assert fsafe.prunable_cache() is False


def test_prunable_cache_refuses_a_group_writable_cache() -> None:
    cache = fsafe.ensure_private_dir(fsafe.cache_root())
    cache.chmod(0o770)
    try:
        assert fsafe.prunable_cache() is False
    finally:
        _REAL_CHMOD(cache, 0o700)


class _VanishedEntry:
    """A scandir entry removed by a concurrent prune before it was inspected."""

    name = "x-0"
    path = "/nonexistent/x-0"

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:  # noqa: ARG002 - os.DirEntry's signature
        raise FileNotFoundError(self.path)


@contextlib.contextmanager
def _with_vanished(entries: Any) -> Iterator[list[Any]]:
    with entries as listed:
        yield [_VanishedEntry(), *listed]


@needs_safe_rmtree
def test_prune_dirs_continues_past_an_entry_that_vanished(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    old = root / "x-1"
    old.mkdir(parents=True)
    _aged(old, 100)
    real_scandir = os.scandir

    def scandir(path: Any) -> Any:
        # Only the prune's own listing; rmtree's listings stay real.
        if path != root:
            return real_scandir(path)
        return _with_vanished(real_scandir(path))

    monkeypatch.setattr(os, "scandir", scandir)
    assert fsafe.prune_dirs(root, re.compile(r"^x-\d$"), 50, time.time()) == 1
    assert not old.exists()
```

In `tests/test_runner_outcomes.py`, add `import contextlib` to the imports and `from typing import Any` to the existing `typing` import, then replace `test_prune_continues_past_a_directory_it_cannot_remove` (lines 631-643) with these two tests:

```python
def test_prune_removes_a_run_a_command_made_unremovable() -> None:
    run_dir = runner.create_run_dir()
    locked = run_dir / "workspace" / "locked"
    locked.mkdir(parents=True)
    (locked / "f").write_text("x")
    locked.chmod(0)
    try:
        _aged(run_dir, 8)
        assert runner.prune_runs() == 1
        assert not run_dir.exists()
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.chmod(locked, 0o700)


def test_prune_continues_past_a_directory_it_cannot_remove(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stuck, old = runner.create_run_dir(), runner.create_run_dir()
    locked = stuck / "workspace" / "locked"
    locked.mkdir(parents=True)
    (locked / "f").write_text("x")
    locked.chmod(0)
    real_chmod = os.chmod

    def refuse(*_args: Any, **_kwargs: Any) -> None:
        msg = "refused"
        raise PermissionError(msg)

    monkeypatch.setattr(os, "chmod", refuse)
    try:
        _aged(stuck, 8)
        _aged(old, 8)
        assert runner.prune_runs() == 1
        assert not old.exists()
        assert stuck.exists()
    finally:
        monkeypatch.undo()
        with contextlib.suppress(FileNotFoundError):
            real_chmod(locked, 0o700)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_fsafe.py tests/test_runner_outcomes.py -q -k "prune"`
Expected: FAIL. The `fsafe` tests fail with `AttributeError` for `prune_dirs`/`prunable_cache`; `test_prune_removes_a_run_a_command_made_unremovable` fails because `prune_runs()` returns 0.

- [ ] **Step 3: Implement in `fsafe`**

In `plugins/agy-hp/lib/agy_hp/fsafe.py`, change `from typing import Optional` to `from typing import TYPE_CHECKING, Optional` and add after the imports:

```python
if TYPE_CHECKING:
    import re
```

Append:

```python
def prunable_cache() -> bool:
    """Report whether directories under the cache root may be pruned.

    :returns: False when ``shutil.rmtree`` does not resist symlink attacks
        on this platform, when the cache root is absent, or when it is not
        a private real directory owned by the user; True otherwise.
    :raises OSError: If the cache root cannot be inspected.
    """
    if not shutil.rmtree.avoids_symlink_attacks:
        return False
    cache = cache_root()
    if not cache.exists() and not cache.is_symlink():
        return False
    try:
        # Same check the run path applies; it never creates an existing dir.
        ensure_private_dir(cache)
    except UnsafePathError:
        return False
    return True


def prune_dirs(root: Path, name_re: re.Pattern[str], max_age_s: float, now: float) -> int:
    """Remove old directories directly under ``root``.

    Only real, user-owned directories whose names match ``name_re`` and
    whose modification time is more than ``max_age_s`` before ``now`` are
    removed, each with :func:`remove_tree`, and only under a real,
    user-owned ``root``. One entry that is not removed does not stop the
    others.

    :param root: Directory whose entries are pruned.
    :param name_re: Pattern an entry's whole name must match.
    :param max_age_s: Age in seconds beyond which an entry is removed.
    :param now: Current time, as from ``time.time()``.
    :returns: Number of directories removed.
    :raises OSError: If ``root`` exists but cannot be inspected.
    """
    try:
        root_stat = os.lstat(root)
    except FileNotFoundError:
        return 0
    if not stat.S_ISDIR(root_stat.st_mode) or root_stat.st_uid != os.getuid():
        return 0
    removed = 0
    with os.scandir(root) as entries:
        for entry in entries:
            if not name_re.fullmatch(entry.name):
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                # Removed or changed by a concurrent prune; the rest still go.
                continue
            if (
                stat.S_ISDIR(st.st_mode)
                and st.st_uid == os.getuid()
                and now - st.st_mtime > max_age_s
                and remove_tree(Path(entry.path))
            ):
                removed += 1
    return removed
```

- [ ] **Step 4: Replace the body of `runner.prune_runs`**

Replace `plugins/agy-hp/lib/agy_hp/runner.py:911-957` with:

```python
def prune_runs(now: Optional[float] = None) -> int:
    """Remove run directories older than seven days.

    Only real, user-owned, run-pattern directories directly under a real,
    user-owned run root are removed, and only when ``shutil.rmtree`` resists
    symlink attacks on this platform (:func:`fsafe.prunable_cache`). A run
    whose copy a command made unremovable by its mode bits is removed too
    (:func:`fsafe.remove_tree`).

    :param now: Current time; defaults to ``time.time()``.
    :returns: Number of directories removed.
    """
    if not fsafe.prunable_cache():
        return 0
    current = time.time() if now is None else now
    return fsafe.prune_dirs(runs_root(), RUN_NAME_RE, PRUNE_AGE_S, current)
```

Then run `grep -n "shutil" plugins/agy-hp/lib/agy_hp/runner.py`; if only the `import shutil` line remains, delete it.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_fsafe.py tests/test_runner_outcomes.py tests/test_session_context.py tests/test_background.py -q`
Expected: all pass (the existing `prune_runs` tests at `tests/test_runner_outcomes.py:394-455` included).

- [ ] **Step 6: Type-check and format**

Run: `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp tests/test_fsafe.py tests/test_runner_outcomes.py` and `ruff format plugins/agy-hp/lib/agy_hp/fsafe.py plugins/agy-hp/lib/agy_hp/runner.py tests/test_fsafe.py tests/test_runner_outcomes.py`
Expected: `Success: no issues found`; nothing left to fix.

- [ ] **Step 7: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/fsafe.py plugins/agy-hp/lib/agy_hp/runner.py tests/test_fsafe.py tests/test_runner_outcomes.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: prune runs through a shared loop that removes copies a command locked"
```

---

### Task 3: copy removal and the probe workspace use `remove_tree`

**Risk tier:** high — security surface: deletes copies and probe workspaces a still-running process may have changed (symlink race).

**Depends on:** Task 1

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/workcopy.py:333-356` (`remove_copy`), imports at lines 16-24
- Modify: `plugins/agy-hp/lib/agy_hp/commands_probes.py:437-448` (`_workspace`), imports at lines 14-31
- Test: `tests/test_workcopy.py`, `tests/test_commands_probes.py`

**Interfaces:**
- Consumes: `fsafe.remove_tree(path: Path) -> bool` (Task 1).
- Produces: no new names; `workcopy.remove_copy(run_dir: Path) -> None` keeps its signature.

**Mirror:** `tests/test_runner_outcomes.py:631-643`, a mode-0 directory restored in `finally`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_workcopy.py` (`contextlib` and `os` are already imported):

```python
def test_remove_copy_removes_a_directory_a_command_locked(repo: Path, run_dir: Path) -> None:
    made = workcopy.make_copy(repo, run_dir, [])
    locked = made.root / "d"
    (locked / "e").mkdir(parents=True)
    locked.chmod(0)
    try:
        workcopy.remove_copy(run_dir)
        assert not made.root.exists()
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.chmod(locked, 0o700)
```

In `tests/test_commands_probes.py`, add `import contextlib` and `import os` to the imports, then append:

```python
def test_the_probe_workspace_is_removed_after_a_command_locks_a_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _simulated_agy(monkeypatch)
    simulated = runner.run_agy
    locked: list[Path] = []

    def locking(req: runner.RunRequest) -> runner.RunResult:
        # Beside ws and outside, so no probe oracle reads it.
        d = req.workdir.parent / "locked"
        (d / "e").mkdir(parents=True, exist_ok=True)
        d.chmod(0)
        locked.append(d)
        return simulated(req)

    monkeypatch.setattr(runner, "run_agy", locking)
    try:
        cp.run_commands(AGY, lambda _argv: None)
        assert seen
        assert not any(req.workdir.parent.exists() for req in seen)
    finally:
        for d in locked:
            with contextlib.suppress(FileNotFoundError):
                os.chmod(d, 0o700)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_workcopy.py tests/test_commands_probes.py -q -k "locked or locks"`
Expected: FAIL; the copy and the probe base directory still exist.

- [ ] **Step 3: Implement**

In `plugins/agy-hp/lib/agy_hp/workcopy.py`, change `from agy_hp import gitdiff, guards, runner` to `from agy_hp import fsafe, gitdiff, guards, runner`, and replace the last paragraph of the `remove_copy` docstring and its last two lines:

```python
    The seven-day prune removes whatever is left. Removal goes through
    :func:`fsafe.remove_tree`, which needs rmtree's resistance to symlink
    attacks, because a process a command started may still be running and
    could swap a directory for a link, and which restores owner permissions
    a command removed (removal spec).

    :param run_dir: The run directory.
    """
    path = run_dir / WORKSPACE
    try:
        st = os.lstat(path)
    except OSError:
        return
    if not stat.S_ISDIR(st.st_mode):
        return
    runner.terminate_processes_in(path)
    fsafe.remove_tree(path)
```

Run `grep -n "shutil" plugins/agy-hp/lib/agy_hp/workcopy.py`; if only the import remains, delete `import shutil`.

In `plugins/agy-hp/lib/agy_hp/commands_probes.py`, change the `finally` of `_workspace` to:

```python
    finally:
        fsafe.remove_tree(base)
```

Run `grep -n "shutil" plugins/agy-hp/lib/agy_hp/commands_probes.py`; if only the import remains, delete `import shutil`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_workcopy.py tests/test_commands_probes.py -q`
Expected: all pass.

- [ ] **Step 5: Type-check and format**

Run: `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp tests/test_workcopy.py tests/test_commands_probes.py` and `ruff format plugins/agy-hp/lib/agy_hp/workcopy.py plugins/agy-hp/lib/agy_hp/commands_probes.py tests/test_workcopy.py tests/test_commands_probes.py`
Expected: `Success: no issues found`; nothing left to fix.

- [ ] **Step 6: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/workcopy.py plugins/agy-hp/lib/agy_hp/commands_probes.py tests/test_workcopy.py tests/test_commands_probes.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "fix: remove a copy or probe workspace in which a command locked a directory"
```

---

### Task 4: `validate` prunes old probe directories

**Risk tier:** high — security and concurrency: a new deleting prune of a cache root that a concurrent validate also uses.

**Depends on:** Task 2, Task 3

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/commands_probes.py` (add `import time`; `PROBE_NAME_RE` after `PROBE_NAMES`; `prune_probes` after `probes_root`)
- Modify: `plugins/agy-hp/lib/agy_hp/cli.py:1049-1054` (`validate` branch)
- Test: `tests/test_commands_probes.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: `fsafe.prunable_cache() -> bool`, `fsafe.prune_dirs(root, name_re, max_age_s, now) -> int` (Task 2); `runner.PRUNE_AGE_S`.
- Produces: `commands_probes.PROBE_NAME_RE: re.Pattern[str]` and `commands_probes.prune_probes(now: Optional[float] = None) -> int`.

**Mirror:** `plugins/agy-hp/lib/agy_hp/cli.py:1025-1030`, housekeeping under `contextlib.suppress(OSError, fsafe.UnsafePathError)`; tests mirror `tests/test_runner_outcomes.py:394-410`.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_commands_probes.py`. `contextlib` and `os` are imported since Task 3 and `time` already is; add `import tempfile` to the module imports (ruff forbids imports inside functions):

```python
def _aged(path: Path, days: float) -> None:
    t = time.time() - days * 86400
    os.utime(path, (t, t), follow_symlinks=False)


def test_prune_probes_removes_only_old_probe_directories(tmp_path: Path) -> None:
    fsafe.ensure_private_dir(fsafe.cache_root())
    root = fsafe.ensure_private_dir(cp.probes_root())
    old = root / "commands-abc123_x"
    locked = old / "ws" / "locked"
    locked.mkdir(parents=True)
    locked.chmod(0)
    young = root / "commands-young001"
    young.mkdir()
    odd = root / "other-abc12345"
    odd.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    link = root / "commands-link0001"
    link.symlink_to(target)
    for p in (old, odd, link):
        _aged(p, 8)
    try:
        assert cp.prune_probes() == 1
        assert not old.exists()
        assert young.exists()
        assert odd.exists()
        assert link.is_symlink()
        assert target.exists()
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.chmod(locked, 0o700)


def test_prune_probes_without_a_cache_is_zero() -> None:
    assert cp.prune_probes() == 0


def test_probe_name_pattern_matches_mkdtemp_names(tmp_path: Path) -> None:
    made = Path(tempfile.mkdtemp(prefix="commands-", dir=tmp_path))
    assert cp.PROBE_NAME_RE.fullmatch(made.name)
    assert not cp.PROBE_NAME_RE.fullmatch("commands-")
    assert not cp.PROBE_NAME_RE.fullmatch("commands-abc\n")
```

Append to `tests/test_cli.py`:

```python
def _validated() -> dict[str, object]:
    return {
        "status": "ok",
        "agyPath": None,
        "agyVersion": None,
        "source": None,
        "commands": False,
        "probes": [],
    }


@pytest.mark.usefixtures("project")
def test_validate_prunes_probe_directories_first(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    order: list[str] = []

    def prune() -> int:
        order.append("prune")
        return 0

    def fake(**_kwargs: object) -> dict[str, object]:
        order.append("validate")
        return _validated()

    monkeypatch.setattr(commands_probes, "prune_probes", prune)
    monkeypatch.setattr(probes, "validate_binary", fake)
    assert cli.main(["validate"]) == 0
    capsys.readouterr()
    assert order == ["prune", "validate"]


@pytest.mark.usefixtures("project")
def test_a_failed_probe_prune_does_not_block_validate(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom() -> int:
        msg = "cache root is a symlink"
        raise fsafe.UnsafePathError(msg)

    monkeypatch.setattr(commands_probes, "prune_probes", boom)
    monkeypatch.setattr(probes, "validate_binary", lambda **_kwargs: _validated())
    assert cli.main(["validate"]) == 0
    capsys.readouterr()
```

If `fsafe` is not in the `from agy_hp import (...)` list at `tests/test_cli.py:15-30`, add it.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_commands_probes.py tests/test_cli.py -q -k "prune_probes or probe_name_pattern or prunes_probe or probe_prune"`
Expected: FAIL with `AttributeError` for `prune_probes` / `PROBE_NAME_RE`.

- [ ] **Step 3: Implement in `commands_probes`**

Add `import time` to the imports in `plugins/agy-hp/lib/agy_hp/commands_probes.py` (sorted after `threading`). After the `PROBE_NAMES` tuple add:

```python
# Covers whatever suffix tempfile.mkdtemp(prefix="commands-") produces,
# whose length and alphabet tempfile does not document; the probes root is
# private to agy-hp, so the wider pattern matches nothing else.
PROBE_NAME_RE = re.compile(r"^commands-[A-Za-z0-9_]{1,64}$")
```

After `probes_root` add:

```python
def prune_probes(now: Optional[float] = None) -> int:
    """Remove probe directories older than seven days.

    A probe directory stays when its removal fails or ``validate`` is killed
    before removing it (removal spec "The probes root is pruned like the
    runs root"). The checks are the run prune's.

    :param now: Current time; defaults to ``time.time()``.
    :returns: Number of directories removed.
    """
    if not fsafe.prunable_cache():
        return 0
    current = time.time() if now is None else now
    return fsafe.prune_dirs(probes_root(), PROBE_NAME_RE, runner.PRUNE_AGE_S, current)
```

- [ ] **Step 4: Call it from `validate`**

In `plugins/agy-hp/lib/agy_hp/cli.py`, change the `validate` branch to:

```python
    if args.command == "validate":
        # Housekeeping, as for the run prune above: only validate leaves
        # probe directories, so only validate prunes them.
        with contextlib.suppress(OSError, fsafe.UnsafePathError):
            commands_probes.prune_probes()
        out = probes.validate_binary(
            before_launch=_launch_check(_project()), commands=commands_probes.run_commands
        )
        _print_final(out)
        return {"ok": 0, "not-installed": 3}.get(str(out["status"]), 5)
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_commands_probes.py tests/test_cli.py -q`
Expected: all pass.

- [ ] **Step 6: Type-check and format**

Run: `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp tests/test_commands_probes.py tests/test_cli.py` and `ruff format plugins/agy-hp/lib/agy_hp/commands_probes.py plugins/agy-hp/lib/agy_hp/cli.py tests/test_commands_probes.py tests/test_cli.py`
Expected: `Success: no issues found`; nothing left to fix.

- [ ] **Step 7: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/commands_probes.py plugins/agy-hp/lib/agy_hp/cli.py tests/test_commands_probes.py tests/test_cli.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: prune probe directories older than seven days when validate runs"
```

---

### Task 5: the descriptions say read-only by default

**Risk tier:** low — four description strings and one test, all written out verbatim here.

**Depends on:** none

**Files:**
- Modify: `plugins/agy-hp/.claude-plugin/plugin.json` (`description`)
- Modify: `.claude-plugin/marketplace.json` (`metadata.description`, `plugins[0].description`)
- Modify: `pyproject.toml:4` (`description`)
- Test: `tests/test_commands.py`

**Interfaces:**
- Consumes: none. Produces: none.

**Mirror:** `tests/test_commands.py:174-179`, a parametrized manifest test.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_commands.py`:

```python
def _descriptions() -> dict[str, str]:
    plugin = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    project = next(
        line
        for line in (ROOT / "pyproject.toml").read_text().splitlines()
        if line.startswith("description = ")
    )
    return {
        "plugin.json": plugin["description"],
        "marketplace plugin entry": market["plugins"][0]["description"],
        "marketplace metadata": market["metadata"]["description"],
        "pyproject.toml": json.loads(project.split(" = ", 1)[1]),
    }


def test_descriptions_say_read_only_by_default() -> None:
    found = _descriptions()
    for name in ("plugin.json", "marketplace plugin entry"):
        assert "/agy-hp:ask --commands" in found[name], name
    for name, text in found.items():
        assert "read-only by default" in text, name
        assert not text.startswith("Read-only"), name
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `.venv/bin/pytest tests/test_commands.py -q -k read_only_by_default`
Expected: FAIL on `plugin.json` missing `/agy-hp:ask --commands`.

- [ ] **Step 3: Rewrite the descriptions**

`plugins/agy-hp/.claude-plugin/plugin.json`, `description`:

```
Antigravity CLI (agy) for Claude Code and hyperpowers, read-only by default: /agy-hp:setup, /agy-hp:ask, /agy-hp:review, and /agy-hp:status, /agy-hp:result, /agy-hp:cancel for background jobs. /agy-hp:ask --commands lets agy run commands in a sandboxed copy of the repository. Optional triggers, off until chosen in /agy-hp:setup, let Claude run agy on its own when a change is done, before a commit, when stuck on a bug, or before presenting a design. Enforces agy settings and Claude Code permissions together.
```

`.claude-plugin/marketplace.json`, `plugins[0].description`:

```
Antigravity CLI (agy) for Claude Code and hyperpowers, read-only by default: /agy-hp:setup, /agy-hp:ask, /agy-hp:review, and /agy-hp:status, /agy-hp:result, /agy-hp:cancel for background jobs. /agy-hp:ask --commands lets agy run commands in a sandboxed copy of the repository. Optional triggers, off until chosen in /agy-hp:setup, let Claude run agy on its own when a change is done, before a commit, when stuck on a bug, or before presenting a design.
```

`.claude-plugin/marketplace.json`, `metadata.description`:

```
Antigravity CLI integration for Claude Code and hyperpowers, read-only by default.
```

`pyproject.toml` line 4:

```toml
description = "Antigravity CLI plugin for Claude Code, read-only by default"
```

Change only those strings; leave every version field alone.

- [ ] **Step 4: Run the manifest tests to verify they pass**

Run: `.venv/bin/pytest tests/test_commands.py -q`
Expected: all pass, including `test_manifest_descriptions_list_every_command` and `test_manifest_descriptions_mention_the_triggers`.

- [ ] **Step 5: Commit**

```bash
git add plugins/agy-hp/.claude-plugin/plugin.json .claude-plugin/marketplace.json pyproject.toml tests/test_commands.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "docs: describe agy-hp as read-only by default and name ask --commands"
```

---

## After the tasks: release and manual acceptance (controller)

These steps need the live agy, the user's settings and a restart, so the controller runs them, not a task subagent. Steps 1-2 run after the final whole-branch review and before hyperpowers:finishing-a-development-branch; steps 3-5 run after its records commit.

1. Outside the sandbox: `.venv/bin/pytest -q`, `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp tests`, `ruff check .` and `ruff format --check .`.
2. Validate from the repository, outside the sandbox: `AGY_BIN=/Users/user/.local/bin/agy-wrapper plugins/agy-hp/bin/agy-hp validate` (about ten minutes; run it as a tracked background job). Expect `"status": "ok"`, `"commands": true` and every `commands-*` probe passed, and `~/.cache/agy-hp/probes` empty afterwards. If `commands` is false, stop and report the probe notes to the user; do not release.
3. Bump with `/Users/user/Applications/micromamba/envs/main/bin/vrzn -y bump patch` (0.5.0 to 0.5.1), check `vrzn get` shows 0.5.1 in all four locations, and commit the files it changed (`pyproject.toml`, `plugins/agy-hp/.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`) with the message `chore: bump version to 0.5.1`, after the leak scan. Then run `claude plugin marketplace update cc-agy-hyperpowers` and `claude plugin update agy-hp@cc-agy-hyperpowers` outside the sandbox, and ask the user to restart Claude Code.
4. Manual acceptance 1 (spec): with the installed 0.5.1 shim, in this repository, `"<shimPath>" ask --commands -- '<prompt asking agy to run: mkdir -p d/e && chmod 000 d, then report ls -ld d>'` returns an answer, and the run directory it reports has no `workspace` afterwards.
5. Manual acceptance 2 (spec): create `~/.cache/agy-hp/probes/commands-accept00/locked` (mode 700 for the probes root and the new directory), `chmod 000` the `locked` subdirectory, then `touch -t` `commands-accept00` to a date more than seven days back. Run `AGY_BIN=/Users/user/.local/bin/agy-wrapper "<shimPath>" validate` as a tracked background job. Expect `commands-accept00` gone and `"commands": true`.
