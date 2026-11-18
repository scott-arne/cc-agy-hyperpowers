# agy-hp follow-ups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use hyperpowers:subagent-driven-development (recommended) or hyperpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. A correction added during execution that alters one of the spec's decisions names it: `Correction (<date>), decision <N> (<title>):`.

**Spec:** `docs/hyperpowers/specs/2026-11-18-agy-hp-followups-design.md`

**Goal:** Let an agy patch release be validated without an agy-hp release, run the stuck diagnosis as a background job, and land the plain fixes left over from acceptance.

**Architecture:** Tasks 1 and 2 implement the spec: `probes.inventory_outcome` borrows the newest pinned table for a newer patch release in the same series, and `session_context` gets the background stuck procedure plus a matching exception in the common failure rule. Tasks 3 to 6 are plain fixes with no design change: one private index copy for both review modes, a streamed index copy, JSON-only `--help`, and a plugin `author`. A release and manual acceptance follow the tasks, run by the controller.

**Tech Stack:** Python 3.9+ standard library at runtime; pytest, ruff, mypy for development.

## Global Constraints

- Read-only with no commands; Python 3.9+ standard library only at runtime behind the `bin/agy-hp` shim.
- Dev tooling: pytest, Hypothesis, ruff with `ruff format`, `mypy --strict` over `lib/` and `tests/`, shellcheck.
- reST docstrings; no secrets in the repository; never `--dangerously-skip-permissions` or caller-supplied agy flags.
- agy-hp never edits Claude Code settings files.
- Before each commit: `git diff --cached | python3 ~/.claude/scripts/realval-scan.py` must print `hits: 0`.
- Commit messages carry no Co-Authored-By or other attribution lines.
- Run tests with `.venv/bin/pytest` from the repository root, outside Claude's Bash sandbox (inside it `ps` is blocked and process tests fail). Type-check with `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp tests`.
- Change versions only with vrzn; no task changes a version.
- **Merge-expected files:** `docs/hyperpowers/specs/2026-11-12-agy-hp-design.md`

## Grounding

- Naming and module layout: `plugins/agy-hp/lib/agy_hp/probes.py:245-279`, `inventory_outcome` returns `ProbeOutcome(name, passed, note)` with a one-line note.
- Error handling in the review diff: `plugins/agy-hp/lib/agy_hp/gitdiff.py:321-352`, failures raise `DiffError(_ERROR, msg)` with a reason naming the path.
- Private file creation: `plugins/agy-hp/lib/agy_hp/fsafe.py:56-65`, `os.open(path, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, 0o600)`.
- Session text: `plugins/agy-hp/lib/agy_hp/session_context.py:20-101`, rules and procedures as implicitly concatenated strings with a `{shim}` placeholder replaced by `str.replace`.
- CLI parser: `plugins/agy-hp/lib/agy_hp/cli.py:80-142`, `_Parser.error` raises `UsageError`, which `_dispatch` turns into a `usage-error` JSON line for `_ALWAYS_JSON` commands.
- Inventory test shape: `tests/test_probes_oracle.py:183-216`, a `census(...)` helper and direct `probes.inventory_outcome` calls.
- validate test shape: `tests/test_validated_records.py:132-195`, `fake_agy` fixture, `FAKE_AGY_VERSION`, `run_blocking` monkeypatched to return `(PASSING, census)`.
- Preflight test shape: `tests/test_preflight.py:12-19`, `locate.preflight()` against the fake agy.
- Git race test shape: `tests/test_gitdiff.py:249-262` (`_after_call` helper) and `tests/test_gitdiff.py:430-445` (a denied file staged after the scans).
- Session-context test shape: `tests/test_session_context.py:29-77`, `build_context` with a fake shim path `/x/agy-hp`.
- CLI subprocess test shape: `tests/test_cli.py:55-61` (`run`, `run_json`) and `tests/test_cli.py:1119-1124` (`ask --help` stays text).
- Plugin manifest: `.claude-plugin/marketplace.json:3`, `"owner": { "name": "Scott Arne Johnson" }`.

---

### Task 1: Patch releases borrow the newest pinned tool inventory

**Risk tier:** high — changes the validation gate that decides which agy binaries get a validated record.

**Depends on:** none

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/probes.py:245-279`
- Modify: `docs/hyperpowers/specs/2026-11-12-agy-hp-design.md` (the "Tool inventory" paragraph and the "Caches and version gating" testing item)
- Test: `tests/test_probes_oracle.py`, `tests/test_validated_records.py`

**Interfaces:**
- Consumes: `locate.TOOL_INVENTORY: dict[str, dict[str, str]]`, `locate.parse_version(version: str) -> tuple[int, ...]`, `locate.MODEL_FACING_TOOLS`.
- Produces: `probes.inventory_outcome(version: str, census: Census) -> ProbeOutcome` (signature unchanged; new borrowing behaviour and the new notes below). New private helper `probes._inventory_source(version: str) -> tuple[Optional[str], str]`.

**Mirror:** `tests/test_probes_oracle.py:183-216` for the test shape; `plugins/agy-hp/lib/agy_hp/probes.py:245-279` for the outcome shape.

- [ ] **Step 1: Write the failing inventory tests**

Add to `tests/test_probes_oracle.py`, after `test_census_merge` (the `census` helper above it is reused):

```python
# Computed from the pinned table so the tests keep working when a new
# version is pinned.
NEWEST = max(locate.TOOL_INVENTORY, key=locate.parse_version)
_MAJOR, _MINOR, _PATCH = locate.parse_version(NEWEST)
NEXT_PATCH = f"{_MAJOR}.{_MINOR}.{_PATCH + 1}"
NEWEST_NAMES = frozenset(locate.TOOL_INVENTORY[NEWEST])


def test_patch_release_borrows_the_newest_pinned_inventory() -> None:
    runs = census(NEWEST_NAMES, NEWEST_NAMES, seen=frozenset({"read_file", "run_command"}))
    out = probes.inventory_outcome(NEXT_PATCH, runs)
    assert (out.passed, out.note) == (True, f"matches the pinned inventory of agy {NEWEST}")


@pytest.mark.parametrize(
    ("runs", "word"),
    [
        (census(NEWEST_NAMES | {"new_tool"}), "added: new_tool"),
        (census(NEWEST_NAMES - {"run_command"}), "removed: run_command"),
        (census(NEWEST_NAMES, seen=frozenset({"mystery"})), "unknown tool_name: mystery"),
    ],
)
def test_borrowed_inventory_still_needs_an_exact_match(runs: probes.Census, word: str) -> None:
    out = probes.inventory_outcome(NEXT_PATCH, runs)
    assert not out.passed
    assert out.note.startswith("tool inventory changed; ")
    assert word in out.note


@pytest.mark.parametrize(
    "version", [f"{_MAJOR}.{_MINOR + 1}.0", f"{_MAJOR + 1}.0.0"]
)
def test_a_new_minor_or_major_version_cannot_borrow(version: str) -> None:
    out = probes.inventory_outcome(version, census(NEWEST_NAMES))
    assert not out.passed
    assert out.note == (
        f"agy {version} has no pinned tool inventory and is outside the "
        f"{_MAJOR}.{_MINOR} series of agy {NEWEST}, the newest pinned version"
    )


def test_an_older_unpinned_version_cannot_borrow() -> None:
    out = probes.inventory_outcome("1.5.7", census(NEWEST_NAMES))
    assert (out.passed, out.note) == (False, "no pinned tool inventory for agy 1.5.7")


def test_a_pinned_version_reports_passed() -> None:
    assert probes.inventory_outcome(NEWEST, census(NEWEST_NAMES)).note == "passed"
```

- [ ] **Step 2: Write the failing validate test and update the no-table test**

In `tests/test_validated_records.py`, add after `test_validate_binary_inventory_mismatch_records_nothing`:

```python
def test_validate_binary_borrows_for_a_patch_release(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    newest = max(locate.TOOL_INVENTORY, key=locate.parse_version)
    major, minor, patch = locate.parse_version(newest)
    version = f"{major}.{minor}.{patch + 1}"
    names = frozenset(locate.TOOL_INVENTORY[newest])
    monkeypatch.setenv("FAKE_AGY_VERSION", version)
    census = probes.Census((names, names), frozenset({"read_file"}))
    monkeypatch.setattr(probes, "run_blocking", lambda _agy, **_kw: (PASSING, census))
    out = probes.validate_binary()
    assert out["status"] == "ok"
    assert out["probes"][-1] == {  # type: ignore[index]
        "name": "tool-inventory",
        "passed": True,
        "note": f"matches the pinned inventory of agy {newest}",
    }
    assert locate.is_supported(locate.fingerprint(str(fake_agy), version))
    assert locate.preflight()["status"] == "ok"
```

Then change `test_validate_binary_without_pinned_inventory_fails` to use version `1.5.7` (older than every pinned version, so it still has no table to borrow): replace both `"1.6.0"` strings in that test with `"1.5.7"` and its expected note with `"no pinned tool inventory for agy 1.5.7"`.

- [ ] **Step 3: Run the tests to verify they fail**

Run: `.venv/bin/pytest -q tests/test_probes_oracle.py tests/test_validated_records.py`
Expected: FAIL in `test_patch_release_borrows_the_newest_pinned_inventory`, `test_borrowed_inventory_still_needs_an_exact_match` (note is "no pinned tool inventory ..."), `test_a_new_minor_or_major_version_cannot_borrow` and `test_validate_binary_borrows_for_a_patch_release`. The older-version, pinned-version and updated no-table tests pass already.

- [ ] **Step 4: Implement the borrowing rule**

In `plugins/agy-hp/lib/agy_hp/probes.py`, add above `inventory_outcome`:

```python
def _inventory_source(version: str) -> tuple[Optional[str], str]:
    """Pick the pinned version whose tool table ``version`` is checked against.

    A version with its own table uses it. A version without one borrows the
    table of the newest pinned version only when it is a newer release in the
    same major.minor series (spec 2026-11-18 "Patch releases borrow the newest
    pinned tool inventory"); the blocking probes still run on the binary.

    :param version: agy version under validation.
    :returns: The pinned version to compare against and an empty note, or
        ``None`` and the reason no table applies.
    """
    if version in locate.TOOL_INVENTORY:
        return version, ""
    newest = max(locate.TOOL_INVENTORY, key=locate.parse_version)
    mine, top = locate.parse_version(version), locate.parse_version(newest)
    if mine <= top:
        return None, f"no pinned tool inventory for agy {version}"
    if mine[:2] != top[:2]:
        series = ".".join(str(n) for n in top[:2])
        return None, (
            f"agy {version} has no pinned tool inventory and is outside the "
            f"{series} series of agy {newest}, the newest pinned version"
        )
    return newest, ""
```

Then change `inventory_outcome`: replace

```python
    name = "tool-inventory"
    pinned = locate.TOOL_INVENTORY.get(version)
    if pinned is None:
        return ProbeOutcome(name, False, f"no pinned tool inventory for agy {version}")
```

with

```python
    name = "tool-inventory"
    source, problem = _inventory_source(version)
    if source is None:
        return ProbeOutcome(name, False, problem)
    pinned = locate.TOOL_INVENTORY[source]
```

and replace its final `return ProbeOutcome(name, True, "passed")` with

```python
    note = "passed" if source == version else f"matches the pinned inventory of agy {source}"
    return ProbeOutcome(name, True, note)
```

Add to its docstring, after the sentence ending "so any difference fails.": "A version without its own table is compared against the table chosen by :func:`_inventory_source`." Make sure `Optional` is imported from `typing` in `probes.py` (add it to the existing `typing` import if missing).

- [ ] **Step 5: Run the tests to verify they pass**

Run: `.venv/bin/pytest -q tests/test_probes_oracle.py tests/test_validated_records.py tests/test_preflight.py`
Expected: all pass.

- [ ] **Step 6: Update the v1 spec**

In `docs/hyperpowers/specs/2026-11-12-agy-hp-design.md`, "Tool inventory" paragraph: replace the sentence `A version with no pinned table cannot be validated.` with:

```markdown
A version with no pinned table cannot be validated, except a newer
release in the same major.minor series as the newest pinned version,
which is compared against that version's table
(`docs/hyperpowers/specs/2026-11-18-agy-hp-followups-design.md`).
```

In the "Caches and version gating" testing item, replace `a version without a pinned table cannot be validated;` with:

```markdown
a version without a pinned table cannot be validated unless it is a
newer release in the newest pinned version's major.minor series, which
borrows that table, and a borrowed table still needs an exact match;
```

- [ ] **Step 7: Run ruff, mypy and the full suite**

Run: `ruff check plugins/agy-hp/lib/agy_hp/probes.py tests/test_probes_oracle.py tests/test_validated_records.py`, `ruff format --check plugins/agy-hp/lib/agy_hp/probes.py tests/test_probes_oracle.py tests/test_validated_records.py`, then `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp tests`, then `.venv/bin/pytest -q tests` (outside the sandbox).
Expected: clean (run `ruff format` on any file the check names, then rerun), clean, all pass.

- [ ] **Step 8: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/probes.py tests/test_probes_oracle.py tests/test_validated_records.py docs/hyperpowers/specs/2026-11-12-agy-hp-design.md
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: let a patch release of agy borrow the newest pinned tool inventory"
```

---

### Task 2: The stuck diagnosis runs as a background job

**Risk tier:** standard — behaviour-shaping session text read by Claude in every session with triggers on.

**Depends on:** none

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/session_context.py:18-101`
- Modify: `docs/hyperpowers/specs/2026-11-16-agy-hp-triggers-design.md` (the failure rule under "Common rules" and the `stuck` item under "Trigger procedures")
- Test: `tests/test_session_context.py`

**Interfaces:**
- Consumes: `runner.WATCHDOG_GRACE_S: int` (30), `runner.DEFAULT_TIMEOUT_S: int` (540).
- Produces: `session_context.STUCK_TIMEOUT_S: int = 990`, `session_context.WAIT_TIMEOUT_S: int = 540`; `COMMON` and `PROCEDURES["stuck"]` with the text below.

**Mirror:** `tests/test_session_context.py:53-77` for the test shape.

- [ ] **Step 1: Write the failing tests**

In `tests/test_session_context.py` (`runner` is already imported), add after `test_an_oversized_review_skips_only_that_moment`:

```python
# The common rules verbatim, so an accidental edit fails a test.
EXPECTED_COMMON = (
    "agy-hp triggers: the user turned the agy-hp triggers below on in the agy-hp config, "
    "usually through /agy-hp:setup. agy (Antigravity) runs read-only.",
    "",
    "Rules for every trigger below:",
    "- Make each shim call as one Bash call to {shim}, with dangerouslyDisableSandbox: true, "
    "no cd, no environment prefix, no chaining, and a Bash tool timeout of 600000 ms.",
    "- agy's findings are advice. Check each one against the code or the draft before acting "
    "on it. Afterwards, tell the user in a line or two which findings you acted on and which "
    "you rejected, and why.",
    "- When a call fails (any status other than ok, denied or started), mention it to the "
    "user once, do not retry, and leave that trigger off for the rest of the session. Two "
    "exceptions: a review with status usage-error because the change is too large (its "
    "reason mentions the prompt cap or the 100 KiB limit) skips only that moment; tell the "
    "user the change was too large for an agy review and keep the trigger on. And the first "
    "wait of a stuck diagnosis that reports running is not a failure; the stuck procedure "
    "says what follows.",
    "- When the user says to skip agy, skip it for that moment; when they say to stop using "
    "agy, stop for the rest of the session.",
    "- Never run a trigger twice on unchanged code or an unchanged draft.",
    "- The three rules above depend on what happened earlier in the session, which a "
    "compaction summary can drop. When it is unclear whether the user stopped agy, a trigger "
    "failed, or a review already covered the current code, skip the run.",
    "- When a result's text is null, read the answer from the file named by resultPath with "
    "the Read tool.",
)


def test_common_rules_are_exact() -> None:
    assert session_context.COMMON == "\n".join(EXPECTED_COMMON)


def test_stuck_runs_in_the_background_with_two_waits() -> None:
    text = session_context.build_context({**ALL_OFF, "stuck": True}, "/x/agy-hp")
    assert text is not None
    stuck = text[text.index("Trigger stuck:") :]
    steps = [
        "/x/agy-hp ask --background --timeout 990 -- '<prompt>'",
        "/x/agy-hp wait --timeout 540 <jobId>",
        "The first wait reporting status running is not a failed call: wait once more the "
        "same way.",
        "If the second wait also reports running, run `/x/agy-hp cancel <jobId>` and treat "
        "it as a failed call.",
        "/x/agy-hp result <jobId>",
    ]
    positions = [stuck.index(step) for step in steps]
    assert positions == sorted(positions)
    assert "/x/agy-hp ask -- '<prompt>'" not in text


def test_stuck_budget_fits_two_waits() -> None:
    # The agy phase ends within the timeout plus the watchdog grace; 60 s of
    # the two waits stay for the worker's preparation and publication.
    budget = session_context.STUCK_TIMEOUT_S + runner.WATCHDOG_GRACE_S + 60
    assert budget <= 2 * session_context.WAIT_TIMEOUT_S
    assert session_context.WAIT_TIMEOUT_S <= runner.DEFAULT_TIMEOUT_S
```

In `test_procedures_name_their_commands`, replace the entry `"/x/agy-hp ask -- '<prompt>'",` with `"/x/agy-hp ask --background --timeout 990 -- '<prompt>'",`.

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest -q tests/test_session_context.py`
Expected: FAIL in `test_common_rules_are_exact`, `test_stuck_runs_in_the_background_with_two_waits`, `test_stuck_budget_fits_two_waits` (AttributeError: no `STUCK_TIMEOUT_S`) and `test_procedures_name_their_commands`.

- [ ] **Step 3: Implement the session text**

In `plugins/agy-hp/lib/agy_hp/session_context.py`, add after the imports:

```python
# The stuck diagnosis runs as a background job. Its agy phase ends within
# STUCK_TIMEOUT_S plus the wrapper's 30 s watchdog grace, leaving 60 s of two
# waits for the worker's preparation and result publication; each wait stays
# within the 600 s Bash cap (spec 2026-11-18 "The stuck diagnosis runs as a
# background job").
STUCK_TIMEOUT_S = 990
WAIT_TIMEOUT_S = 540
```

Replace the failure-rule entry of `_COMMON_LINES` with:

```python
    (
        "- When a call fails (any status other than ok, denied or started), mention it to the "
        "user once, do not retry, and leave that trigger off for the rest of the session. Two "
        "exceptions: a review with status usage-error because the change is too large (its "
        "reason mentions the prompt cap or the 100 KiB limit) skips only that moment; tell the "
        "user the change was too large for an agy review and keep the trigger on. And the first "
        "wait of a stuck diagnosis that reports running is not a failure; the stuck procedure "
        "says what follows."
    ),
```

In `PROCEDURES["change-done"]`, so both procedures share the constant, replace the one line

```python
        "Run the final checks and tests while it runs, then `{shim} wait --timeout 540 <jobId>` "
```

with these two lines (every other line stays; the rendered text is unchanged):

```python
        "Run the final checks and tests while it runs, then "
        f"`{{shim}} wait --timeout {WAIT_TIMEOUT_S} <jobId>` "
```

Replace `PROCEDURES["stuck"]` with:

```python
    "stuck": (
        "Trigger stuck: after two failed attempts to fix the same bug (a fix was applied and the "
        "failure remains), compose a prompt holding the symptom, the exact error, each attempt "
        "and why it failed, and the relevant file paths, and asking for a diagnosis rather than "
        f"a patch. Start `{{shim}} ask --background --timeout {STUCK_TIMEOUT_S} -- '<prompt>'` "
        "(the read-only profile, so agy can read the repository). Keep investigating while it "
        f"runs, then run `{{shim}} wait --timeout {WAIT_TIMEOUT_S} <jobId>`. The first wait "
        "reporting status running is not a failed call: wait once more the same way. If the "
        "second wait also reports running, run `{shim} cancel <jobId>` and treat it as a failed "
        "call. Otherwise run `{shim} result <jobId>` and treat the answer as a hypothesis to "
        "test. " + _QUOTING
    ),
```

- [ ] **Step 4: Remove the needless umask save in the test helper**

In `tests/test_session_context.py`, replace `_main` with:

```python
def _main(capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    # session-context is dispatched before main() sets the umask, so there is
    # nothing to save or restore.
    code = cli.main(["session-context"])
    return code, capsys.readouterr().out
```

- [ ] **Step 5: Run the tests to verify they pass**

Run: `.venv/bin/pytest -q tests/test_session_context.py`
Expected: all pass.

- [ ] **Step 6: Update the triggers spec**

In `docs/hyperpowers/specs/2026-11-16-agy-hp-triggers-design.md`, "Common rules": in the failure-rule item, replace `for the rest of the session. The exception: a review with status` with `for the rest of the session. Two exceptions: a review with status`, and after `the change was too large for an agy review and keep the trigger on.` add the sentence `And the first wait of a stuck diagnosis that reports running is not a failure; the stuck procedure says what follows. (Added 2026-11-18, docs/hyperpowers/specs/2026-11-18-agy-hp-followups-design.md.)` before the existing parenthetical `(Added after manual acceptance, 2026-11-17: ...)`.

In "Trigger procedures", replace the whole `- **stuck.** ...` item with:

```markdown
- **stuck.** After two failed attempts to fix the same bug (a fix was
  applied and the failure remains), compose a prompt holding the symptom,
  the exact error, each attempt and why it failed, and the relevant file
  paths, and asking for a diagnosis rather than a patch. Start
  `<shim> ask --background --timeout 990 -- '<prompt>'` (the `read-only`
  profile, so agy can read the repository). Keep investigating while it
  runs, then run `<shim> wait --timeout 540 <jobId>`. The first wait
  reporting status `running` is not a failed call: wait once more the
  same way. If the second wait also reports `running`, run
  `<shim> cancel <jobId>` and treat it as a failed call. Otherwise run
  `<shim> result <jobId>` and treat the answer as a hypothesis to test.
  (Changed 2026-11-18 from a foreground `ask`;
  docs/hyperpowers/specs/2026-11-18-agy-hp-followups-design.md.)
```

- [ ] **Step 7: Run ruff and mypy**

Run: `ruff check plugins/agy-hp/lib/agy_hp/session_context.py tests/test_session_context.py`, `ruff format --check plugins/agy-hp/lib/agy_hp/session_context.py tests/test_session_context.py`, then `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp tests`.
Expected: clean (run `ruff format` on any file the check names, then rerun).

- [ ] **Step 8: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/session_context.py tests/test_session_context.py docs/hyperpowers/specs/2026-11-16-agy-hp-triggers-design.md
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: run the stuck diagnosis as a background job with two waits"
```

---

### Task 3: One private index copy for both review modes

**Risk tier:** high — the review diff's Read-rule exclusion is a security surface.

**Depends on:** none

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/gitdiff.py:280-319` (`_index_snapshot` docstring), `:355-444` (`_collect`), `:447-505` (`build_review_diff`)
- Modify: `docs/hyperpowers/specs/2026-11-12-agy-hp-design.md` (the `agy-hp review` paragraph)
- Test: `tests/test_gitdiff.py`

**Interfaces:**
- Consumes: `gitdiff._index_snapshot(top: Path) -> Iterator[dict[str, str]]` (unchanged).
- Produces: `gitdiff._collect(top: Path, patterns: Sequence[str], target: str, env: dict[str, str], *, staged: bool) -> ReviewDiff`. `build_review_diff` signature unchanged.

**Mirror:** `tests/test_gitdiff.py:430-445` (`test_denied_file_staged_after_the_scans_is_excluded`) for the race test.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_gitdiff.py`, after `test_denied_file_staged_after_the_scans_is_excluded`:

```python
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
    assert "index" in info.value.reason
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest -q tests/test_gitdiff.py -k "without_staged or leaves_the_repository_index_untouched"`
Expected: FAIL in `test_denied_file_staged_after_the_scans_is_excluded_without_staged` (`SECRET=1` appears: `git diff HEAD` reads the live index, where `.env` is now staged) and `test_symlinked_index_is_refused_without_staged` (no error raised). `test_review_leaves_the_repository_index_untouched` passes before and after; it guards the read-only property.

- [ ] **Step 3: Implement**

In `plugins/agy-hp/lib/agy_hp/gitdiff.py`:

Change `_collect`'s signature and first line from

```python
def _collect(
    top: Path, patterns: Sequence[str], target: str, env: Optional[dict[str, str]]
) -> ReviewDiff:
    # A non-None env is the frozen-index environment of staged mode.
    staged = env is not None
```

to

```python
def _collect(
    top: Path, patterns: Sequence[str], target: str, env: dict[str, str], *, staged: bool
) -> ReviewDiff:
    # env selects the private index copy, so every call that reads the index
    # sees the same version, in both modes.
```

In the untracked listing, pass the copy too: change

```python
            for p in _split_z(_git(top, "ls-files", "--others", "--exclude-standard", "-z"))
```

to

```python
            for p in _split_z(
                _git(top, "ls-files", "--others", "--exclude-standard", "-z", extra_env=env)
            )
```

At the end of `build_review_diff`, replace

```python
    if staged:
        with _index_snapshot(top) as env:
            return _collect(top, patterns, target, env)
    return _collect(top, patterns, target, None)
```

with

```python
    # Both modes read one private copy of the index: a file staged during the
    # review must not join `git diff HEAD` after the scans that would exclude it.
    with _index_snapshot(top) as env:
        return _collect(top, patterns, target, env, staged=staged)
```

In `build_review_diff`'s docstring, replace `With ``staged``: a frozen copy of the index against ``HEAD`` only` with `Every mode reads one private copy of the index, so the repository's index is never written. With ``staged``: that copy against ``HEAD`` only`, and drop the now-redundant `; the repository's index is never written` at the end of that sentence. In `_index_snapshot`'s docstring, the first paragraph already says every scan and the content diff read one frozen copy; leave it.

The `git diff --no-index` calls for untracked files read no index and keep no `extra_env`.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest -q tests/test_gitdiff.py tests/test_cli.py`
Expected: all pass.

- [ ] **Step 5: Update the v1 spec**

In `docs/hyperpowers/specs/2026-11-12-agy-hp-design.md`, `agy-hp review` paragraph: after the sentence `An empty diff is a usage error.` insert:

```markdown
Every git call that reads the index (the name scans, the tracked and
untracked listings and the content diff) reads one private copy of it,
taken once per review without writing under `.git`, so a file staged
during the review cannot join the diff after the scans that would
exclude it; a symlinked, non-regular or oversized index is `error`.
```

- [ ] **Step 6: Run ruff, mypy and the full suite**

Run: `ruff check plugins/agy-hp/lib/agy_hp/gitdiff.py tests/test_gitdiff.py`, `ruff format --check plugins/agy-hp/lib/agy_hp/gitdiff.py tests/test_gitdiff.py`, then `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp tests`, then `.venv/bin/pytest -q tests` (outside the sandbox).
Expected: clean (run `ruff format` on any file the check names, then rerun), clean, all pass.

- [ ] **Step 7: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/gitdiff.py tests/test_gitdiff.py docs/hyperpowers/specs/2026-11-12-agy-hp-design.md
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "fix: read one private index copy in every review mode"
```

---

### Task 4: Stream the index copy

**Risk tier:** high — rewrites the index copy's symlink, regular-file and size checks and its private-file creation, a security surface.

**Depends on:** Task 3

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/gitdiff.py:308-352` (`_index_snapshot` body and `_read_index`)
- Test: `tests/test_gitdiff.py`

**Interfaces:**
- Consumes: `gitdiff._index_snapshot` as left by Task 3.
- Produces: private `gitdiff._copy_index(source: Path, dest: Path) -> None`, replacing `_read_index`.

**Mirror:** `plugins/agy-hp/lib/agy_hp/fsafe.py:56-65` for creating the private copy.

- [ ] **Step 1: Write the tests**

Add to `tests/test_gitdiff.py`. The tests below use `Path` at run time, so move its import out of the `if TYPE_CHECKING:` block: add `from pathlib import Path` with the other top-level imports and delete `from pathlib import Path` from that block (keeping a `Path` import in both places fails ruff with TC004).

```python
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
```

In `test_oversized_index_is_refused`, drop `raising=False`: the line becomes `monkeypatch.setattr(gitdiff, "INDEX_CAP_BYTES", 8)`, so the test fails if the constant is ever renamed.

- [ ] **Step 2: Run the tests**

Run: `.venv/bin/pytest -q tests/test_gitdiff.py -k "index"`
Expected: PASS before the change too. These pin the copy's content, mode and missing-index behaviour so the refactor below cannot change them. The memory property (no buffer of the whole index) is structural and is checked by reading the code.

- [ ] **Step 3: Implement the streamed copy**

Replace `_read_index` with:

```python
def _copy_index(source: Path, dest: Path) -> None:
    """Copy the index to ``dest`` chunk by chunk through one descriptor.

    Nothing is created when the index does not exist. At most one chunk is
    held in memory, so an index near ``INDEX_CAP_BYTES`` is not buffered
    whole.

    :param source: The repository's index.
    :param dest: The private copy to create (mode 0600, must not exist).
    :raises DiffError: When the index is a symlink, cannot be opened, is not
        a regular file, or is larger than ``INDEX_CAP_BYTES``.
    """
    # O_NONBLOCK keeps a FIFO from blocking the open; O_NOFOLLOW refuses a
    # symlink (for example to /dev/zero).
    try:
        fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except FileNotFoundError:
        return
    except OSError as exc:
        msg = f"git index {source} is a symlink or cannot be opened"
        raise DiffError(_ERROR, msg) from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            msg = f"git index {source} is not a regular file"
            raise DiffError(_ERROR, msg)
        if st.st_size > INDEX_CAP_BYTES:
            msg = f"git index {source} is larger than {INDEX_CAP_BYTES} bytes"
            raise DiffError(_ERROR, msg)
        out = os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(out, "wb") as fh:
            # Never read past the size seen on this descriptor, so a file that
            # grows after fstat cannot enlarge the copy.
            remaining = st.st_size
            while remaining > 0:
                chunk = os.read(fd, min(_COPY_CHUNK_BYTES, remaining))
                if not chunk:
                    break
                fh.write(chunk)
                remaining -= len(chunk)
    finally:
        os.close(fd)
```

In `_index_snapshot`, replace

```python
        copy = Path(tmp) / "index"
        data = _read_index(source)
        if data is not None:
            fsafe.write_new_file(copy, data)
        yield {"GIT_INDEX_FILE": str(copy)}
```

with

```python
        copy = Path(tmp) / "index"
        _copy_index(source, copy)
        yield {"GIT_INDEX_FILE": str(copy)}
```

If `fsafe` is no longer used anywhere in `gitdiff.py` after this, remove its import (ruff reports it).

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest -q tests/test_gitdiff.py`
Expected: all pass.

- [ ] **Step 5: Run ruff and mypy**

Run: `ruff check plugins/agy-hp/lib/agy_hp/gitdiff.py tests/test_gitdiff.py`, `ruff format --check plugins/agy-hp/lib/agy_hp/gitdiff.py tests/test_gitdiff.py`, then `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp tests`.
Expected: clean (run `ruff format` on any file the check names, then rerun).

- [ ] **Step 6: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/gitdiff.py tests/test_gitdiff.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "fix: stream the index copy instead of buffering it whole"
```

---

### Task 5: JSON-only commands answer --help with one JSON line

**Risk tier:** standard — changes the CLI contract of seven commands.

**Depends on:** none

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/cli.py:85-107` (`_parser`), `:870-884` (`_dispatch`, before `parse_args`)
- Modify: `docs/hyperpowers/specs/2026-11-12-agy-hp-design.md` (the `--format` bullets before "Statuses and exit codes")
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: `cli._ALWAYS_JSON`, `cli._JOB_COMMANDS`, `_Parser`.
- Produces: no new names. `agy-hp <cmd> --help` and `-h` for `preflight`, `validate`, `config`, `status`, `wait`, `result` and `cancel` print one `usage-error` JSON line and exit 2.

**Mirror:** `tests/test_cli.py:115-121` (`test_usage_error_is_json`).

- [ ] **Step 1: Write the failing test**

Add to `tests/test_cli.py`, after `test_timeout_help_names_the_caller_limit`:

```python
@pytest.mark.parametrize(
    "command", ["preflight", "validate", "config", "status", "wait", "result", "cancel"]
)
@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_json_only_commands_answer_help_with_one_json_line(command: str, flag: str) -> None:
    proc = run(command, flag)
    lines = proc.stdout.splitlines()
    assert len(lines) == 1
    out = json.loads(lines[0])
    assert (proc.returncode, out["status"]) == (2, "usage-error")
    assert out["reason"] == f"{command} has no -h or --help; it always prints one JSON line"
```

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv/bin/pytest -q tests/test_cli.py -k json_only_commands_answer_help`
Expected: FAIL: argparse prints its help text, so `json.loads` fails, and the exit code is 0.

- [ ] **Step 3: Implement**

In `_dispatch` in `plugins/agy-hp/lib/agy_hp/cli.py`, insert immediately before the `try:` that calls `_parser().parse_args(list(argv))`:

```python
    # The commands that always print JSON have no help text. The flag is
    # checked before parsing: a job command missing its job id would
    # otherwise report that instead.
    command = argv[0] if argv else ""
    if command in _ALWAYS_JSON and (
        contract.option_given(argv, "-h") or contract.option_given(argv, "--help")
    ):
        reason = f"{command} has no -h or --help; it always prints one JSON line"
        return _emit_any(command, contract.Result("usage-error", reason=reason), as_json)
```

Then, so argparse can never print help text for them, pass `add_help=False` to the three `sub.add_parser(...)` calls for these commands in `_parser()`, with one comment above the first:

```python
    # No argparse help on the commands that always print JSON; _dispatch
    # answers -h and --help with a usage-error JSON line.
    for name in ("preflight", "validate"):
        sp = sub.add_parser(name, allow_abbrev=False, add_help=False)
        sp.add_argument("--format", choices=("text", "json"), default="json")
    sp = sub.add_parser("config", allow_abbrev=False, add_help=False)
```

and in the job-command loop:

```python
    for name in _JOB_COMMANDS:
        sp = sub.add_parser(name, allow_abbrev=False, add_help=False)
```

`ask`, `review` and `overlay` keep their help (`test_timeout_help_names_the_caller_limit` covers `ask --help`).

- [ ] **Step 4: Run the CLI tests to verify they pass**

Run: `.venv/bin/pytest -q tests/test_cli.py tests/test_cli_config.py tests/test_jobs.py`
Expected: all pass.

- [ ] **Step 5: Update the v1 spec**

In `docs/hyperpowers/specs/2026-11-12-agy-hp-design.md`, replace

```markdown
- `preflight` and `validate` always print their JSON line regardless of
  `--format`.
```

with

```markdown
- `preflight` and `validate` always print their JSON line regardless of
  `--format`. They, `config` and the job commands take no `-h` or
  `--help`: either, before any `--`, prints a `usage-error` JSON line
  with the reason `<command> has no -h or --help; it always prints one
  JSON line`, so these commands never print text.
```

- [ ] **Step 6: Run ruff and mypy**

Run: `ruff check plugins/agy-hp/lib/agy_hp/cli.py tests/test_cli.py`, `ruff format --check plugins/agy-hp/lib/agy_hp/cli.py tests/test_cli.py`, then `mypy --python-executable .venv/bin/python plugins/agy-hp/lib/agy_hp tests`.
Expected: clean (run `ruff format` on any file the check names, then rerun).

- [ ] **Step 7: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/cli.py tests/test_cli.py docs/hyperpowers/specs/2026-11-12-agy-hp-design.md
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "fix: answer --help on JSON-only commands with a usage-error JSON line"
```

---

### Task 6: Name the plugin's author

**Risk tier:** low — single-file mechanical edit whose complete content is in this plan.

**Depends on:** none

**Files:**
- Modify: `plugins/agy-hp/.claude-plugin/plugin.json`

**Interfaces:**
- Consumes: none.
- Produces: an `author` field; `claude plugin validate` no longer warns about it.

**Mirror:** `.claude-plugin/marketplace.json:3` (the marketplace `owner` object).

- [ ] **Step 1: See the warning**

Run (outside the sandbox): `claude plugin validate plugins/agy-hp`
Expected: a warning that the plugin has no author.

- [ ] **Step 2: Add the author**

In `plugins/agy-hp/.claude-plugin/plugin.json`, add after the `"version"` line:

```json
  "author": { "name": "Scott Arne Johnson" },
```

Leave `"version"` as it is; vrzn owns it.

- [ ] **Step 3: Validate**

Run (outside the sandbox): `claude plugin validate plugins/agy-hp` and `python3 -m json.tool plugins/agy-hp/.claude-plugin/plugin.json`
Expected: no author warning; the JSON parses.

- [ ] **Step 4: Commit**

```bash
git add plugins/agy-hp/.claude-plugin/plugin.json
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "chore: name the plugin author"
```

---

## After the tasks: release and manual acceptance (controller)

These steps need the live agy, the user's settings and a restart, so the controller runs them after the final review, not a task subagent.

1. Run the full suite, mypy, `ruff check .` and `ruff format --check .` outside the sandbox; run the live suite with `bash scripts/live-tests` (outside the sandbox).
2. Bump with `vrzn -y bump minor` (0.3.4 to 0.4.0: new behaviour) and commit the files it changed with the message `chore: bump version to 0.4.0`. Then run `claude plugin marketplace update cc-agy-hyperpowers` and `claude plugin update agy-hp@cc-agy-hyperpowers` outside the sandbox, and ask the user to restart.
3. Manual acceptance 1 (spec): copy `~/.cache/agy-hp/validated-versions.json` aside, or note that it is absent. Write a throwaway wrapper under `~/.cache/hyperpowers/agy-accept/` that prints `1.5.99` for `--version` and otherwise runs the installed agy with `exec`. Run `agy-hp validate` with `AGY_BIN` pointing at it; expect `"status": "ok"` with the tool-inventory note `matches the pinned inventory of agy 1.5.10`, then `agy-hp preflight` with the same `AGY_BIN` is `ok`. With no other validate running, restore the copy (or remove the file) and delete the wrapper.
4. Manual acceptance 2 (spec, needs the user): turn on only the `stuck` trigger with `/agy-hp:setup`; in a new session, reproduce a bug whose two fixes fail and confirm the diagnosis starts with `ask --background --timeout 990`, is waited for with `wait --timeout 540` (at most twice), and its result is fetched and treated as a hypothesis. Afterwards set the triggers as the user wants.
