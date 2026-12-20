# Settings Update Backlog Tests Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use hyperpowers:subagent-driven-development (recommended) or hyperpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. A correction added during execution that alters one of the spec's decisions names it: `Correction (<date>), decision <N> (<title>):`.

**Spec:** docs/hyperpowers/specs/2026-12-19-agy-hp-settings-update-design.md

**Goal:** Close the six test gaps that `BACKLOG.md` records for the agy-hp settings update, so every behaviour those entries name is pinned by a test.

**Architecture:** Tests only. Each task adds tests to the test file that already covers its code: `tests/test_settings_update.py` for planning and applying, `tests/test_cli.py` for the `settings` subcommand, and `tests/test_commands.py` for `setup.md`. The production code is believed correct, so each new test is expected to pass at once. A mutation check proves each one can fail. No task edits `BACKLOG.md`. At the end of the branch, the finishing step's "Completed Entries" rule (hyperpowers:finishing-a-development-branch, `settle-open-items.md`) removes the six entries this plan completes, in a commit of its own.

**Tech Stack:** Python 3.9+ stdlib, pytest, the repository's `.venv`.

## Global Constraints

- No production code changes. If a new test fails against the unchanged code, stop and report BLOCKED with the failing output: that is a bug for the controller to route, not something to fix in a test task.
- Each new test gets a mutation check instead of a RED run. Copy the production file to a scratch directory outside the repository, apply the mutation the step names in the repository copy, run the test and see it fail, then copy the original back. Afterwards `git status --short` must list only the task's test file. Never use `git checkout --`, `git restore` or `git stash`.
- Tests and their helpers are fully type-annotated: `mypy --python-executable .venv/bin/python` runs in strict mode over `tests/`. Where a snippet below only describes a helper, the signature it gives is the one to write. Task 1 adds `NoReturn` to the `from typing import ...` line of `tests/test_settings_update.py` (it currently imports only `TYPE_CHECKING`); Task 2 uses it too. Ruff's test ignores (`pyproject.toml:40`) allow private access (`SLF001`) and bare asserts.
- Some `tests/test_cli.py` tests need `ps`, which the Bash sandbox blocks. Re-run a failure that says "operation not permitted" or mentions `ps` with the sandbox disabled before treating it as real.
- Commit messages use the `test:` prefix, with no AI-attribution or `Co-Authored-By` lines. Before each commit, `git diff --cached | python3 ~/.claude/scripts/realval-scan.py` must print `hits: 0`.

## Review Focus

1. A symlink loop at the user path is malformed like any unreadable user file, so it must be an error, as it is for the local file. Task 1's loop test is parametrized over the user, local and managed roles.
2. On Python 3.13 and later, `Path.resolve()` no longer raises on a symlink loop, so `_resolve`'s fallback runs only on older interpreters. Task 1 tests the fallback directly with a patched `resolve`, and its loop-through-`discover` tests must pass on 3.9 and on 3.15 alike.
3. A test run as root can read a mode-000 file, which would make Task 2's re-read test pass for the wrong reason. That test is skipped when `os.geteuid() == 0`.
4. Patching `os.fsync` also hits the directory fsync after the rename. Task 2's fault test depends on the file fsync, which comes first, raising before the rename. It asserts a plain `OSError` and an unchanged target, which a `NotDurableError` (raised after the rename) would not give.

## Grounding

- Plan test shape, `layout` fixture and `get` helper: `tests/test_settings_update.py:117-133`; managed-file setup: `tests/test_settings_update.py:232-242`.
- Malformed-file error and shared-file skip: `tests/test_settings_update.py:300-320`.
- Apply error paths through `wrap_write_file`: `tests/test_settings_update.py:450-467`, `:538-557`, `:625-636`; error-object shape: `:639-647`.
- `write_file` fault injection: `tests/test_settings_update.py:672-686`.
- CLI `settings` tests and the `main_settings` helper: `tests/test_cli.py:1717-1747`; launch from a subdirectory: `tests/test_cli.py:904-919`; `_init_repo`: `tests/test_cli.py:700-706`; `project` fixture: `tests/test_cli.py:55-59`.
- Prose guard test over `setup.md` step 2: `tests/test_commands.py:223-247`.
- Isolated `HOME` for every non-live test: `tests/conftest.py:262-268`.
- Code under test: `_change` `plugins/agy-hp/lib/agy_hp/settings_update.py:292-322`, `_resolve` `:164-170`, `discover` `:212-264`, `write_file` `:393-432`, `_apply` `:482-505`, `run`/`plan_now` `:508-554`, `cli._settings` `plugins/agy-hp/lib/agy_hp/cli.py:304-323`.

---

### Task 1: Planning and discovery tests

**Risk tier:** low — test-only change.

**Depends on:** none

**Files:**
- Test: `tests/test_settings_update.py`

**Interfaces:**
- Consumes: the file's existing `layout`, `write`, `files_for`, `plan_for`, `get`, `user_path`, `local_path`, `shared_path`, `managed_path`, `stale`, `SHIM`, `OLD`, and `current_entries`, `make_plan`, `SettingsUpdateError`, `settings_update._resolve`.
- Produces: nothing other tasks use.

**Mirror:** `tests/test_settings_update.py:117-133` for plan assertions; `:300-320` for read errors and the shared skip.

- [ ] **Step 1: Add the managed-holds-one-key test** (backlog: "Test entry rules when managed settings hold one key")

```python
@pytest.mark.parametrize(("held", "added"), [(ALLOW, EXCLUDED), (EXCLUDED, ALLOW)])
def test_managed_holding_one_entry_adds_only_the_other(
    layout: Layout, held: str, added: str
) -> None:
    current = current_entries(SHIM)
    section, field = held.split(".")
    write(managed_path(layout), {section: {field: [current[held]]}})
    write(user_path(layout), {})
    [change] = plan_for(layout).changes
    assert change.file.role == "user"
    assert change.remove == []
    assert change.add == [(added, current[added])]
    assert get(change.new_data, added) == [current[added]]
    assert section not in change.new_data
```

Mutation check: in `_change`, delete `and not managed_holds[key]` from the final append condition. Both entries are then added and the test fails.

- [ ] **Step 2: Add the replace-while-managed-holds-current test**

Spec "The plan" step 1: the user file's first stale entry is replaced in place unless the user file already holds the current entry. Managed files do not change that.

```python
def test_stale_user_entries_are_replaced_while_managed_holds_current(layout: Layout) -> None:
    write(managed_path(layout), {
        "permissions": {"allow": [f"Bash({SHIM}:*)"]},
        "sandbox": {"excludedCommands": [f"{SHIM} *"]},
    })
    write(user_path(layout), {
        "permissions": {"allow": ["Read(x)", f"Bash({OLD}:*)"]},
        "sandbox": {"excludedCommands": [f"{OLD} *"]},
    })
    plan = plan_for(layout)
    [change] = plan.changes
    assert get(change.new_data, ALLOW) == ["Read(x)", f"Bash({SHIM}:*)"]
    assert get(change.new_data, EXCLUDED) == [f"{SHIM} *"]
    assert change.remove == [(ALLOW, f"Bash({OLD}:*)"), (EXCLUDED, f"{OLD} *")]
    assert change.add == [(ALLOW, f"Bash({SHIM}:*)"), (EXCLUDED, f"{SHIM} *")]
    assert plan.unchanged == []
```

Mutation check: add `and not managed_holds[key]` to the in-place replacement condition (`if managed_holds is not None and not holds:`). The stale entries are then removed without being replaced and the test fails.

- [ ] **Step 3: Add the `_resolve` fallback test** (backlog: "Test the symlink-loop fallback in settings discovery")

```python
@pytest.mark.parametrize(
    "exc",
    [RuntimeError("Symlink loop from 'x'"), OSError(errno.ELOOP, "Too many levels of symbolic links")],
)
def test_resolve_falls_back_to_abspath(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    path = tmp_path / "a" / ".." / "settings.json"
    # patch type(path).resolve with raising(*_args: object, **_kwargs: object) -> NoReturn
    assert settings_update._resolve(path) == tmp_path / "settings.json"
```

Patch with `monkeypatch.setattr(type(path), "resolve", raising)`, the same way `:672-686` patches `replace`.

Mutation check: make the fallback `return path`. The result keeps `a/..` and the test fails.

- [ ] **Step 4: Add the symlink-loop tests through `discover`**

```python
@pytest.mark.parametrize("which", ["user", "local", "managed"])
def test_symlink_loop_settings_file_is_an_error(layout: Layout, which: str) -> None:
    path = {"user": user_path, "local": local_path, "managed": managed_path}[which](layout)
    if which != "user":
        write(user_path(layout), {})
    path.parent.mkdir(parents=True, exist_ok=True)  # the layout does not create managed/
    path.symlink_to(path)
    with pytest.raises(SettingsUpdateError, match="cannot be read") as info:
        files_for(layout)
    assert info.value.reason.startswith(str(path))


def test_symlink_loop_shared_file_is_skipped(layout: Layout) -> None:
    shared_path(layout).symlink_to(shared_path(layout))
    write(user_path(layout), stale())
    files = files_for(layout)
    [shared] = [f for f in files if f.role == "shared"]
    assert (shared.raw, shared.data) == (None, None)
    assert [c.file.role for c in make_plan(files, SHIM).changes] == ["user"]
```

Mutation checks, one for each test:
- In `discover`, change `if role != "shared": raise` so that it never raises. The parametrized error test then fails.
- In `discover`, replace that `if role != "shared":` guard with an unconditional `raise`. The shared test then fails.

- [ ] **Step 5: Run the file's tests**

Run: `.venv/bin/python -m pytest tests/test_settings_update.py -q`
Expected: every test passes (86 before this task, 95 after).

Run: `mypy --python-executable .venv/bin/python tests/test_settings_update.py`
Expected: `Success: no issues found`.

Run: `ruff check tests/test_settings_update.py` and `ruff format --check tests/test_settings_update.py`
Expected: `All checks passed!` and `1 file already formatted`.

- [ ] **Step 6: Commit**

```bash
git add tests/test_settings_update.py
git commit -m "test: pin settings plan rules for managed entries and symlink loops"
```

### Task 2: Apply error-path tests

**Risk tier:** low — test-only change.

**Depends on:** Task 1 (same test file)

**Files:**
- Test: `tests/test_settings_update.py`

**Interfaces:**
- Consumes: the file's existing `layout`, `write`, `run_for`, `plan_id_of`, `stale`, `wrap_write_file`, `user_path`, `local_path`, `RESULT_KEYS`, `SETTINGS_CHANGED_REASON`, `OLD`, and `settings_update.discover`, `write_file`.
- Produces: nothing other tasks use.

**Mirror:** `tests/test_settings_update.py:538-557` and `:625-636` for partial applies; `:672-686` for `write_file` faults.

- [ ] **Step 1: Add the re-read failure test** (backlog: "Test the OSError paths of settings apply")

```python
@pytest.mark.skipif(os.geteuid() == 0, reason="root can read a mode-000 file")
def test_reread_failure_stops_apply(layout: Layout, monkeypatch: pytest.MonkeyPatch) -> None:
    user = write(user_path(layout), stale())
    local = write(local_path(layout), stale())
    first = run_for(layout)
    before = local.read_bytes()
    wrap_write_file(monkeypatch, lambda: local.chmod(0))
    try:
        out = run_for(layout, plan_id_of(first))
    finally:
        local.chmod(0o600)
    assert (out["status"], out["applied"]) == ("error", False)
    reason = str(out["reason"])
    assert reason.startswith(f"cannot write {local.resolve()}: ")
    assert "Permission denied" in reason
    assert out["written"] == [str(user.resolve())]
    assert (out["planId"], out["changes"]) == (None, [])
    assert local.read_bytes() == before
```

`planId` is null because the fresh plan cannot read the local file either.

Mutation check: delete `_apply`'s `except OSError as exc: return f"cannot write ..."` clause on the re-read. The `PermissionError` then escapes `run` and the test fails.

- [ ] **Step 2: Add the planning OSError tests**

`failing_discover(*_args: object, **_kwargs: object) -> NoReturn` is a module-level helper that raises `OSError(errno.EACCES, "Permission denied")`.

```python
def test_plan_oserror_becomes_error_object(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_update, "discover", failing_discover)
    out = run_for(layout)
    assert set(out) == RESULT_KEYS
    assert (out["status"], out["exitCode"], out["planId"]) == ("error", 5, None)
    assert out["reason"] == "cannot read the settings files: [Errno 13] Permission denied"


def test_refresh_oserror_after_partial_write(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = write(user_path(layout), stale())
    local = write(local_path(layout), stale())
    first = run_for(layout)
    # after_first() -> None: rewrite local with an extra "Read(q)" entry so the
    # re-read differs, then patch discover with failing_discover
    wrap_write_file(monkeypatch, after_first)
    out = run_for(layout, plan_id_of(first))
    assert (out["status"], out["reason"]) == ("error", SETTINGS_CHANGED_REASON)
    assert out["written"] == [str(user.resolve())]
    assert (out["planId"], out["changes"], out["unchanged"]) == (None, [], [])
```

Mutation check: delete `plan_now`'s `except OSError` clause. The `OSError` then escapes `run` and both tests fail.

- [ ] **Step 3: Add the `write_file` fault-injection test** (backlog: "Fault-inject write, fchmod and fsync in write_file")

```python
@pytest.mark.parametrize("point", ["write", "fchmod", "fsync"])
def test_write_file_failure_before_rename_keeps_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    target = tmp_path / "settings.json"
    target.write_bytes(b"old")
    # make `point` raise OSError(errno.ENOSPC, "No space left on device")
    with pytest.raises(OSError, match="No space left"):
        write_file(target, b"new", 0o600)
    assert target.read_bytes() == b"old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.json"]
```

How to inject each failure (`fail(*_args: object) -> NoReturn` raises the `ENOSPC` error):
- `fchmod`: `monkeypatch.setattr(os, "fchmod", fail)`.
- `fsync`: `monkeypatch.setattr(os, "fsync", fail)`. The file fsync runs before the rename.
- `write`: wrap the real `os.fdopen` so that it returns a small annotated proxy class around the real file. The proxy's `write` calls `fail`. Its `fileno` and `flush` call through to the real file. Its `__enter__` enters the real file and returns the proxy itself, not the real file: `write_file` writes through the `with ... as fh` target, so returning the real file would bypass the failing `write`. Its `__exit__` exits the real file, so the descriptor is closed.

Mutation check: remove the `tmp.unlink()` cleanup in `write_file`. The temporary file is then left behind and the listing assertion fails for all three points.

- [ ] **Step 4: Run the file's tests**

Run: `.venv/bin/python -m pytest tests/test_settings_update.py -q`
Expected: every test passes (101 after this task).

Run: `mypy --python-executable .venv/bin/python tests/test_settings_update.py`
Expected: `Success: no issues found`.

Run: `ruff check tests/test_settings_update.py` and `ruff format --check tests/test_settings_update.py`
Expected: `All checks passed!` and `1 file already formatted`.

- [ ] **Step 5: Commit**

```bash
git add tests/test_settings_update.py
git commit -m "test: cover settings apply failures before the rename and while re-planning"
```

### Task 3: `settings` subcommand launch-directory tests

**Risk tier:** low — test-only change.

**Depends on:** none

**Files:**
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: the file's existing `project` fixture, `_init_repo`, `main_settings`, `claude_rules`, `settings_update`, and `settings_update.result_object(status, reason, shim, plan, written, applied)`.
- Produces: nothing other tasks use.

**Mirror:** `tests/test_cli.py:1734-1747` for the `settings` call; `:904-919` for launching from a subdirectory.

- [ ] **Step 1: Add the argument test** (backlog: "Test launch_dir selection in the settings subcommand")

`settings_update.run` is replaced with a recorder, `record(project_root: Path, launch_dir: Optional[Path], **kwargs: object) -> dict[str, object]`. It appends `(project_root, launch_dir)` to `calls: list[tuple[Path, Optional[Path]]]` and returns `settings_update.result_object("ok", None, str(kwargs["shim"]), None, [], False)`.

```python
@pytest.mark.parametrize("below", [False, True])
def test_settings_passes_launch_dir_only_below_the_root(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    below: bool,
) -> None:
    _init_repo(project)
    sub = project / "pk" / "fo"
    sub.mkdir(parents=True)
    if below:
        monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(sub))
    # monkeypatch settings_update.run with the recorder; calls is its list
    code, _ = main_settings(capsys)
    assert code == 0
    assert calls == [(project.resolve(), sub.resolve() if below else None)]
```

Mutation check: in `cli._settings`, pass `project.launch_dir` unconditionally. The root case then records `project.resolve()` instead of `None` and the test fails.

- [ ] **Step 2: Add the behaviour test**

```python
def test_settings_from_a_subdirectory_plans_its_local_file(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(claude_rules, "MANAGED_ROOTS", {sys.platform: tmp_path / "managed"})
    _init_repo(project)
    sub = project / "pk" / "fo"
    entry = "Bash(/opt/old/agy-hp/0.6.1/bin/agy-hp:*)"
    local = sub / ".claude" / "settings.local.json"
    local.parent.mkdir(parents=True)
    local.write_text(json.dumps({"permissions": {"allow": [entry]}}))
    (Path.home() / ".claude").mkdir()
    expected = str(sub.resolve() / ".claude" / "settings.local.json")
    _, at_root = main_settings(capsys)
    assert expected not in [c["path"] for c in at_root["changes"]]
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(sub))
    code, out = main_settings(capsys)
    assert code == 0
    [change] = [c for c in out["changes"] if c["role"] == "local"]
    assert change["path"] == expected
    assert change["remove"] == [{"key": "permissions.allow", "entry": entry}]
```

Mutation check: in `cli._settings`, pass `None` as `launch_dir` unconditionally. The subdirectory's local file then drops out of the plan and the test fails.

- [ ] **Step 3: Run the tests**

Run: `.venv/bin/python -m pytest tests/test_cli.py -q -k settings`
Expected: every selected test passes (10 before this task, 13 after; re-run with the sandbox disabled if `ps` is blocked).

Run: `mypy --python-executable .venv/bin/python tests/test_cli.py`
Expected: `Success: no issues found`.

Run: `ruff check tests/test_cli.py` and `ruff format --check tests/test_cli.py`
Expected: `All checks passed!` and `1 file already formatted`.

- [ ] **Step 4: Commit**

```bash
git add tests/test_cli.py
git commit -m "test: pin how the settings subcommand chooses its launch directory"
```

### Task 4: Setup's question and retry bounds

**Risk tier:** low — test-only change.

**Depends on:** none

**Files:**
- Test: `tests/test_commands.py`

**Interfaces:**
- Consumes: the file's existing `_body(name: str) -> str`.
- Produces: `_settings_step() -> str`, the `setup.md` text from the plan command up to the `validate` command, used by both settings guard tests.

**Mirror:** `tests/test_commands.py:223-247`.

- [ ] **Step 1: Extract the slice helper**

Move the `step2` slice out of `test_setup_guards_the_settings_apply` into `_settings_step() -> str` and call it there. That test's assertions stay as they are.

- [ ] **Step 2: Add the bounds test** (backlog: "Pin setup's no-question and retry rules in tests")

Each bullet in step 2 of `setup.md` is a single line. Add a module-level helper `_bullet(step: str, prefix: str) -> str` that returns the one stripped line of `step` starting with `prefix`, and fails unless exactly one line matches. Below, `bullet(p)` stands for `_bullet(step2, p)`.

```python
def test_setup_settings_step_bounds_questions_and_retries() -> None:
    step2 = _settings_step()
    assert "ask no question" in bullet("- If `status` is `error`")
    assert "ask no question" in bullet("- If `status` is `ok` and `changes` is empty")
    retry = bullet("- If this was the first `--apply` call")
    assert "and `planId` is not null" in retry
    assert "If the new `changes` is empty, tell the user the entries are current and ask no question" in retry
    assert step2.count("ask once more") == 1
    stop = bullet("- On a null `planId`")
    assert "a second settings-changed failure" in stop
    assert "runs no further `--apply`" in stop
```

Mutation check: in `plugins/agy-hp/commands/setup.md`, delete ", and ask no question" from the `error` bullet. The test then fails. Restore the file from the scratch copy.

- [ ] **Step 3: Run the tests**

Run: `.venv/bin/python -m pytest tests/test_commands.py -q`
Expected: every test passes (54 before this task, 55 after).

Run: `mypy --python-executable .venv/bin/python tests/test_commands.py`
Expected: `Success: no issues found`.

Run: `ruff check tests/test_commands.py` and `ruff format --check tests/test_commands.py`
Expected: `All checks passed!` and `1 file already formatted`.

- [ ] **Step 4: Commit**

```bash
git add tests/test_commands.py
git commit -m "test: pin setup's settings question and retry bounds"
```
