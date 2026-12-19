# agy-hp settings update Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use hyperpowers:subagent-driven-development (recommended) or hyperpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. A correction added during execution that alters one of the spec's decisions names it: `Correction (<date>), decision <N> (<title>):`.

**Spec:** docs/hyperpowers/specs/2026-12-19-agy-hp-settings-update-design.md

**Goal:** `/agy-hp:setup` works out which agy-hp entries in Claude Code settings are stale or missing, shows the change, and makes it when the user agrees.

**Architecture:** A new module `agy_hp/settings_update.py` finds the settings files with their roles, computes the plan and its id, and applies it with per-file atomic writes. `cli.py` exposes it as `agy-hp settings [--apply <planId>]`, which always prints one JSON line. `commands/setup.md` gets a new step 2 that runs it and asks the user, and the README describes the new behaviour.

**Tech Stack:** Python 3.9+ standard library (json, hashlib, os, pathlib), pytest, mypy --strict, ruff.

## Global Constraints

- Python 3.9+ standard library only at runtime, behind the `bin/agy-hp` shim.
- Dev tooling: pytest, Hypothesis, ruff with `ruff format`, `mypy --strict` over `lib/` and `tests/`, shellcheck.
- reST docstrings; no secrets in the repository; leak scan before every commit: `git diff --cached | python3 ~/.claude/scripts/realval-scan.py` must print `hits: 0`.
- Never `--dangerously-skip-permissions` or caller-supplied agy flags.
- agy-hp changes a Claude Code settings file only through `agy-hp settings --apply`, only the two entry forms `Bash(<shimPath>:*)` (in `permissions.allow`) and `<shimPath> *` (in `sandbox.excludedCommands`), only in `~/.claude/settings.json` and the project's `.claude/settings.local.json`, and setup runs `--apply` only after the user agrees to the plan it showed. Claude never edits a settings file itself.
- Serialization of a changed file: `json.dumps(obj, indent=2, ensure_ascii=False) + "\n"`, UTF-8.
- Commit messages carry no Co-Authored-By or AI-attribution lines.
- Test command: `.venv/bin/python -m pytest <path> -q` from the repository root.
- **Merge-expected files:** none

## Review Focus

- A settings file with non-ASCII text elsewhere (a hook command with `é`): the rewrite keeps it byte-for-byte; only the agy-hp entries change. Test in Task 2.
- Two stale entries of the same key in the user file (left over from two updates): the first is replaced in place and the second removed, so exactly one current entry remains. Test in Task 1.
- Non-string items in `permissions.allow` (a stray `null` or number): skipped by the plan and kept unchanged in the written file. Test in Task 2.
- Variants a person wrote by hand (`Bash(/x/bin/agy-hp *)`, `Bash(bin/agy-hp:*)`, `/x/bin/agy-hp-dev *`): never touched. Test in Task 1.
- `settings --apply` interrupted by SIGINT during the writes: the JSON line still reports exactly the files whose rename completed. Covered by holding signals in Task 3, the same way `_config` does; test in Task 3.

## Grounding

- Always-JSON subcommand list: `plugins/agy-hp/lib/agy_hp/cli.py:82` (`_ALWAYS_JSON`).
- Subcommand parser without help, `--format` accepted and ignored: `plugins/agy-hp/lib/agy_hp/cli.py:102-105` (`config`).
- Handler that holds SIGINT/SIGTERM across a write and prints one line: `plugins/agy-hp/lib/agy_hp/cli.py:262-287` (`_config`).
- Output shape kept on usage and internal errors: `plugins/agy-hp/lib/agy_hp/cli.py:290-300` (`_emit_any`).
- Dispatch branch: `plugins/agy-hp/lib/agy_hp/cli.py:1059-1060`.
- Project root and launch directory: `plugins/agy-hp/lib/agy_hp/cli.py:163-178` (`_Project`, `_project`).
- Shim path: `plugins/agy-hp/lib/agy_hp/locate.py:185-190` (`shim_path`).
- Settings file candidates: `plugins/agy-hp/lib/agy_hp/claude_rules.py:77-103` (`settings_files`); managed root `claude_rules.py:57-62` (`default_managed_root`).
- Error class carrying a reason, and a not-durable subclass: `plugins/agy-hp/lib/agy_hp/config.py:29-54`.
- Temp file, fsync, rename, temp cleanup in `finally`, directory fsync: `plugins/agy-hp/lib/agy_hp/config.py:182-230` (`write_triggers`).
- reST docstrings: `plugins/agy-hp/lib/agy_hp/config.py:182-194`.
- Test layout fixture with separate project, home and managed dirs: `tests/test_claude_rules.py:20-29`.
- In-process CLI test that restores the umask `cli.main` sets: `tests/test_cli_config.py:39-52`; subprocess shape test: `tests/test_cli_config.py:27-36`.
- `CLAUDE_PROJECT_DIR` project fixture: `tests/test_cli.py:51-56`.
- Isolated HOME for every test (autouse): `tests/conftest.py:256-270`.
- Ordered assertions over setup.md text: `tests/test_commands.py:183-200`.

---

### Task 1: Entry recognition, discovery and the plan

**Risk tier:** high — decides which Claude Code permission and sandbox-exclusion entries change (a security surface); no writes yet

**Depends on:** none

**Files:**
- Create: `plugins/agy-hp/lib/agy_hp/settings_update.py`
- Test: `tests/test_settings_update.py`

**Interfaces:**
- Consumes: `claude_rules.settings_files(project_root, *, home, managed_root, launch_dir)`.
- Produces (all in `agy_hp.settings_update`):
  - `ALLOW = "permissions.allow"`, `EXCLUDED = "sandbox.excludedCommands"`, `KEYS = (ALLOW, EXCLUDED)`
  - `class SettingsUpdateError(Exception)` with attribute `reason: str` (constructor `SettingsUpdateError(reason: str)`).
  - `current_entries(shim: str) -> dict[str, str]` returning `{ALLOW: f"Bash({shim}:*)", EXCLUDED: f"{shim} *"}`.
  - `entry_path(key: str, entry: str) -> Optional[str]`: the path of an agy-hp entry, else `None`.
  - `@dataclass(frozen=True) class SettingsFile`: `path: Path` (the candidate path, first in `settings_files` order), `resolved: Path`, `role: str` (`"managed" | "user" | "shared" | "local"`), `raw: Optional[bytes]` (`None` when missing or a skipped shared file), `data: Optional[dict[str, object]]` (`None` likewise).
  - `discover(project_root: Path, *, home: Path, managed_root: Optional[Path], launch_dir: Optional[Path]) -> list[SettingsFile]`, raising `SettingsUpdateError`.
  - `@dataclass(frozen=True) class FileChange`: `file: SettingsFile`, `remove: list[tuple[str, str]]`, `add: list[tuple[str, str]]` (each `(key, entry)`), `new_data: dict[str, object]`, `reformats: bool`.
  - `@dataclass(frozen=True) class Plan`: `plan_id: str`, `changes: list[FileChange]` (user file first, then local files in discover order), `unchanged: list[dict[str, str]]` (each `{"path", "role", "key", "entry"}`, path as `str(file.path)`).
  - `plan_id(shim: str, files: Sequence[SettingsFile]) -> str`
  - `make_plan(files: Sequence[SettingsFile], shim: str) -> Plan`
  - `serialize(data: dict[str, object]) -> bytes`

**Mirror:** `plugins/agy-hp/lib/agy_hp/config.py:29-54` for the error class; `tests/test_claude_rules.py:20-29` for the test layout.

Rules the code keeps (spec "Entries and plan"):
- `entry_path`: for `ALLOW`, the entry must be `"Bash(" + p + ":*)"`; for `EXCLUDED`, `p + " *"`; `p` must start with `/` and end with `/bin/agy-hp`. Anything else, or any other key, returns `None`. Current means `p == shim` by exact string comparison.
- `discover`: take `settings_files(...)`. A candidate is `managed` when it is under `managed_root`, `user` when it equals `home / ".claude" / "settings.json"`, otherwise `shared` for `settings.json` and `local` for `settings.local.json`. Resolve each with `Path.resolve()`. Candidates with the same resolved path become one `SettingsFile` whose role is the highest in the priority order managed, user, shared, local, and whose `path` is the first such candidate in `settings_files` order. Keep the list in `settings_files` order of first appearance.
- Malformed means: unreadable, not valid JSON, top level not an object, `permissions` or `sandbox` present and not an object, `permissions.allow` or `sandbox.excludedCommands` present and not a list. A malformed managed, user or local file raises `SettingsUpdateError` with a reason that starts with the file's path. A malformed shared file gets `raw=None, data=None`. A missing file gets `raw=None, data=None`.
- If the user file is missing and `home / ".claude"` does not exist, raise `SettingsUpdateError` whose reason names `home / ".claude"`.
- `make_plan`, per key: in the user file, the first stale entry is replaced at its index by the current entry unless the user file already holds the current entry, in which case it is removed; every further stale entry is removed. In each local file every stale entry is removed. If after that neither the user file nor any managed file holds the current entry, append it to the user file's list, creating the `permissions`/`sandbox` objects and lists as needed (a missing user file starts as `{}`). Non-string list items are skipped and kept. Stale entries in shared and managed files go in `unchanged`. A file appears in `changes` only when its `remove` or `add` is non-empty.
- `reformats`: `raw != serialize(json.loads(raw))`; `False` for a user file the plan creates.
- `plan_id`: `hashlib.sha256(json.dumps([shim, *pairs], separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()[:16]`, where `pairs` is, for every discovered file in order, `str(file.resolved)` followed by `hashlib.sha256(file.raw).hexdigest()` or `None`.
- `serialize`: `(json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8")`.

- [ ] **Step 1: Write the failing tests**

Fixtures and helpers in `tests/test_settings_update.py`:
- `layout(tmp_path)` returns `(root, home, managed)` = `tmp_path/"proj"`, `tmp_path/"home"`, `tmp_path/"managed"`, with `root/".claude"` and `home/".claude"` created.
- `SHIM = "/opt/new/agy-hp/0.7.0/bin/agy-hp"`, `OLD = "/opt/old/agy-hp/0.6.1/bin/agy-hp"`, `CLONE = "/src/cc/plugins/agy-hp/bin/agy-hp"`.
- `write(path, obj)` writes `json.dumps(obj, indent=2) + "\n"`; `plan_for(layout) = make_plan(discover(root, home=home, managed_root=managed, launch_dir=None), SHIM)`.

Tests and their assertions:

```python
@pytest.mark.parametrize("old", [OLD, CLONE])
def test_stale_user_entry_is_replaced_in_place(layout, old):
    # user file: allow = ["Read(x)", f"Bash({old}:*)", "Edit(y)"], excluded = [f"{old} *"]
    plan = plan_for(layout)
    [change] = plan.changes
    assert change.file.role == "user"
    assert change.new_data["permissions"]["allow"] == ["Read(x)", f"Bash({SHIM}:*)", "Edit(y)"]
    assert change.new_data["sandbox"]["excludedCommands"] == [f"{SHIM} *"]
    assert change.remove == [(ALLOW, f"Bash({old}:*)"), (EXCLUDED, f"{old} *")]
    assert change.add == [(ALLOW, f"Bash({SHIM}:*)"), (EXCLUDED, f"{SHIM} *")]

def test_two_stale_entries_leave_one_current(layout):
    # allow = [f"Bash({OLD}:*)", "Read(x)", f"Bash({CLONE}:*)"]
    assert new_allow == [f"Bash({SHIM}:*)", "Read(x)"]

def test_missing_entries_are_appended_creating_keys(layout):
    # user file {"model": "x"}
    assert change.new_data == {"model": "x", "permissions": {"allow": [f"Bash({SHIM}:*)"]},
                               "sandbox": {"excludedCommands": [f"{SHIM} *"]}}

def test_missing_user_file_is_planned_from_empty(layout):
    assert change.file.raw is None and change.reformats is False
    assert change.new_data == {"permissions": {"allow": [f"Bash({SHIM}:*)"]},
                               "sandbox": {"excludedCommands": [f"{SHIM} *"]}}

def test_missing_claude_dir_is_an_error(layout):
    # remove home/".claude"
    with pytest.raises(SettingsUpdateError) as exc:
        discover(...)
    assert str(home / ".claude") in exc.value.reason

def test_current_and_other_forms_are_untouched(layout):
    # allow = [f"Bash({SHIM}:*)", "Bash(/x/bin/agy-hp *)", "Bash(bin/agy-hp:*)"],
    # excluded = [f"{SHIM} *", "/x/bin/agy-hp-dev *"]
    assert plan.changes == [] and plan.unchanged == []

def test_stale_next_to_current_is_removed(layout):
    # allow = [f"Bash({SHIM}:*)", f"Bash({OLD}:*)"], excluded = [f"{SHIM} *"]
    assert new_allow == [f"Bash({SHIM}:*)"] and change.add == []

def test_local_stale_removed_and_current_goes_to_user(layout):
    # local: allow = [f"Bash({OLD}:*)", "Read(z)"]; user file {}
    assert [c.file.role for c in plan.changes] == ["user", "local"]
    assert plan.changes[1].new_data["permissions"]["allow"] == ["Read(z)"]

def test_shared_and_managed_stale_entries_are_reported(layout):
    # shared: allow [f"Bash({OLD}:*)"]; managed-settings.json: excluded [f"{OLD} *"]
    assert {(u["role"], u["key"]) for u in plan.unchanged} == {("shared", ALLOW), ("managed", EXCLUDED)}
    assert all(c.file.role in ("user", "local") for c in plan.changes)

def test_current_entries_in_managed_add_nothing(layout):
    # managed holds both current entries; user file {}
    assert plan.changes == []

def test_current_entries_only_in_shared_still_go_to_user(layout):
    assert plan.changes[0].file.role == "user" and len(plan.changes[0].add) == 2

@pytest.mark.parametrize("role", ["user", "local", "managed"])
@pytest.mark.parametrize("content", ["{", "[]", '{"permissions": []}', '{"sandbox": 1}',
                                     '{"permissions": {"allow": {}}}',
                                     '{"sandbox": {"excludedCommands": "x"}}'])
def test_malformed_files_are_errors(layout, role, content):
    with pytest.raises(SettingsUpdateError) as exc:
        discover(...)
    assert exc.value.reason.startswith(str(<that file's path>))

def test_malformed_shared_file_is_skipped(layout):
    # shared "{"; user file with stale entry
    assert plan.unchanged == [] and plan.changes[0].file.role == "user"

def test_home_as_project_root_plans_user_file_once(tmp_path):
    # root == home; home/.claude/settings.json with a stale entry
    files = discover(home, home=home, managed_root=None, launch_dir=None)
    assert [f.role for f in files].count("user") == 1
    assert "shared" not in [f.role for f in files if f.resolved == (home/".claude"/"settings.json").resolve()]

def test_local_symlink_to_shared_is_only_reported(layout):
    # root/.claude/settings.local.json -> settings.json holding one stale allow entry
    assert [(u["role"], u["key"]) for u in plan.unchanged] == [("shared", ALLOW)]
    assert all(c.file.role != "local" for c in plan.changes)

def test_local_symlink_to_user_is_planned_as_user(layout):
    assert [f.role for f in files if f.resolved == user_resolved] == ["user"]

def test_user_file_symlinked_into_project_is_the_user_file(layout):
    # home/.claude/settings.json -> root/.claude/settings.json (stale entry)
    assert plan.changes[0].file.role == "user"
    assert plan.changes[0].file.resolved == (root/".claude"/"settings.json").resolve()

def test_reformats_flag(layout):
    # 2-space file -> False; same content written with indent=4 -> True

def test_plan_id_changes_with_any_input(layout):
    # same files twice -> same id, 16 lowercase hex chars;
    # touching the shared file's bytes -> different id; a different shim -> different id
```

The spec names this test file `tests/test_settings.py`. It is `tests/test_settings_update.py` here so it matches the module name, because `tests/test_cli.py` already has a helper called `settings`.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_settings_update.py -q`
Expected: FAIL at collection with `ModuleNotFoundError: No module named 'agy_hp.settings_update'`

- [ ] **Step 3: Implement the module**

Write `settings_update.py` with the names and rules above and reST docstrings on every public name. Read files with `Path.read_bytes()`, mapping `FileNotFoundError` to missing and other `OSError` to malformed (`"<path>: cannot be read (<strerror>)"`).

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_settings_update.py -q`
Expected: all pass. Then `mypy` (configured in `pyproject.toml`): `mypy plugins/agy-hp/lib tests/test_settings_update.py` prints `Success`.

- [ ] **Step 5: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/settings_update.py tests/test_settings_update.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: plan agy-hp's Claude Code settings entries"
```

### Task 2: Applying the plan and the result object

**Risk tier:** high — writes the user's Claude Code settings files; durability and partial-failure reporting

**Depends on:** Task 1

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/settings_update.py`
- Test: `tests/test_settings_update.py`

**Interfaces:**
- Consumes: Task 1's `discover`, `make_plan`, `Plan`, `FileChange`, `SettingsFile`, `serialize`, `SettingsUpdateError`.
- Produces:
  - `SETTINGS_CHANGED_REASON = "the settings changed since the plan was shown"`
  - `class NotDurableError(Exception)` with attribute `cause: OSError`.
  - `write_file(target: Path, data: bytes, mode: int) -> None`: raises `OSError` when the rename did not happen (target unchanged, temp file removed), `NotDurableError` when the rename happened and the directory fsync failed.
  - `result_object(status: str, reason: Optional[str], shim: str, plan: Optional[Plan], written: Sequence[Path], applied: bool, exit_code: Optional[int] = None) -> dict[str, object]` with exactly the keys `status, exitCode, reason, shimPath, planId, applied, written, changes, unchanged`; `exitCode` is `exit_code` when given, else `contract.STATUS_EXIT[status]` (callers pass `exit_code` for statuses outside that table, such as `interrupted`); with `plan=None`, `planId` is `None` and `changes`/`unchanged` are `[]`; each change renders as `{"path": str(file.path), "role", "remove": [{"key", "entry"}], "add": [...], "reformats"}`; `written` as `[str(p) for p in written]`.
  - `run(project_root: Path, launch_dir: Optional[Path], *, home: Path, managed_root: Optional[Path], shim: str, apply_id: Optional[str]) -> dict[str, object]`: never raises `SettingsUpdateError` or `OSError`; returns the result object.

**Mirror:** `plugins/agy-hp/lib/agy_hp/config.py:182-230` (temp file with `O_EXCL | O_NOFOLLOW`, fsync, `replace`, temp cleanup in `finally`, directory fsync raising a not-durable error).

Rules `run` keeps (spec "Interface"):
- `SettingsUpdateError` from `discover` returns `result_object("error", exc.reason, shim, None, [], False)`.
- Without `apply_id`: `result_object("ok", None, shim, plan, [], False)`.
- With `apply_id != plan.plan_id`: status `error`, reason `SETTINGS_CHANGED_REASON`, the plan just computed, nothing written.
- With a matching id, for each change in order: read `change.file.resolved` again; if its bytes (or absence) differ from `change.file.raw`, stop with `SETTINGS_CHANGED_REASON`. Otherwise call `write_file(change.file.resolved, serialize(change.new_data), mode)`, where `mode` is the existing file's `st_mode & 0o7777`, or `0o600` for a new file. Append the resolved path to `written` after each completed rename.
- An `OSError` from `write_file` stops with reason `f"cannot write {target}: {exc}"`. A `NotDurableError` appends the target to `written` and stops with reason `f"{target} was written but may not survive a crash: {exc.cause}"`.
- Every stop after the plan was made returns a fresh plan from `discover` + `make_plan` on the files as they now are (`plan=None` if that raises), the `written` list, and `applied=False`.
- Success returns status `ok`, the plan that was applied, `written`, and `applied=True` (including an empty plan, with `written == []`).

- [ ] **Step 1: Write the failing tests**

```python
def test_apply_writes_and_reports(layout):
    # stale user file and stale local file
    first = run(root, None, home=home, managed_root=managed, shim=SHIM, apply_id=None)
    out = run(..., apply_id=first["planId"])
    assert (out["status"], out["exitCode"], out["applied"]) == ("ok", 0, True)
    assert out["written"] == [str(user.resolve()), str(local.resolve())]
    again = run(..., apply_id=None)
    assert again["changes"] == []
    assert run(..., apply_id=again["planId"])["applied"] is True

def test_apply_leaves_unrelated_content_byte_identical(layout):
    # user file (2-space) with {"hooks": {"x": "echo é"}, allow [stale]}
    # after apply: bytes == before.replace(OLD, SHIM) in UTF-8

def test_non_string_items_are_kept(layout):
    # allow [None, 3, f"Bash({OLD}:*)"] -> [None, 3, f"Bash({SHIM}:*)"]

def test_stale_plan_id_writes_nothing(layout):
    first = run(...); edit the user file (add "Read(q)"); out = run(..., apply_id=first["planId"])
    assert (out["status"], out["reason"], out["written"]) == ("error", SETTINGS_CHANGED_REASON, [])
    assert out["planId"] != first["planId"] and out["changes"]
    # user file still holds the stale entry

def test_change_between_files_stops_after_first(layout, monkeypatch):
    # stale user + stale local; wrap write_file so after the first call it rewrites the local file
    assert out["status"] == "error" and out["reason"] == SETTINGS_CHANGED_REASON
    assert out["written"] == [str(user.resolve())] and out["applied"] is False
    assert out["planId"] == run(..., apply_id=None)["planId"]

def test_write_failure_on_second_file(layout, monkeypatch):
    # wrap write_file to raise PermissionError on the second call
    assert out["written"] == [str(user.resolve())] and out["applied"] is False
    assert out["reason"].startswith(f"cannot write {local.resolve()}")
    # local file bytes unchanged

def test_not_durable_is_reported_as_written(layout, monkeypatch):
    # make write_file's directory fsync fail (monkeypatch os.fsync to raise on a directory fd)
    assert out["status"] == "error" and out["written"] == [str(user.resolve())]
    assert "may not survive a crash" in out["reason"] and out["applied"] is False

def test_apply_keeps_mode_and_symlink(layout):
    # user file at mode 0o644 reached through home/.claude/settings.json -> tmp/dotfiles/settings.json
    assert link.is_symlink() and stat.S_IMODE(target.stat().st_mode) == 0o644
    assert out["written"] == [str(target.resolve())]

def test_new_user_file_is_created_0600(layout):
    assert stat.S_IMODE(user.stat().st_mode) == 0o600

def test_refresh_failure_after_partial_write(layout, monkeypatch):
    # stale user + stale local; wrap write_file so after its first call it writes "{" into the local file
    assert (out["status"], out["reason"]) == ("error", SETTINGS_CHANGED_REASON)
    assert out["written"] == [str(user.resolve())] and out["applied"] is False
    assert out["planId"] is None and out["changes"] == [] and out["unchanged"] == []

def test_malformed_gives_error_object(layout):
    # user file "{"
    out = run(..., apply_id=None)
    assert set(out) == RESULT_KEYS and out["planId"] is None and out["changes"] == []
    assert (out["status"], out["exitCode"]) == ("error", 5)

def test_unchanged_files_stay_byte_identical(layout):
    # stale shared + stale managed + stale user; apply
    # shared and managed bytes equal what was written before
```

`RESULT_KEYS = {"status", "exitCode", "reason", "shimPath", "planId", "applied", "written", "changes", "unchanged"}`, defined in the test module.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_settings_update.py -q`
Expected: the new tests FAIL with `ImportError` for `run`.

- [ ] **Step 3: Implement `write_file`, `result_object` and `run`**

`write_file`: temp file `target.parent / f".{target.name}.{secrets.token_hex(4)}.tmp"` opened with `O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW` at `0o600`, then `os.fchmod(fd, mode)`, write, `fsync`, `os.replace(tmp, target)`, temp removed in `finally` when the rename did not happen, then directory fsync.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_settings_update.py -q`, then `mypy plugins/agy-hp/lib tests/test_settings_update.py`
Expected: all pass; mypy prints `Success`.

- [ ] **Step 5: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/settings_update.py tests/test_settings_update.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: apply the settings plan with per-file atomic writes"
```

### Task 3: The `agy-hp settings` subcommand

**Risk tier:** high — exposes the writer of Claude Code permission and sandbox settings through the CLI, with signal handling

**Depends on:** Task 2

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/cli.py` (`_ALWAYS_JSON` at line 82, parser near lines 102-105, new `_settings` beside `_config` at 262, `_emit_any` at 290, dispatch at 1059)
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `settings_update.run`, `settings_update.result_object`, `cli._project()`, `locate.shim_path()`, `claude_rules.default_managed_root()`.
- Produces: `agy-hp settings [--apply PLAN_ID] [--format text|json]`, printing one line of Task 2's result object.

**Mirror:** `plugins/agy-hp/lib/agy_hp/cli.py:262-287` (`_config`) for the signal hold and the single print; `tests/test_cli_config.py:39-52` for the in-process test helper.

Rules:
- Add `"settings"` to `_ALWAYS_JSON`. Parser: `add_parser("settings", allow_abbrev=False, add_help=False)` with `--apply` (one value, metavar `PLAN_ID`) and `--format` (accepted, ignored).
- `_settings(args) -> int`: `project = _project()`; call `settings_update.run(project.root, project.launch_dir if project.launch_dir != project.root else None, home=Path.home(), managed_root=claude_rules.default_managed_root(), shim=str(locate.shim_path()), apply_id=args.apply)` with SIGINT and SIGTERM held (`signal.pthread_sigmask`) from before the call until the line is printed with `_print_final`; return the object's `exitCode`.
- `_emit_any`: for `command == "settings"`, print `settings_update.result_object(result.status, result.reason, str(locate.shim_path()), None, [], False, exit_code=result.exit_code)` and return `result.exit_code`. This path also serves an interrupted run (`contract.Result("interrupted")`, whose exit code is 130 or 143 and whose status is not in `STATUS_EXIT`).

- [ ] **Step 1: Write the failing tests**

In `tests/test_cli.py` (the module already has a `settings(project, data)` helper). Add `claude_rules`, `contract` and `settings_update` to the existing `from agy_hp import (...)` block at `tests/test_cli.py:15-30`; the tests below use all three:

```python
SETTINGS_KEYS = {"status", "exitCode", "reason", "shimPath", "planId", "applied",
                 "written", "changes", "unchanged"}

def main_settings(capsys, *args) -> tuple[int, dict[str, object]]:
    # as tests/test_cli_config.py:39-52, with cli.main(["settings", *args]) and SETTINGS_KEYS

@pytest.mark.usefixtures("project")
def test_settings_plans_and_applies(capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(claude_rules, "MANAGED_ROOTS", {sys.platform: tmp_path / "managed"})
    # HOME is isolated by conftest; create Path.home()/".claude"
    code, out = main_settings(capsys)
    assert (code, out["status"], out["shimPath"]) == (0, "ok", str(SHIM.resolve()))
    assert len(out["changes"]) == 1 and out["changes"][0]["role"] == "user"
    code, out = main_settings(capsys, "--apply", out["planId"])
    assert (code, out["applied"]) == (0, True)
    data = json.loads((Path.home() / ".claude" / "settings.json").read_text())
    assert data["permissions"]["allow"] == [f"Bash({SHIM.resolve()}:*)"]

@pytest.mark.parametrize("args", [["--apply"], ["--help"], ["-h"], ["--bogus"]])
def test_settings_usage_errors_keep_the_shape(args):
    proc = run("settings", *args)
    [line] = proc.stdout.splitlines()
    out = json.loads(line)
    assert set(out) == SETTINGS_KEYS and out["status"] == "usage-error" and proc.returncode == 2

def test_settings_interrupted_result_keeps_the_shape(capsys):
    code = cli._emit_any("settings", contract.Result("interrupted", signal_received=15), True)
    out = json.loads(capsys.readouterr().out)
    assert set(out) == SETTINGS_KEYS
    assert (code, out["status"], out["exitCode"]) == (143, "interrupted", 143)

def test_settings_subprocess_prints_one_line():
    proc = run("settings", "--format", "text")
    [line] = proc.stdout.splitlines()
    out = json.loads(line)
    assert set(out) == SETTINGS_KEYS and out["exitCode"] == proc.returncode

def test_settings_interrupt_is_held_until_the_line_is_printed(capsys, monkeypatch, tmp_path):
    # stale entries in the user file and in the project's settings.local.json;
    # wrap settings_update.write_file so its first call does os.kill(os.getpid(), signal.SIGINT)
    # and then calls the real write_file
    code, out = main_settings(capsys, "--apply", plan_id)
    assert (code, out["status"], out["applied"]) == (0, "ok", True)
    assert out["written"] == [str(user.resolve()), str(local.resolve())]
```

This follows `tests/test_cli_config.py:150-166`: the signal arrives while `_settings` holds it, so every write completes, and `_print_final` discards the signal when it restores the mask.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_cli.py -q -k settings`
Expected: FAIL; the parser rejects `settings` with a usage error lacking the settings keys.

- [ ] **Step 3: Wire the subcommand as described above**

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_cli.py tests/test_cli_config.py -q`, then `mypy plugins/agy-hp/lib tests/test_cli.py`
Expected: all pass; `Success`.

- [ ] **Step 5: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/cli.py tests/test_cli.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: add the agy-hp settings subcommand"
```

### Task 4: Setup offers the settings update

**Risk tier:** high — command text that holds the consent step before agy-hp rewrites Claude Code permission and sandbox settings

**Depends on:** Task 3

**Files:**
- Modify: `plugins/agy-hp/commands/setup.md`
- Test: `tests/test_commands.py:43-48, 183-200, 219-223`

**Interfaces:**
- Consumes: the interface fixed in the spec: `agy-hp settings` and `agy-hp settings --apply <planId>` with the keys `status, reason, shimPath, planId, applied, written, changes, unchanged`, `changes[].path/role/remove/add/reformats`, and the reason `the settings changed since the plan was shown`.
- Produces: setup.md steps 1 to 8.

Content (spec "Setup"):
- Step 1 keeps the preflight report (`status`, `reason`, `agyPath`, `agyVersion`, `source`, `commands`) and drops the entries list and the "re-added whenever that path changes" paragraph. Its routing line points at step 3 (validate) and step 5 (config).
- New step 2 runs `"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" settings` and handles three cases. On `status` `error`: show `reason`, print both entries with `<shimPath>` filled in from `shimPath`, and go on. If `changes` is empty: say the entries are current, ask no question, and show `unchanged` as entries only the user or an administrator can remove. Otherwise: show each file's removed and added entries, note each file whose `reformats` is true, show `unchanged`, and ask one single-select question with `Update settings` and `Leave settings`, where a dismissed question counts as `Leave settings` and `Leave settings` prints both entries. On `Update settings`, run `"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" settings --apply <planId>` and report the files in `written`. If the reason is the settings-changed reason and `planId` is not null, show the new `changes` and ask once more with the new `planId`. A null `planId` (the files could not be planned again), a second such failure, or any other `error` shows `reason`, reports the files in `written`, and prints both entries; setup then asks nothing more about settings and runs no further `--apply`.
- `test_setup_guards_the_settings_apply` below pins these exact phrases in step 2: "If `changes` is empty", "single-select", "On `Update settings`, run", "A dismissed question counts as `Leave settings`", "and `planId` is not null", "ask once more", "asks nothing more about settings and runs no further `--apply`". Use them verbatim, in that order where the test checks order.
- After a successful apply, tell the user that if an agy-hp call still asks for permission, they should restart Claude Code. (Spec assumption: Claude Code reloads settings on change; validated in Task 6.)
- Old steps 2 to 7 become 3 to 8 with every cross-reference renumbered. The intro line names the new step numbers (`Steps 3 and 4 run only when step 1 calls for them, and step 3 makes at most two validate calls`) and says step 2 makes at most two `--apply` calls.
- The closing paragraph keeps "Do not edit any settings file yourself." and adds that only `agy-hp settings --apply` changes one, after the user agreed.

- [ ] **Step 1: Update the tests**

```python
def test_setup_prints_both_entries():  # keep the existing four assertions, drop none

def test_setup_reads_asks_and_writes_triggers_in_order():
    preflight = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" preflight')
    plan = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" settings\n')
    apply = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" settings --apply <planId>')
    validate = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" validate')
    read = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" config\n')
    mode = body.index("single-select", read)
    ask = body.index("multi-select")
    write = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" config --triggers')
    assert preflight < plan < apply < validate < read < mode < ask < write
    # keep the remaining existing assertions unchanged

def test_setup_offers_the_settings_update():
    body = _body("setup")
    for word in ("`Update settings`", "`Leave settings`", "`changes`", "`unchanged`",
                 "`reformats`", "`written`", "`planId`"):
        assert word in body
    assert "the settings changed since the plan was shown" in body
    assert "once more" in body
    assert "restart Claude Code" in body
    closing = body.rstrip().rsplit("\n\n", 1)[-1]
    assert "Do not edit any settings file yourself" in closing
    assert "agy-hp settings --apply" in closing

def test_setup_guards_the_settings_apply():
    body = _body("setup")
    step2 = body[body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" settings\n'):
                 body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" validate')]
    # no question when nothing changes; the question comes before any apply
    assert step2.index("If `changes` is empty") < step2.index("single-select")
    assert step2.index("single-select") < step2.index("On `Update settings`, run")
    assert step2.index("On `Update settings`, run") < step2.index("settings --apply <planId>")
    assert "A dismissed question counts as `Leave settings`" in step2
    # one retry, only with a new plan id; every other failure ends the settings step
    assert "and `planId` is not null" in step2
    assert "ask once more" in step2
    assert "asks nothing more about settings and runs no further `--apply`" in step2

def test_setup_offers_ad_hoc_use_only():
    assert "If they choose `Ad hoc only`, skip step 7 and write `--triggers none`" in body

def test_setup_names_the_renumbered_steps():
    assert "Steps 3 and 4 run only when step 1 calls for them" in body
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_commands.py -q`
Expected: FAIL on the new assertions (no `settings` call in setup.md yet).

- [ ] **Step 3: Rewrite `plugins/agy-hp/commands/setup.md` as described above**

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_commands.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add plugins/agy-hp/commands/setup.md tests/test_commands.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: setup offers to update agy-hp's settings entries"
```

### Task 5: README

**Risk tier:** low — documentation only

**Depends on:** none

**Files:**
- Modify: `README.md` (sections "Update" near line 90, "Set up" near lines 102-154, the troubleshooting table near line 388)

Content (spec "Docs"):
- "Update": after the two `claude plugin` commands, restart Claude Code and run `/agy-hp:setup`, which shows the stale entries it found and offers to replace them; Claude Code removes old plugin version directories itself.
- "Set up": the second thing setup does becomes offering to add or update the two entries, showing the change and asking first; keep the JSON block as what the entries look like. Replace "agy-hp never edits Claude Code settings." with the rule in plain words: agy-hp changes only these two entries, only in `~/.claude/settings.json` and the project's `.claude/settings.local.json`, and only after you agree; a project's shared `.claude/settings.json` and managed settings are never changed, and their stale entries are listed for you to remove. Keep the paragraph about why the sandbox exclusion is needed. Drop "re-add the entries when an update changes it".
- Troubleshooting row for permission prompts: re-run `/agy-hp:setup` and choose to update the settings.

- [ ] **Step 1: Edit the README as above**
- [ ] **Step 2: Check no stale wording remains**

Run: `grep -n "never edits Claude Code settings\|re-add the entries" README.md`
Expected: no output.

- [ ] **Step 3: Commit**

```bash
git add README.md
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "docs: describe setup's settings update in the README"
```

### Task 6: Verification, acceptance and release

**Risk tier:** standard — release bump and the check of the spec's one assumption

**Depends on:** Task 3, Task 4, Task 5

**Files:**
- Modify (through vrzn only): `pyproject.toml`, `plugins/agy-hp/.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `README.md`

- [ ] **Step 1: Full checks**

Run each, from the repository root:
- `.venv/bin/python -m pytest -q` (expected: all pass; live tests skip as usual)
- `mypy` (expected: `Success`)
- `ruff check .` and `ruff format --check .` (expected: no findings, no files to reformat)

- [ ] **Step 2: Manual acceptance 1 on a copy of real settings**

Copy `~/.claude/settings.json` to `$TMPDIR/acc/home/.claude/settings.json`. In the copy, replace the current shim path in both agy-hp entries with `/opt/old/agy-hp/0.6.1/bin/agy-hp`, and keep that edited file as `$TMPDIR/acc/before.json`. Then run, from the repository root (`$TMPDIR/acc` is outside any git repository, so `CLAUDE_PROJECT_DIR` pointing there brings in no project files): `HOME=$TMPDIR/acc/home CLAUDE_PROJECT_DIR=$TMPDIR/acc plugins/agy-hp/bin/agy-hp settings`.
Expected: one change for the user file, with one remove and one add per key and `reformats` false. Run the same with `--apply <planId>`. Then compare without printing the file contents, because they are private: a short `python3 -c` script that reads `before.json` and the new file, prints the number of differing lines and whether every differing line in the old file contains `/opt/old/agy-hp/0.6.1/bin/agy-hp` and every one in the new file contains the current shim path. Expected: `2 True True`. Delete `$TMPDIR/acc` afterwards; it holds a copy of private settings.

- [ ] **Step 3: Bump and commit**

Run: `vrzn bump minor -y`, then `vrzn get`.
Expected: 0.7.0 in every location, including `Version 0.7.0. macOS` in the README.

```bash
git add pyproject.toml plugins/agy-hp/.claude-plugin/plugin.json .claude-plugin/marketplace.json README.md
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "chore: bump version to 0.7.0"
```

- [ ] **Step 4: Hand manual acceptance 2 to the user**

Manual acceptance 2 (after a plugin update, `/agy-hp:setup` applies the plan and a later agy-hp call in the same session runs without a permission prompt) needs a plugin update and a live Claude Code session. Report it as pending, with the steps, rather than as run.
