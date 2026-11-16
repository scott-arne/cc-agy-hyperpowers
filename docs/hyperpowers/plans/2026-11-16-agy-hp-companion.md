# agy-hp Companion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use hyperpowers:subagent-driven-development (recommended) or hyperpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. A correction added during execution that alters one of the spec's decisions names it: `Correction (<date>), decision <N> (<title>):`.

**Spec:** docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md

**Goal:** Let any caller use agy-hp as a review companion: hand `review` context files, select a shipped review schema, fit a 600 s caller limit by default, and run work as detached jobs with `status`, `wait`, `result` and `cancel`.

**Architecture:** Two new library modules carry the job machinery: `jobs.py` (job ids, record validation, state, cancel requests, the worker's claim) and `background.py` (the launcher's two-pipe handshake). The worker runs the existing synchronous path in `cli.py`, reusing a pre-created run directory and writing its final object to `job-result.json`; `runner.py` gains a cancel hook in its existing wait loop. `review_schema.py` holds the shipped schema and its hand-written shape check.

**Tech Stack:** Python 3.9+ standard library at runtime behind the bash shim `plugins/agy-hp/bin/agy-hp`. Dev tooling: pytest and Hypothesis in the project `.venv`; ruff, mypy and shellcheck from the user's tool installs.

## Global Constraints

- **Read-only, no commands.** No profile lets agy run shell commands, use its file-writing tool or call MCP tools (v1 spec, unchanged).
- **Python 3.9+, standard library only at runtime.** The bash shim `bin/agy-hp` is the single entry point and execs `python3`.
- **Dev tooling** in the project `.venv`: pytest, Hypothesis (translator, overlay and `builtin:review` tests only), ruff (`select = ["ALL"]`, plus `ruff format`), `mypy --strict` over `lib/` and `tests/`, shellcheck over `bin/agy-hp` and test shell scripts.
- **Checks per task:** `.venv/bin/python -m pytest -q`, `ruff check .`, `ruff format --check .`, `mypy --python-executable .venv/bin/python`. All must pass before each commit.
- **reST docstrings**, comments explain why, not what.
- **No secrets in the repo.** Tests, fixtures and docs never contain the corporate proxy host, the `NO_PROXY` list or a GCP project id, and never copy the user's agy or Claude settings. Live tests take the binary from `AGY_BIN`.
- **Leak scan before every commit:** `git diff --cached | python3 ~/.claude/scripts/realval-scan.py`, expect `hits: 0`.
- **Commit messages** carry no `Co-Authored-By` line and no attribution to AI assistance.
- **Never** pass `--dangerously-skip-permissions`, and never forward caller-supplied agy flags.
- **Every v1 safety guarantee holds for background runs**, because a background run executes the same code path as a foreground one.
- **Default `--timeout` is 540 s**, range 1 to 86400 s; `wait --timeout` defaults to 540 s with the same range.
- **Exit code 7 / status `running`** is new and appears only in `result`, `wait` and `cancel` output.
- **Merge-expected files:** none

## Grounding

- Error type and usage errors: `plugins/agy-hp/lib/agy_hp/cli.py:42-48` (`UsageError`, `_Parser.error`), mapping to statuses at `cli.py:287-299` (`_error_outcome`).
- Always-JSON subcommands: `cli.py:466-468` (`as_json` in `main`), `cli.py:504-513` (`_dispatch` usage errors, `preflight`, `validate`).
- Final output and late-signal handling: `cli.py:110-133` (`_ignore_signals`, `_print_final`, `_emit`).
- Bounded wrapper reads: `cli.py:153-184` (`_read_bounded`, `_ask_prompt`).
- Signal blocking around a commit: `plugins/agy-hp/lib/agy_hp/runner.py:211-219` (`pthread_sigmask` around run-directory creation).
- Recorded signals in a sliced wait: `runner.py:252-306` (`_run_process`).
- PID-reuse check by start time: `runner.py:313-325` (`_proc_state`), `runner.py:356-368` (`_alive`, `_signal_pid`).
- Private files: `plugins/agy-hp/lib/agy_hp/fsafe.py:56-78` (`write_new_file`, `atomic_write`), `fsafe.py:79-99` (`read_private_file`).
- Run directories and their name pattern: `runner.py:28` (`RUN_NAME_RE`), `runner.py:108-133` (`runs_root`, `create_run_dir`).
- reST docstring shape: `runner.py:187-197` (`run_agy`).
- Shim bootstrap the worker must copy: `plugins/agy-hp/bin/agy-hp:12`.
- CLI tests through the shim: `tests/test_cli.py:17-56` (`SHIM`, `KEYS`, `project`, `run`, `run_json`, `recorded`); in-process tests: `tests/test_cli.py:367-380` (`_main_json`); git fixture: `tests/test_cli.py:665-676` (`_init_repo`).
- Fake agy modes and fixtures: `tests/conftest.py:72-205` (`FAKE_AGY`, `write_fake_agy`, `isolated_home`, `fake_agy`).
- Runner lifecycle tests: `tests/test_runner_lifecycle.py:21-50` (`_request`, `_wait_for_pids`, `_all_gone`); outcome tests: `tests/test_runner_outcomes.py:20-41` (`_result`).
- Hypothesis usage: `tests/test_globmatch.py:8-9,170-174` (`given`, `st.data()`).
- Live tests: `tests/live/test_e2e_live.py:12-21,125-138` (markers, `SHIM`, `_shim`), `tests/live/test_e2e_live.py:289-318` (`test_schema_output`).
- Two-pipe launch handshake, detached worker, job records: none: no existing pattern in this repository.

---

### Task 1: `review --input` and the 540 s default timeout

**Risk tier:** standard — multi-function CLI change that alters the review prompt and a default.

**Depends on:** none

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/runner.py` (constants block, lines 24-32)
- Modify: `plugins/agy-hp/lib/agy_hp/cli.py:34-76` (constants, `_parser`), `cli.py:153-197` (`_read_bounded`, `_ask_prompt`, `_review_prompt`)
- Test: `tests/test_cli.py`

**Interfaces:**
- Consumes: none
- Produces: `runner.DEFAULT_TIMEOUT_S: int = 540`; `cli._input_parts(paths: list[str], patterns: Optional[list[str]], budget: int, hint: str = "") -> list[str]`; `cli.REVIEW_SIZE_HINT: str`; `cli.TIMEOUT_HELP: str` (Task 7 rewrites this text).

**Mirror:** `tests/test_cli.py:130-145` (`test_sealed_alias_and_inputs`) for input-embedding assertions; `tests/test_cli.py:679-690` (`test_review`) for review tests.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_cli.py` (it already imports `cli` from `agy_hp`; add it to that import if not):

```python
@pytest.mark.usefixtures("fake_agy", "project")
def test_default_timeout_is_540(tmp_path: Path) -> None:
    code, _out = run_json("ask", "--format", "json", "--", "hi")
    assert code == 0
    argv = recorded(tmp_path)["argv"]
    assert isinstance(argv, list)
    assert argv[argv.index("--print-timeout") + 1] == "540s"


def test_review_defaults_to_540() -> None:
    assert cli._parser().parse_args(["review"]).timeout == 540


def test_timeout_help_names_the_caller_limit() -> None:
    proc = run("ask", "--help")
    assert proc.returncode == 0
    text = " ".join(proc.stdout.split())
    assert "default 540" in text
    assert "600 s caller limit" in text


@pytest.mark.usefixtures("fake_agy")
def test_review_embeds_inputs_between_focus_and_diff(project: Path, tmp_path: Path) -> None:
    _init_repo(project)
    (project / "a.txt").write_text("two\n")
    brief = tmp_path / "brief.md"
    brief.write_text("BRIEF-BODY")
    code, out = run_json("review", "--format", "json", "--focus", "naming", "--input", str(brief))
    assert (code, out["status"]) == (0, "ok")
    argv = recorded(tmp_path)["argv"]
    assert isinstance(argv, list)
    prompt = argv[1]
    focus = prompt.index("Focus: naming")
    embedded = prompt.index(f"### {brief}\nBRIEF-BODY")
    assert focus < embedded < prompt.index("Diff:")


@pytest.mark.usefixtures("fake_agy")
def test_review_input_blocked_by_read_rule(project: Path, tmp_path: Path) -> None:
    _init_repo(project)
    (project / "a.txt").write_text("two\n")
    # Ignored by git, so the secret reaches the wrapper only as an --input.
    (project / ".git" / "info" / "exclude").write_text("secret.md\n")
    secret = project / "secret.md"
    secret.write_text("SECRET-BODY")
    settings(project, {"permissions": {"deny": ["Read(./secret.md)"]}})
    code, out = run_json("review", "--format", "json", "--input", str(secret))
    assert (code, out["status"]) == (6, "blocked-by-claude")
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy")
def test_review_prompt_cap_counts_inputs(project: Path, tmp_path: Path) -> None:
    _init_repo(project)
    (project / "a.txt").write_text("two\n")
    big = tmp_path / "big.md"
    big.write_text("x" * (100 * 1024))
    code, out = run_json("review", "--format", "json", "--input", str(big))
    assert (code, out["status"]) == (2, "usage-error")
    reason = str(out["reason"])
    assert "closer --base" in reason
    assert "fewer or smaller --input files" in reason
    assert not (tmp_path / "record.json").exists()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest -q tests/test_cli.py -k "default_timeout_is_540 or review_defaults_to_540 or timeout_help or review_embeds or review_input_blocked or review_prompt_cap"`
Expected: FAIL. `600s` instead of `540s`, no help text, and `unrecognized arguments: --input` for the review tests.

- [ ] **Step 3: Add the default to `runner.py`**

After the `MAX_TIMEOUT_S: int = 86400` line in `runner.py`, add:

```python
# The CLI's default --timeout. With WATCHDOG_GRACE_S the agy phase ends
# within 570 s, inside a 600 s caller limit such as Claude Code's Bash cap.
DEFAULT_TIMEOUT_S: int = 540
```

`RunRequest.timeout_s` keeps its default of 600: only the CLI default changes, and the probes pass their own timeout.

- [ ] **Step 4: Update the parser and constants in `cli.py`**

Below `FENCE = "`" * 3`, add:

```python
REVIEW_SIZE_HINT = "try a closer --base or fewer or smaller --input files"
TIMEOUT_HELP = (
    "seconds agy may run, 1 to 86400 (default %(default)s); with the 30 s watchdog "
    "the default ends within a 600 s caller limit"
)
```

In `_parser`, replace the block from `sp.add_argument("--timeout", type=int, default=600)` through the end of the `if name == "ask": ... else: ...` block with:

```python
        sp.add_argument(
            "--timeout", type=int, default=runner.DEFAULT_TIMEOUT_S, help=TIMEOUT_HELP
        )
        sp.add_argument("--schema")
        sp.add_argument("--format", choices=("text", "json"), default="text")
        sp.add_argument("--input", action="append", default=[])
        if name == "ask":
            sp.add_argument("--prompt-file")
            sp.add_argument("text", nargs="*")
        else:
            sp.add_argument("--base")
            sp.add_argument("--focus")
```

- [ ] **Step 5: Share input embedding between `ask` and `review`**

Replace `_read_bounded`, `_ask_prompt` and `_review_prompt` with:

```python
def _read_bounded(
    path: str, patterns: Optional[list[str]], budget: int, hint: str = ""
) -> bytes:
    """Read a wrapper input without exceeding the remaining prompt budget."""
    suffix = f"; {hint}" if hint else ""
    if budget <= 0:
        # open_checked would still accept an empty file here, and the
        # oversized joined prompt would then fail with a less useful reason.
        msg = f"the 100 KiB prompt budget is used up before {path}{suffix}"
        raise UsageError(msg)
    try:
        return guards.open_checked(path, patterns, max_bytes=budget)
    except guards.Unreadable as exc:
        msg = f"{exc}{suffix}"
        raise UsageError(msg) from exc


def _input_parts(
    paths: list[str], patterns: Optional[list[str]], budget: int, hint: str = ""
) -> list[str]:
    """Read each ``--input`` file into a ``### <path>`` section within ``budget``."""
    parts: list[str] = []
    for path in paths:
        content = _read_bounded(path, patterns, budget, hint).decode("utf-8", "replace")
        part = f"### {path}\n{content}"
        budget -= len(part.encode()) + 2
        parts.append(part)
    return parts


def _ask_prompt(args: argparse.Namespace, patterns: Optional[list[str]]) -> str:
    if bool(args.prompt_file) == bool(args.text):
        msg = "give exactly one of --prompt-file FILE or -- TEXT"
        raise UsageError(msg)
    # The shared budget keeps every read bounded before the runner's own
    # prompt-size check, which stays authoritative for the joined prompt.
    budget = runner.PROMPT_CAP_BYTES
    if args.prompt_file:
        base = _read_bounded(args.prompt_file, patterns, budget).decode("utf-8", "replace")
    else:
        base = " ".join(args.text)
    budget -= len(base.encode())
    return "\n\n".join([base, *_input_parts(args.input, patterns, budget)])


def _review_prompt(
    args: argparse.Namespace, root: Path, patterns: Optional[list[str]]
) -> tuple[str, tuple[str, ...]]:
    diff = gitdiff.build_review_diff(root, args.base, patterns)
    focus = f"Focus: {args.focus}\n\n" if args.focus else ""
    head = f"{REVIEW_PROMPT}\n\n{focus}"
    tail = f"Diff:\n{FENCE}diff\n{diff.text}\n{FENCE}\n"
    budget = runner.PROMPT_CAP_BYTES - len(head.encode()) - len(tail.encode())
    parts = _input_parts(args.input, patterns, budget, REVIEW_SIZE_HINT)
    prompt = head + "".join(f"{part}\n\n" for part in parts) + tail
    oversize = runner.prompt_size_error(prompt)
    if oversize is not None:
        msg = f"{oversize}; {REVIEW_SIZE_HINT}"
        raise UsageError(msg)
    return prompt, diff.excluded
```

- [ ] **Step 6: Run the new tests and the whole suite**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS, including the six new tests.

Run separately: `ruff check .`, `ruff format --check .`, `mypy --python-executable .venv/bin/python`
Expected: no findings.

- [ ] **Step 7: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/runner.py plugins/agy-hp/lib/agy_hp/cli.py tests/test_cli.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: add review --input and a 540 s default timeout"
```

Expected from the scan: `hits: 0`.

---

### Task 2: The shipped review schema (`--schema builtin:review`)

**Risk tier:** standard — new module plus a classification hook; no process or record handling.

**Depends on:** Task 1

**Files:**
- Create: `plugins/agy-hp/lib/agy_hp/review_schema.py`
- Modify: `plugins/agy-hp/lib/agy_hp/runner.py` (`classify`, lines 446-499)
- Modify: `plugins/agy-hp/lib/agy_hp/cli.py` (imports, `_execute`, `_run_command`)
- Modify: `tests/conftest.py` (`FAKE_AGY`: a `custom` mode)
- Test: `tests/test_review_schema.py`, `tests/test_runner_outcomes.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: Task 1's `cli._read_bounded(path, patterns, budget, hint="")`.
- Produces: `review_schema.NAME = "builtin:review"`, `review_schema.SCHEMA: dict[str, object]`, `review_schema.VERDICTS`, `review_schema.SEVERITIES`, `review_schema.TOP_KEYS`, `review_schema.FINDING_REQUIRED`, `review_schema.FINDING_ORDER`, `review_schema.schema_bytes() -> bytes`, `review_schema.check(answer: object) -> Optional[str]`, `review_schema.reason(answer: object) -> Optional[str]`; `runner.classify(result, *, schema: bool, timeout_s: int, answer_check: Optional[Callable[[object], Optional[str]]] = None) -> Classified`; fake agy mode `custom` (prints `FAKE_AGY_RESPONSE` as the answer).

**Mirror:** `tests/test_globmatch.py:170-200` for `@given(..., st.data())`; `tests/test_cli.py:267-278` (`test_schema_snapshot`) for schema runs.

- [ ] **Step 1: Write the failing unit tests**

Create `tests/test_review_schema.py`:

```python
from __future__ import annotations

import json
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from agy_hp import review_schema

_text = st.text(max_size=20)
_findings = st.fixed_dictionaries(
    {
        "severity": st.sampled_from(review_schema.SEVERITIES),
        "title": _text,
        "issue": _text,
        "recommendation": _text,
    },
    optional={"file": _text, "line": st.integers(min_value=1, max_value=10**6)},
)
_answers = st.fixed_dictionaries(
    {
        "verdict": st.sampled_from(review_schema.VERDICTS),
        "findings": st.lists(_findings, max_size=4),
        "summary": _text,
    }
)
# (target, operation, key, value): one change that must make an answer invalid.
_MUTATIONS: list[tuple[str, str, str, object]] = [
    *(("top", "drop", key, None) for key in review_schema.TOP_KEYS),
    ("top", "set", "extra", 1),
    ("top", "set", "verdict", "maybe"),
    ("top", "set", "findings", {}),
    ("top", "set", "summary", 3),
    *(("finding", "drop", key, None) for key in review_schema.FINDING_REQUIRED),
    ("finding", "set", "extra", "x"),
    ("finding", "set", "severity", "urgent"),
    ("finding", "set", "line", 0),
    ("finding", "set", "line", True),
    ("finding", "set", "file", 7),
]


@given(_answers)
def test_conforming_answers_pass(answer: dict[str, Any]) -> None:
    assert review_schema.check(answer) is None


@given(_answers, st.data())
def test_single_mutation_is_rejected(answer: dict[str, Any], data: st.DataObject) -> None:
    choices = [m for m in _MUTATIONS if m[0] == "top" or answer["findings"]]
    target, operation, key, value = data.draw(st.sampled_from(choices))
    obj: dict[str, Any] = answer if target == "top" else answer["findings"][0]
    if operation == "drop":
        del obj[key]
    else:
        obj[key] = value
    assert review_schema.check(answer) is not None


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        ([], "not an object at $"),
        (None, "not an object at $"),
        ({"verdict": "approve", "summary": "s"}, "missing key 'findings' at $"),
        (
            {"verdict": "approve", "findings": [], "summary": "s", "zz": 1, "aa": 2},
            "unexpected key 'aa' at $",
        ),
        (
            {"verdict": "maybe", "findings": [], "summary": 1},
            "not one of approve, needs-attention at $.verdict",
        ),
        ({"verdict": "approve", "findings": {}, "summary": "s"}, "not an array at $.findings"),
        ({"verdict": "approve", "findings": [], "summary": 1}, "not a string at $.summary"),
    ],
)
def test_top_level_problems_in_fixed_order(answer: object, problem: str) -> None:
    assert review_schema.check(answer) == problem


def _finding(**changes: object) -> dict[str, object]:
    base: dict[str, object] = {
        "severity": "high",
        "title": "t",
        "file": "a.py",
        "line": 3,
        "issue": "i",
        "recommendation": "r",
    }
    base.update(changes)
    return {key: value for key, value in base.items() if value is not ...}


@pytest.mark.parametrize(
    ("finding", "problem"),
    [
        ("not a dict", "not an object at $.findings[1]"),
        (_finding(title=...), "missing key 'title' at $.findings[1]"),
        (_finding(zz=1, aa=2, severity="x"), "unexpected key 'aa' at $.findings[1]"),
        (_finding(severity="x", title=1), "not one of critical, high, medium, low at $.findings[1].severity"),
        (_finding(title=1, line=0), "not a string at $.findings[1].title"),
        (_finding(file=7), "not a string at $.findings[1].file"),
        (_finding(line=0), "less than 1 at $.findings[1].line"),
        (_finding(line=True), "not an integer at $.findings[1].line"),
        (_finding(line="3"), "not an integer at $.findings[1].line"),
        (_finding(recommendation=None), "not a string at $.findings[1].recommendation"),
    ],
)
def test_finding_problems_in_fixed_order(finding: object, problem: str) -> None:
    answer = {"verdict": "approve", "findings": [_finding(), finding], "summary": "s"}
    assert review_schema.check(answer) == problem


def test_optional_location_keys() -> None:
    answer = {"verdict": "approve", "findings": [_finding(file=..., line=...)], "summary": "s"}
    assert review_schema.check(answer) is None


def test_reason_wraps_the_problem() -> None:
    assert review_schema.reason({"verdict": "approve"}) == (
        "answer does not match the review schema: missing key 'findings' at $"
    )
    assert review_schema.reason({"verdict": "approve", "findings": [], "summary": ""}) is None


def test_schema_uses_only_supported_keywords() -> None:
    allowed = {"type", "properties", "required", "items", "enum", "minimum", "additionalProperties"}

    def keywords(node: object) -> set[str]:
        if not isinstance(node, dict):
            return set()
        found = set(node) - {"properties"}
        for child in node.get("properties", {}).values():
            found |= keywords(child)
        return found | keywords(node.get("items"))

    assert keywords(review_schema.SCHEMA) <= allowed
    assert json.loads(review_schema.schema_bytes()) == review_schema.SCHEMA
```

Append to `tests/test_runner_outcomes.py` (add `review_schema` to its `from agy_hp import ...` line):

```python
def test_answer_check_reason_wins(tmp_path: Path) -> None:
    lines = (ev_init(), ev_result(json.dumps({"verdict": "approve"})))
    c = runner.classify(
        _result(tmp_path, lines=lines),
        schema=True,
        timeout_s=600,
        answer_check=review_schema.reason,
    )
    assert (c.status, c.reason) == (
        "error",
        "answer does not match the review schema: missing key 'findings' at $",
    )


def test_answer_check_sees_unparseable_text(tmp_path: Path) -> None:
    lines = (ev_init(), ev_result("not json"))
    c = runner.classify(
        _result(tmp_path, lines=lines),
        schema=True,
        timeout_s=600,
        answer_check=review_schema.reason,
    )
    assert c.reason == "answer does not match the review schema: not an object at $"
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest -q tests/test_review_schema.py tests/test_runner_outcomes.py`
Expected: FAIL with `ImportError: cannot import name 'review_schema'`.

- [ ] **Step 3: Create `review_schema.py`**

```python
"""The review schema shipped with agy-hp (``--schema builtin:review``) and its shape check.

agy 1.5.9's model backend rejects nullable types (``["integer", "null"]``),
so a finding's location keys are optional instead (spec, measured
2026-11-16). The JSON Schema uses only keywords that backend accepted.
"""

from __future__ import annotations

import json
from typing import Optional

NAME = "builtin:review"
VERDICTS = ("approve", "needs-attention")
SEVERITIES = ("critical", "high", "medium", "low")
TOP_KEYS = ("verdict", "findings", "summary")
FINDING_REQUIRED = ("severity", "title", "issue", "recommendation")
FINDING_ORDER = ("severity", "title", "file", "line", "issue", "recommendation")

SCHEMA: dict[str, object] = {
    "type": "object",
    "additionalProperties": False,
    "required": list(TOP_KEYS),
    "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": list(FINDING_REQUIRED),
                "properties": {
                    "severity": {"type": "string", "enum": list(SEVERITIES)},
                    "title": {"type": "string"},
                    "file": {"type": "string"},
                    "line": {"type": "integer", "minimum": 1},
                    "issue": {"type": "string"},
                    "recommendation": {"type": "string"},
                },
            },
        },
        "summary": {"type": "string"},
    },
}


def schema_bytes() -> bytes:
    """Return the schema as the bytes snapshotted to ``schema.json``.

    :returns: The UTF-8 JSON text.
    """
    return (json.dumps(SCHEMA, indent=2) + "\n").encode()


def _value_problem(key: str, value: object) -> Optional[str]:
    if key == "severity":
        if isinstance(value, str) and value in SEVERITIES:
            return None
        return f"not one of {', '.join(SEVERITIES)}"
    if key == "line":
        # bool is an int subclass, and JSON true must not pass as line 1.
        if isinstance(value, bool) or not isinstance(value, int):
            return "not an integer"
        return None if value >= 1 else "less than 1"
    return None if isinstance(value, str) else "not a string"


def _finding_problem(finding: object, path: str) -> Optional[str]:
    if not isinstance(finding, dict):
        return f"not an object at {path}"
    for key in FINDING_REQUIRED:
        if key not in finding:
            return f"missing key {key!r} at {path}"
    extra = sorted(set(finding) - set(FINDING_ORDER))
    if extra:
        return f"unexpected key {extra[0]!r} at {path}"
    for key in FINDING_ORDER:
        if key in finding:
            problem = _value_problem(key, finding[key])
            if problem is not None:
                return f"{problem} at {path}.{key}"
    return None


def check(answer: object) -> Optional[str]:
    """Return the first way ``answer`` departs from the schema, or ``None``.

    The checks run in a fixed order (spec "The shipped review schema") so the
    same invalid answer always yields the same problem.

    :param answer: The parsed final answer; ``None`` when it was not JSON.
    :returns: ``"<problem> at <JSON path>"``, or ``None`` when it conforms.
    """
    if not isinstance(answer, dict):
        return "not an object at $"
    for key in TOP_KEYS:
        if key not in answer:
            return f"missing key {key!r} at $"
    extra = sorted(set(answer) - set(TOP_KEYS))
    if extra:
        return f"unexpected key {extra[0]!r} at $"
    verdict = answer["verdict"]
    if not (isinstance(verdict, str) and verdict in VERDICTS):
        return f"not one of {', '.join(VERDICTS)} at $.verdict"
    findings = answer["findings"]
    if not isinstance(findings, list):
        return "not an array at $.findings"
    for index, finding in enumerate(findings):
        problem = _finding_problem(finding, f"$.findings[{index}]")
        if problem is not None:
            return problem
    if not isinstance(answer["summary"], str):
        return "not a string at $.summary"
    return None


def reason(answer: object) -> Optional[str]:
    """Return the run's error reason when ``answer`` does not conform.

    :param answer: The parsed final answer; ``None`` when it was not JSON.
    :returns: The reason, or ``None`` when it conforms.
    """
    problem = check(answer)
    return None if problem is None else f"answer does not match the review schema: {problem}"
```

- [ ] **Step 4: Add the `answer_check` hook to `runner.classify`**

Change the signature and docstring:

```python
def classify(  # noqa: C901, PLR0911 - one flat decision ladder reads clearest
    result: RunResult,
    *,
    schema: bool,
    timeout_s: int,
    answer_check: Optional[Callable[[object], Optional[str]]] = None,
) -> Classified:
```

Add to the docstring, after `:param timeout_s:`:

```
    :param answer_check: With ``schema``, called with the parsed answer (``None``
        when it is not JSON); a returned reason makes the run ``error``. Without
        it, the v1 rule applies: the answer must parse as a JSON object.
```

Replace the `if schema:` block with:

```python
    if schema:
        try:
            parsed: object = json.loads(text)
        except (ValueError, RecursionError):
            parsed = None
        if answer_check is not None:
            problem = answer_check(parsed)
            if problem is not None:
                return Classified("error", problem, None, [], None, used)
        elif not isinstance(parsed, dict):
            reason = "agy's output is not a JSON object (schema-invalid)"
            return Classified("error", reason, None, [], None, used)
```

- [ ] **Step 5: Run the unit tests**

Run: `.venv/bin/python -m pytest -q tests/test_review_schema.py tests/test_runner_outcomes.py`
Expected: PASS.

- [ ] **Step 6: Write the failing CLI tests**

`FAKE_AGY` is a `str.format` template, so any literal brace in added code is doubled; the lines below contain none. In `tests/conftest.py`'s `FAKE_AGY` template, add `"custom"` to the tuple of modes that emit `init` (the `if mode in ("ok", "denied", ...)` line), and add this branch after the `elif mode == "badjson":` branch:

```python
elif mode == "custom":
    result(os.environ["FAKE_AGY_RESPONSE"])
```

Append to `tests/test_cli.py` (add `review_schema` to its `from agy_hp import ...` line and `from typing import Any` to the typing import):

```python
GOOD_REVIEW: dict[str, Any] = {
    "verdict": "needs-attention",
    "findings": [
        {
            "severity": "high",
            "title": "t",
            "file": "a.py",
            "line": 3,
            "issue": "i",
            "recommendation": "r",
        },
        {"severity": "low", "title": "t2", "issue": "i2", "recommendation": "r2"},
    ],
    "summary": "s",
}


@pytest.mark.usefixtures("fake_agy", "project")
def test_builtin_review_schema_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "custom")
    monkeypatch.setenv("FAKE_AGY_RESPONSE", json.dumps(GOOD_REVIEW))
    code, out = run_json(
        "ask", "--sealed", "--format", "json", "--schema", "builtin:review", "--", "hi"
    )
    assert (code, out["status"]) == (0, "ok")
    run_dir = Path(str(out["runDir"]))
    assert json.loads((run_dir / "schema.json").read_text()) == review_schema.SCHEMA
    argv = recorded(tmp_path)["argv"]
    assert isinstance(argv, list)
    assert argv[argv.index("--json-schema") + 1] == str(run_dir / "schema.json")


@pytest.mark.usefixtures("fake_agy", "project")
def test_builtin_review_schema_mismatch(monkeypatch: pytest.MonkeyPatch) -> None:
    bad = {**GOOD_REVIEW, "findings": [{**GOOD_REVIEW["findings"][0], "line": 0}]}
    monkeypatch.setenv("FAKE_AGY_MODE", "custom")
    monkeypatch.setenv("FAKE_AGY_RESPONSE", json.dumps(bad))
    code, out = run_json(
        "ask", "--sealed", "--format", "json", "--schema", "builtin:review", "--", "hi"
    )
    assert (code, out["status"]) == (5, "error")
    assert out["reason"] == (
        "answer does not match the review schema: less than 1 at $.findings[0].line"
    )


@pytest.mark.usefixtures("fake_agy")
def test_builtin_name_with_dot_slash_is_a_path(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (project / "builtin:review").write_text('{"type": "object"}')
    monkeypatch.chdir(project)
    monkeypatch.setenv("FAKE_AGY_MODE", "json")
    code, out = run_json(
        "ask", "--sealed", "--format", "json", "--schema", "./builtin:review", "--", "hi"
    )
    assert (code, out["status"]) == (0, "ok")
    snapshot = Path(str(out["runDir"])) / "schema.json"
    assert json.loads(snapshot.read_text()) == {"type": "object"}
```

- [ ] **Step 7: Run them to verify they fail**

Run: `.venv/bin/python -m pytest -q tests/test_cli.py -k builtin`
Expected: FAIL. `builtin:review` is read as a missing file (`usage-error`).

- [ ] **Step 8: Wire the schema into `cli.py`**

Add `review_schema` to the `from agy_hp import (...)` list, between `readcheck` and `runner`.

In `_execute`, replace:

```python
    if args.schema:
        schema = _read_bounded(args.schema, patterns, runner.PROMPT_CAP_BYTES)
```

with:

```python
    if args.schema == review_schema.NAME:
        schema = review_schema.schema_bytes()
    elif args.schema:
        schema = _read_bounded(args.schema, patterns, runner.PROMPT_CAP_BYTES)
```

In `_run_command`, replace the `classified = runner.classify(...)` line with:

```python
    check = review_schema.reason if args.schema == review_schema.NAME else None
    classified = runner.classify(
        run, schema=schema is not None, timeout_s=args.timeout, answer_check=check
    )
```

- [ ] **Step 9: Run the whole suite and the checks**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS.

Run separately: `ruff check .`, `ruff format --check .`, `mypy --python-executable .venv/bin/python`
Expected: no findings. If ruff reports `PLR0912` on `classify`, add it to the existing `noqa` list on its `def` line (adding it unprompted would trip `RUF100`). If ruff flags the long parametrize line in `test_finding_problems_in_fixed_order` (E501), let `ruff format` wrap it.

- [ ] **Step 10: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/review_schema.py plugins/agy-hp/lib/agy_hp/runner.py plugins/agy-hp/lib/agy_hp/cli.py tests/conftest.py tests/test_review_schema.py tests/test_runner_outcomes.py tests/test_cli.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: ship a review schema with a shape check"
```

---

### Task 3: Job records and the `status`, `wait` and `result` subcommands

**Risk tier:** high — durable-record reader and writer for job state.

**Depends on:** Task 2

**Files:**
- Create: `plugins/agy-hp/lib/agy_hp/jobs.py`
- Modify: `plugins/agy-hp/lib/agy_hp/contract.py` (`STATUS_EXIT`, new `CONTRACT_KEYS`)
- Modify: `plugins/agy-hp/lib/agy_hp/fsafe.py:79-99` (`read_private_file` gains `max_bytes`)
- Modify: `plugins/agy-hp/lib/agy_hp/runner.py:313-325` (`_proc_state` timeout, new `process_start`)
- Modify: `plugins/agy-hp/lib/agy_hp/cli.py` (imports, constants, `_parser`, new job command functions, `main`, `_dispatch`)
- Test: `tests/test_jobs.py`

**Interfaces:**
- Consumes: Task 1's `runner.DEFAULT_TIMEOUT_S`.
- Produces:
  - `contract.STATUS_EXIT["running"] == 7`; `contract.CONTRACT_KEYS: frozenset[str]`.
  - `fsafe.read_private_file(path: Path, max_bytes: Optional[int] = None) -> Optional[bytes]`.
  - `runner.process_start(pid: int, timeout_s: float) -> Optional[str]` (raises `subprocess.TimeoutExpired`, `OSError`).
  - `jobs.JOB_FILE`, `jobs.RESULT_FILE`, `jobs.LOCK_FILE`, `jobs.CANCEL_FILE`, `jobs.STDERR_FILE`, `jobs.JOB_ID_RE`, `jobs.LOST_REASON`, `jobs.MALFORMED_REASON`, `jobs.PS_TIMEOUT_S`, `jobs.COMMANDS`.
  - `jobs.NoSuchJob(Exception)`; `jobs.JobRecord(job_id: str, command: str, pid: int, pid_start: str, run_dir: Path)`; `jobs.JobState(state: str, result: dict[str, object])`.
  - `jobs.job_dir(job_id: str) -> Path`, `jobs.read_record(job_id: str) -> JobRecord`, `jobs.write_record(run_dir: Path, command: str, pid: int, pid_start: str) -> None`, `jobs.job_state(record: JobRecord, ps_timeout_s: float = PS_TIMEOUT_S) -> JobState`, `jobs.wait_all(records: list[JobRecord], budget_s: float) -> list[JobState]`, `jobs.list_entry(record: JobRecord, state: JobState) -> dict[str, object]`, `jobs.jobs_object(status: str, exit_code: int, reason: Optional[str], entries: list[dict[str, object]]) -> dict[str, object]`; private helpers `jobs._is_int(value: object) -> bool` and `jobs._real_user_dir(path: Path) -> bool` (Task 6 uses both).
  - `cli._LIST_COMMANDS`, `cli._JOB_COMMANDS`, `cli._ALWAYS_JSON`; `cli._emit_any(command: str, result: contract.Result, as_json: bool) -> int`; `cli._print_job_result(state: jobs.JobState) -> int`; `cli._job_command(args: argparse.Namespace) -> int`.
  - In `tests/test_jobs.py`: fixtures and helpers `sleeper`, `_start`, `_job`, `_running`, `_lost`, `_store`, `_main`, `_entries`, `_valid_record`, constant `WRONG_START` (Task 4 appends tests that use them).

**Mirror:** `tests/test_cli.py:367-380` for in-process `cli.main` tests; `tests/test_validated_records.py:46-60` for malformed-record cases.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_jobs.py`:

```python
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Optional, cast

import pytest

from agy_hp import cli, contract, fsafe, jobs, runner

if TYPE_CHECKING:
    from collections.abc import Iterator

WRONG_START = "Thu Jan  1 00:00:00 1970"
LIST_KEYS = {"status", "exitCode", "reason", "jobs"}


@pytest.fixture
def sleeper() -> Iterator[subprocess.Popen[bytes]]:
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    yield proc
    proc.kill()
    proc.wait()


def _start(pid: int) -> str:
    started = runner.process_start(pid, 5.0)
    assert started is not None
    return started


def _job(pid: int, pid_start: str) -> Path:
    run_dir = runner.create_run_dir()
    jobs.write_record(run_dir, "ask", pid, pid_start)
    return run_dir


def _running(proc: subprocess.Popen[bytes]) -> Path:
    return _job(proc.pid, _start(proc.pid))


def _lost() -> Path:
    # This process is alive, but the recorded start time is not its own.
    return _job(os.getpid(), WRONG_START)


def _store(run_dir: Path, status: str = "ok", sig: Optional[int] = None) -> dict[str, object]:
    obj = contract.to_json(contract.Result(status, run_dir=str(run_dir), signal_received=sig))
    fsafe.atomic_write(run_dir / jobs.RESULT_FILE, json.dumps(obj).encode())
    return obj


def _main(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, object]]:
    old = os.umask(0o022)
    os.umask(old)
    try:
        code = cli.main(list(args))
    finally:
        os.umask(old)  # cli.main sets umask 077 for the whole test process.
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1, lines
    out = json.loads(lines[0])
    assert isinstance(out, dict)
    assert out["exitCode"] == code
    return code, out


def _entries(out: dict[str, object]) -> list[dict[str, object]]:
    entries = out["jobs"]
    assert isinstance(entries, list)
    return cast("list[dict[str, object]]", entries)


def _valid_record(run_dir: Path, pid: int, pid_start: str) -> dict[str, object]:
    return {
        "schema": 1,
        "jobId": run_dir.name,
        "command": "ask",
        "pid": pid,
        "pidStart": pid_start,
        "createdAt": "2026-11-16T00:00:00Z",
    }


def test_running_is_status_7() -> None:
    assert contract.STATUS_EXIT["running"] == 7


def test_wait_defaults_to_540() -> None:
    assert cli._parser().parse_args(["wait", "x"]).timeout == 540


def test_status_lists_running_done_and_lost(
    sleeper: subprocess.Popen[bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    running, done, lost = _running(sleeper), _lost(), _lost()
    _store(done)
    code, out = _main(capsys, "status", running.name, done.name, lost.name)
    assert (code, set(out), out["status"], out["reason"]) == (0, LIST_KEYS, "ok", None)
    assert _entries(out) == [
        {"jobId": running.name, "state": "running", "result": None},
        {"jobId": done.name, "state": "done", "result": "ok"},
        {"jobId": lost.name, "state": "lost", "result": "error"},
    ]


def test_result_shapes(
    sleeper: subprocess.Popen[bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    running = _running(sleeper)
    code, out = _main(capsys, "result", running.name)
    assert (code, out["status"], out["runDir"], out["reason"]) == (7, "running", str(running), None)
    assert set(out) == contract.CONTRACT_KEYS

    done = _lost()
    stored = _store(done, "interrupted", 15)
    code, out = _main(capsys, "result", done.name)
    assert (code, out) == (143, stored)

    lost = _lost()
    code, out = _main(capsys, "result", lost.name)
    assert (code, out["status"], out["reason"]) == (5, "error", jobs.LOST_REASON)

    malformed = _lost()
    fsafe.write_new_file(malformed / jobs.RESULT_FILE, b"not json")
    code, out = _main(capsys, "result", malformed.name)
    assert (code, out["status"], out["reason"]) == (5, "error", jobs.MALFORMED_REASON)


@pytest.mark.parametrize(
    "stored",
    [
        {"status": "ok"},
        {**contract.to_json(contract.Result("ok")), "exitCode": 5},
        {**contract.to_json(contract.Result("ok")), "status": "running", "exitCode": 7},
        {**contract.to_json(contract.Result("ok")), "exitCode": True},
    ],
)
def test_invalid_result_objects_read_as_malformed(
    stored: dict[str, object], capsys: pytest.CaptureFixture[str]
) -> None:
    run_dir = _lost()
    fsafe.write_new_file(run_dir / jobs.RESULT_FILE, json.dumps(stored).encode())
    code, out = _main(capsys, "result", run_dir.name)
    assert (code, out["reason"]) == (5, jobs.MALFORMED_REASON)


def test_wait_budget_runs_out(
    sleeper: subprocess.Popen[bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    running = _running(sleeper)
    code, out = _main(capsys, "wait", running.name, "--timeout", "1")
    assert (code, out["status"]) == (7, "running")
    assert out["reason"] == "jobs still running after 1 s"
    assert _entries(out) == [{"jobId": running.name, "state": "running", "result": None}]


def test_wait_returns_when_done(
    sleeper: subprocess.Popen[bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    running = _running(sleeper)
    timer = threading.Timer(1.0, _store, args=(running,))
    timer.start()
    code, out = _main(capsys, "wait", running.name, "--timeout", "30")
    timer.join()
    assert (code, out["status"], _entries(out)[0]["result"]) == (0, "ok", "ok")


def test_wait_budget_bounds_hung_ps(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dirs = [_lost() for _ in range(3)]

    def hung(_pid: int, timeout_s: float) -> Optional[str]:
        time.sleep(timeout_s)
        raise subprocess.TimeoutExpired(cmd="ps", timeout=timeout_s)

    monkeypatch.setattr(runner, "process_start", hung)
    started = time.monotonic()
    code, out = _main(capsys, "wait", *(d.name for d in run_dirs), "--timeout", "1")
    # One 5 s ps timeout per job would take 15 s.
    assert time.monotonic() - started < 3
    assert (code, out["status"]) == (7, "running")
    assert [e["state"] for e in _entries(out)] == ["running"] * 3


@pytest.mark.parametrize(
    "job_id",
    [
        "../x",
        "/tmp/x",
        "20261116T184117Z-6f30344",
        "20261116T184117Z-6F30344F",
        "2026111\u0661T184117Z-6f30344f",  # ARABIC-INDIC DIGIT ONE
        "20261116T184117Z-6f30344f\n",
        "20261116T184117Z-6f30344f",
    ],
)
def test_bad_or_missing_ids_are_usage_errors(
    job_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = _main(capsys, "status", job_id)
    assert (code, set(out), out["status"], out["jobs"]) == (2, LIST_KEYS, "usage-error", [])
    code, out = _main(capsys, "result", job_id)
    assert (code, out["status"]) == (2, "usage-error")
    assert set(out) == contract.CONTRACT_KEYS


@pytest.mark.parametrize(
    "change",
    [
        {"schema": 2},
        {"schema": True},
        {"jobId": "20261116T000000Z-00000000"},
        {"command": "x"},
        {"pid": True},
        {"pid": "12"},
        {"pid": 1},
        {"pidStart": ""},
        {"createdAt": 0},
        {"extra": 1},
        {"pid": None},
    ],
)
def test_invalid_records_are_not_jobs(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    change: dict[str, object],
) -> None:
    run_dir = runner.create_run_dir()
    record = {**_valid_record(run_dir, sleeper.pid, _start(sleeper.pid)), **change}
    if change == {"pid": None}:
        del record["pid"]  # The missing-key case.
    fsafe.write_new_file(run_dir / jobs.JOB_FILE, json.dumps(record).encode())
    code, out = _main(capsys, "status", run_dir.name)
    assert (code, out["reason"]) == (2, f"invalid job record: {run_dir.name}")
    assert sleeper.poll() is None


@pytest.mark.parametrize("kind", ["symlink", "group-readable", "oversized"])
def test_unsafe_record_files_are_not_jobs(
    sleeper: subprocess.Popen[bytes], capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    run_dir = runner.create_run_dir()
    body = json.dumps(_valid_record(run_dir, sleeper.pid, _start(sleeper.pid)))
    target = run_dir / jobs.JOB_FILE
    if kind == "symlink":
        real = run_dir / "real.json"
        fsafe.write_new_file(real, body.encode())
        target.symlink_to(real)
    elif kind == "group-readable":
        fsafe.write_new_file(target, body.encode())
        target.chmod(0o640)
    else:
        fsafe.write_new_file(target, (body + " " * 5000).encode())
    code, out = _main(capsys, "status", run_dir.name)
    assert (code, out["reason"]) == (2, f"invalid job record: {run_dir.name}")


def test_status_interrupt_keeps_the_list_shape(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _lost()

    def interrupting(_record: jobs.JobRecord, _ps_timeout_s: float = 5.0) -> jobs.JobState:
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(5)  # The handler raises during this sleep.
        raise AssertionError("not reached")

    monkeypatch.setattr(jobs, "job_state", interrupting)
    code, out = _main(capsys, "status", run_dir.name)
    assert (code, set(out), out["status"], out["jobs"]) == (143, LIST_KEYS, "interrupted", [])


def test_hung_ps_means_running(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = _lost()

    def hung(_pid: int, timeout_s: float) -> Optional[str]:
        raise subprocess.TimeoutExpired(cmd="ps", timeout=timeout_s)

    monkeypatch.setattr(runner, "process_start", hung)
    code, out = _main(capsys, "status", run_dir.name)
    assert (code, _entries(out)[0]["state"]) == (0, "running")


def test_process_start_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "bin" / "ps"
    fake.parent.mkdir()
    # exec, so the timeout kills the process holding the output pipe.
    fake.write_text("#!/bin/sh\nexec sleep 30\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ['PATH']}")
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        runner.process_start(os.getpid(), 0.5)
    assert time.monotonic() - started < 10


def test_read_private_file_size_limit(tmp_path: Path) -> None:
    path = tmp_path / "f"
    fsafe.write_new_file(path, b"x" * 10)
    assert fsafe.read_private_file(path, max_bytes=10) == b"x" * 10
    with pytest.raises(fsafe.UnsafePathError):
        fsafe.read_private_file(path, max_bytes=9)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest -q tests/test_jobs.py`
Expected: FAIL with `ImportError: cannot import name 'jobs'`.

- [ ] **Step 3: Extend `contract.py`**

Add `"running": 7,` to `STATUS_EXIT` after `"blocked-by-claude": 6,`, and below `TEXT_INLINE_MAX` add:

```python
# Every key of the --format json object (spec "Output").
CONTRACT_KEYS: frozenset[str] = frozenset(
    {
        "status",
        "exitCode",
        "reason",
        "profile",
        "model",
        "agyPath",
        "agyVersion",
        "denials",
        "toolsUsed",
        "restricted",
        "runDir",
        "resultPath",
        "text",
    }
)
```

- [ ] **Step 4: Add the size limit to `fsafe.read_private_file`**

Replace the function with:

```python
def read_private_file(path: Path, max_bytes: Optional[int] = None) -> Optional[bytes]:
    """Read a regular, user-owned file whose mode grants nothing to others.

    :param path: File to read.
    :param max_bytes: When set, refuse a file larger than this many bytes.
    :returns: The content, or ``None`` if the file does not exist.
    :raises UnsafePathError: If the file is a symlink, not regular, owned by
        another user, readable or writable by group or others, or too large.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as exc:
        msg = f"{path} is a symlink or cannot be opened"
        raise UnsafePathError(msg) from exc
    too_large = f"{path} is larger than {max_bytes} bytes"
    with os.fdopen(fd, "rb") as fh:
        st = os.fstat(fh.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            msg = f"{path} is not a private regular file"
            raise UnsafePathError(msg)
        if max_bytes is None:
            return fh.read()
        if st.st_size > max_bytes:
            raise UnsafePathError(too_large)
        # Read one byte past the limit: the file may have grown since fstat.
        data = fh.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise UnsafePathError(too_large)
        return data
```


- [ ] **Step 5: Bound the `ps` query in `runner.py`**

Replace `_proc_state` with the version below, and add `process_start` after it:

```python
def _proc_state(pid: int, timeout_s: Optional[float] = None) -> Optional[tuple[str, str]]:
    """Return ``(stat, lstart)`` for ``pid``, or ``None`` if it is gone.

    v1 call sites pass no timeout and keep their behaviour; job code bounds it.
    """
    proc = subprocess.run(
        ["ps", "-o", "stat=,lstart=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout_s,
    )
    line = proc.stdout.strip()
    if proc.returncode != 0 or not line:
        return None
    state, _, lstart = line.partition(" ")
    return state, _normalize(lstart)


def process_start(pid: int, timeout_s: float) -> Optional[str]:
    """Return ``pid``'s start time as ``ps`` reports it, or ``None`` if it is gone.

    A zombie counts as gone: it can no longer act on a job.

    :param pid: Process id.
    :param timeout_s: Upper bound for the ``ps`` query.
    :returns: The normalised start time, or ``None``.
    :raises subprocess.TimeoutExpired: If ``ps`` does not finish in time.
    :raises OSError: If ``ps`` cannot be started.
    """
    state = _proc_state(pid, timeout_s)
    if state is None or state[0].startswith("Z"):
        return None
    return state[1]
```

- [ ] **Step 6: Create `jobs.py`**

```python
"""Detached job records: ids, validation and state.

A job is its run directory. The launcher writes ``job.json`` once the worker
is ready, and the worker writes ``job-result.json`` when it finishes; that
file's presence is what makes a job done (spec "Detached jobs").
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from agy_hp import contract, fsafe, runner

JOB_FILE = "job.json"
RESULT_FILE = "job-result.json"
LOCK_FILE = "job.lock"
CANCEL_FILE = "job.cancel"
STDERR_FILE = "job-stderr.txt"
JOB_MAX_BYTES = 4 * 1024
RESULT_MAX_BYTES = 1024 * 1024
PS_TIMEOUT_S = 5.0
POLL_S = 0.5
COMMANDS = ("ask", "review")
# [0-9] rather than \d, which also matches non-ASCII digits.
JOB_ID_RE = re.compile(r"[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}")
LOST_REASON = "the job's wrapper exited without a result"
MALFORMED_REASON = "the job's result file is malformed"
_JOB_KEYS = frozenset({"schema", "jobId", "command", "pid", "pidStart", "createdAt"})


class NoSuchJob(Exception):  # noqa: N818 - contract name, not an error suffix
    """A job id that names no valid job; reported as ``usage-error``."""


@dataclass(frozen=True)
class JobRecord:
    """A validated ``job.json``."""

    job_id: str
    command: str
    pid: int
    pid_start: str
    run_dir: Path


@dataclass(frozen=True)
class JobState:
    """A job's state (``running``, ``done`` or ``lost``) and its result object."""

    state: str
    result: dict[str, object]


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _real_user_dir(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()


def job_dir(job_id: str) -> Path:
    """Return the run directory a job id names, without touching the disk.

    :param job_id: The id printed at launch.
    :returns: The directory path.
    :raises NoSuchJob: If ``job_id`` does not match the job id pattern.
    """
    if not JOB_ID_RE.fullmatch(job_id):
        msg = f"not a job id: {job_id}"
        raise NoSuchJob(msg)
    return runner.runs_root() / job_id


def _parse_record(raw: bytes, job_id: str, run_dir: Path) -> Optional[JobRecord]:
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or set(data) != _JOB_KEYS:
        return None
    pid, pid_start = data["pid"], data["pidStart"]
    valid = (
        _is_int(data["schema"])
        and data["schema"] == 1
        and data["jobId"] == job_id
        and data["command"] in COMMANDS
        and _is_int(pid)
        and pid > 1
        and isinstance(pid_start, str)
        and bool(pid_start)
        and isinstance(data["createdAt"], str)
    )
    return JobRecord(job_id, data["command"], pid, pid_start, run_dir) if valid else None


def read_record(job_id: str) -> JobRecord:
    """Read and validate a job's ``job.json``.

    :param job_id: The id printed at launch.
    :returns: The record.
    :raises NoSuchJob: If the id, directory or record is missing or invalid.
    """
    path = job_dir(job_id)
    missing = f"no such job: {job_id}"
    if not (_real_user_dir(runner.runs_root()) and _real_user_dir(path)):
        raise NoSuchJob(missing)
    invalid = f"invalid job record: {job_id}"
    try:
        raw = fsafe.read_private_file(path / JOB_FILE, max_bytes=JOB_MAX_BYTES)
    except (fsafe.UnsafePathError, OSError) as exc:
        raise NoSuchJob(invalid) from exc
    if raw is None:
        raise NoSuchJob(missing)
    record = _parse_record(raw, job_id, path)
    if record is None:
        raise NoSuchJob(invalid)
    return record


def write_record(run_dir: Path, command: str, pid: int, pid_start: str) -> None:
    """Write ``job.json`` atomically and privately.

    :param run_dir: The job's run directory.
    :param command: ``ask`` or ``review``.
    :param pid: The worker's PID.
    :param pid_start: The worker's start time from :func:`runner.process_start`.
    """
    data = {
        "schema": 1,
        "jobId": run_dir.name,
        "command": command,
        "pid": pid,
        "pidStart": pid_start,
        "createdAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    fsafe.atomic_write(run_dir / JOB_FILE, (json.dumps(data) + "\n").encode())


def _valid_exit(status: object, code: object) -> bool:
    if not _is_int(code) or not isinstance(status, str) or status == "running":
        return False
    if status == "interrupted":
        return code in contract.SIGNAL_EXIT.values()
    return contract.STATUS_EXIT.get(status) == code


def _read_result(run_dir: Path) -> tuple[bool, Optional[dict[str, object]]]:
    """Return ``(present, result)``; ``result`` is ``None`` when present but malformed."""
    try:
        raw = fsafe.read_private_file(run_dir / RESULT_FILE, max_bytes=RESULT_MAX_BYTES)
    except (fsafe.UnsafePathError, OSError):
        return True, None
    if raw is None:
        return False, None
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return True, None
    if (
        not isinstance(data, dict)
        or not contract.CONTRACT_KEYS <= set(data)
        or not _valid_exit(data["status"], data["exitCode"])
    ):
        return True, None
    return True, data


def _synthetic(status: str, run_dir: Path, reason: Optional[str]) -> dict[str, object]:
    return contract.to_json(contract.Result(status, reason=reason, run_dir=str(run_dir)))


def job_state(record: JobRecord, ps_timeout_s: float = PS_TIMEOUT_S) -> JobState:
    """Work out a job's state from its files and its worker's process.

    :param record: A validated record.
    :param ps_timeout_s: Upper bound for the ``ps`` query; at 0 or below no
        query runs and a job without a result counts as running.
    :returns: The state; ``result`` is the stored object for a valid
        ``done`` job, otherwise a synthesised contract object.
    """
    present, stored = _read_result(record.run_dir)
    if not present:
        # Without the start time the reader cannot claim the job is lost,
        # which is final, so an unknown start time counts as running.
        started: Optional[str] = record.pid_start
        if ps_timeout_s > 0:
            try:
                started = runner.process_start(record.pid, ps_timeout_s)
            except (subprocess.TimeoutExpired, OSError):
                started = record.pid_start
        if started == record.pid_start:
            return JobState("running", _synthetic("running", record.run_dir, None))
        # The worker may have finished between the two reads.
        present, stored = _read_result(record.run_dir)
        if not present:
            return JobState("lost", _synthetic("error", record.run_dir, LOST_REASON))
    if stored is None:
        return JobState("done", _synthetic("error", record.run_dir, MALFORMED_REASON))
    return JobState("done", stored)


def wait_all(records: list[JobRecord], budget_s: float) -> list[JobState]:
    """Poll until no job is running or ``budget_s`` seconds pass.

    Each ``ps`` query is capped by the time left, so the whole wait stays
    within the budget plus local file reads, however many jobs there are.

    :param records: The jobs to watch.
    :param budget_s: The longest wait.
    :returns: The last state of each job, in order.
    """
    deadline = time.monotonic() + budget_s
    while True:
        states = [
            job_state(r, min(PS_TIMEOUT_S, deadline - time.monotonic())) for r in records
        ]
        remaining = deadline - time.monotonic()
        if all(s.state != "running" for s in states) or remaining <= 0:
            return states
        time.sleep(min(POLL_S, remaining))


def list_entry(record: JobRecord, state: JobState) -> dict[str, object]:
    """Return one ``jobs`` entry of the ``status``/``wait`` object.

    :param record: The job.
    :param state: Its state.
    :returns: ``{"jobId", "state", "result"}``.
    """
    result = None if state.state == "running" else state.result["status"]
    return {"jobId": record.job_id, "state": state.state, "result": result}


def jobs_object(
    status: str, exit_code: int, reason: Optional[str], entries: list[dict[str, object]]
) -> dict[str, object]:
    """Return the ``status``/``wait`` output object.

    :param status: ``ok``, ``running``, ``usage-error`` or ``interrupted``.
    :param exit_code: The process exit code.
    :param reason: Why the status is not ``ok``, or ``None``.
    :param entries: One :func:`list_entry` per job; empty on errors.
    :returns: The object with exactly ``status``, ``exitCode``, ``reason``, ``jobs``.
    """
    return {"status": status, "exitCode": exit_code, "reason": reason, "jobs": entries}
```

- [ ] **Step 7: Add the subcommands to `cli.py`**

Add `jobs` to the `from agy_hp import (...)` list (after `guards`). Below `TIMEOUT_HELP`, add:

```python
_LIST_COMMANDS = ("status", "wait")
_JOB_COMMANDS = ("status", "wait", "result")
_ALWAYS_JSON = ("preflight", "validate", "status", "wait", "result", "cancel")
```

(`cancel` is listed now so Task 4 only has to add its parser.)

In `_parser`, after the `for name in ("preflight", "validate"):` loop, add:

```python
    for name in _JOB_COMMANDS:
        sp = sub.add_parser(name, allow_abbrev=False)
        # Accepted and ignored: job commands always print JSON.
        sp.add_argument("--format", choices=("text", "json"), default="json")
        if name in _LIST_COMMANDS:
            sp.add_argument("jobs", nargs="+")
        else:
            sp.add_argument("job")
        if name == "wait":
            sp.add_argument(
                "--timeout",
                type=int,
                default=runner.DEFAULT_TIMEOUT_S,
                help="seconds to wait, 1 to 86400 (default %(default)s)",
            )
```

After `_fail`, add:

```python
def _emit_any(command: str, result: contract.Result, as_json: bool) -> int:
    """Emit ``result`` in the output shape of ``command``."""
    if command in _LIST_COMMANDS:
        _print_final(jobs.jobs_object(result.status, result.exit_code, result.reason, []))
        return result.exit_code
    return _emit(result, as_json)
```

After `_overlay`, add:

```python
def _print_jobs(
    records: list[jobs.JobRecord], states: list[jobs.JobState], budget_reason: Optional[str]
) -> int:
    running = any(s.state == "running" for s in states)
    status, reason = ("running", budget_reason) if running and budget_reason else ("ok", None)
    code = contract.STATUS_EXIT[status]
    entries = [jobs.list_entry(r, s) for r, s in zip(records, states)]
    _print_final(jobs.jobs_object(status, code, reason, entries))
    return code


def _print_job_result(state: jobs.JobState) -> int:
    _print_final(state.result)
    code = state.result["exitCode"]
    return code if isinstance(code, int) else contract.STATUS_EXIT["error"]


def _job_command(args: argparse.Namespace) -> int:
    ids: list[str] = args.jobs if args.command in _LIST_COMMANDS else [args.job]
    try:
        if args.command == "wait" and not 1 <= args.timeout <= runner.MAX_TIMEOUT_S:
            msg = f"--timeout must be between 1 and {runner.MAX_TIMEOUT_S} seconds"
            raise UsageError(msg)
        records = [jobs.read_record(i) for i in ids]
    except (UsageError, jobs.NoSuchJob) as exc:
        failed = contract.Result("usage-error", reason=str(exc))
        return _emit_any(args.command, failed, True)
    if args.command == "status":
        return _print_jobs(records, [jobs.job_state(r) for r in records], None)
    if args.command == "wait":
        states = jobs.wait_all(records, args.timeout)
        return _print_jobs(records, states, f"jobs still running after {args.timeout} s")
    return _print_job_result(jobs.job_state(records[0]))
```

In `main`, replace the `as_json` line and its comment with:

```python
    command = argv[0] if argv else ""
    # These always print JSON, even for their own usage errors.
    as_json = contract.wants_json(argv) or command in _ALWAYS_JSON
```

and in both `except` handlers replace `return _emit(state, as_json)` with `return _emit_any(command, state, as_json)`, so an interrupted `status` or `wait` keeps its own object shape.

In `_dispatch`, replace the usage-error return with:

```python
    except UsageError as exc:
        failed = contract.Result("usage-error", reason=str(exc))
        return _emit_any(argv[0] if argv else "", failed, as_json)
```

and add, after the `if args.command == "overlay":` branch:

```python
    if args.command in _JOB_COMMANDS:
        return _job_command(args)
```

- [ ] **Step 8: Run the new tests and the whole suite**

Run: `.venv/bin/python -m pytest -q tests/test_jobs.py`
Expected: PASS. `test_wait_budget_runs_out` and `test_wait_budget_bounds_hung_ps` take about 1 s each.

Run: `.venv/bin/python -m pytest -q`
Expected: PASS.

Run separately: `ruff check .`, `ruff format --check .`, `mypy --python-executable .venv/bin/python`
Expected: no findings.

- [ ] **Step 9: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/jobs.py plugins/agy-hp/lib/agy_hp/contract.py plugins/agy-hp/lib/agy_hp/fsafe.py plugins/agy-hp/lib/agy_hp/runner.py plugins/agy-hp/lib/agy_hp/cli.py tests/test_jobs.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: add job records and the status, wait and result subcommands"
```

---

### Task 4: The `cancel` subcommand

**Risk tier:** high — writes the cancel request record and owns the commit point that decides how an interrupt is reported.

**Depends on:** Task 3

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/jobs.py` (add `request_cancel`, `cancel_requested`)
- Modify: `plugins/agy-hp/lib/agy_hp/cli.py` (constants, `_JOB_COMMANDS`, new `_cancel`, `_job_command`)
- Test: `tests/test_jobs.py` (append)

**Interfaces:**
- Consumes: Task 3's `jobs.JobRecord`, `jobs.job_state`, `jobs.wait_all`, `jobs.CANCEL_FILE`, `jobs.LOST_REASON`, `cli._print_job_result`, `cli._job_command`, `cli._JOB_COMMANDS`, and the `tests/test_jobs.py` helpers `sleeper`, `_start`, `_running`, `_lost`, `_store`, `_main`, `_valid_record`.
- Produces: `jobs.request_cancel(record: JobRecord) -> None`; `jobs.cancel_requested(run_dir: Path) -> bool`; `cli.CANCEL_WAIT_S = 15.0`; `cli._SIGNALS: set[signal.Signals]` (Task 6 blocks the same set).

**Mirror:** `plugins/agy-hp/lib/agy_hp/runner.py:211-219` for the signal-blocked commit.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_jobs.py`:

```python
def test_cancel_creates_a_request_and_signals_nothing(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "CANCEL_WAIT_S", 0.5)
    running = _running(sleeper)
    code, out = _main(capsys, "cancel", running.name)
    assert (code, out["status"]) == (7, "running")
    assert set(out) == contract.CONTRACT_KEYS
    assert (running / jobs.CANCEL_FILE).exists()
    # The sleeper keeps the default SIGTERM action, so any signal would end it.
    assert sleeper.poll() is None


def test_cancel_twice_reuses_the_request(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "CANCEL_WAIT_S", 0.5)
    running = _running(sleeper)
    assert _main(capsys, "cancel", running.name)[0] == 7
    assert _main(capsys, "cancel", running.name)[0] == 7


def test_cancel_prints_the_result_the_worker_publishes(
    sleeper: subprocess.Popen[bytes], capsys: pytest.CaptureFixture[str]
) -> None:
    running = _running(sleeper)

    def worker() -> None:
        deadline = time.monotonic() + 10
        while not (running / jobs.CANCEL_FILE).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        _store(running, "interrupted", 15)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    code, out = _main(capsys, "cancel", running.name)
    thread.join(timeout=10)
    assert (code, out["status"]) == (143, "interrupted")


def test_cancel_on_finished_jobs_creates_nothing(capsys: pytest.CaptureFixture[str]) -> None:
    done = _lost()
    stored = _store(done)
    assert _main(capsys, "cancel", done.name) == (0, stored)
    lost = _lost()
    code, out = _main(capsys, "cancel", lost.name)
    assert (code, out["reason"]) == (5, jobs.LOST_REASON)
    assert not (done / jobs.CANCEL_FILE).exists()
    assert not (lost / jobs.CANCEL_FILE).exists()


@pytest.mark.parametrize("change", [{"schema": 2}, {"pid": True}, {"extra": 1}])
def test_cancel_refuses_invalid_records(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    change: dict[str, object],
) -> None:
    run_dir = runner.create_run_dir()
    record = {**_valid_record(run_dir, sleeper.pid, _start(sleeper.pid)), **change}
    fsafe.write_new_file(run_dir / jobs.JOB_FILE, json.dumps(record).encode())
    code, out = _main(capsys, "cancel", run_dir.name)
    assert (code, out["reason"]) == (2, f"invalid job record: {run_dir.name}")
    assert set(out) == contract.CONTRACT_KEYS
    assert not (run_dir / jobs.CANCEL_FILE).exists()
    assert sleeper.poll() is None


def test_interrupt_before_commit_leaves_the_job(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running = _running(sleeper)
    real = jobs.job_state

    def interrupting(record: jobs.JobRecord, ps_timeout_s: float = 5.0) -> jobs.JobState:
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(5)  # The handler raises during this sleep.
        return real(record, ps_timeout_s)

    monkeypatch.setattr(jobs, "job_state", interrupting)
    code, out = _main(capsys, "cancel", running.name)
    assert (code, out["status"], out["reason"]) == (
        130,
        "interrupted",
        "the wrapper received signal 2",
    )
    assert not (running / jobs.CANCEL_FILE).exists()


def test_interrupt_after_commit_names_the_request(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running = _running(sleeper)

    def interrupting(_records: list[jobs.JobRecord], _budget: float) -> list[jobs.JobState]:
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(5)
        raise AssertionError("not reached")

    monkeypatch.setattr(jobs, "wait_all", interrupting)
    code, out = _main(capsys, "cancel", running.name)
    assert (code, out["status"]) == (130, "interrupted")
    assert out["reason"] == (
        f"cancel was requested for job {running.name}; it may still be terminating"
    )
    assert out["runDir"] == str(running)
    assert (running / jobs.CANCEL_FILE).exists()


def test_interrupt_before_printing_names_the_request(
    sleeper: subprocess.Popen[bytes],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "CANCEL_WAIT_S", 0.5)
    running = _running(sleeper)
    real = cli._print_job_result

    def interrupting(state: jobs.JobState) -> int:
        # After wait_all returned, before the final line is printed.
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(5)
        return real(state)

    monkeypatch.setattr(cli, "_print_job_result", interrupting)
    code, out = _main(capsys, "cancel", running.name)
    assert (code, out["status"]) == (143, "interrupted")
    assert out["reason"] == (
        f"cancel was requested for job {running.name}; it may still be terminating"
    )


def test_any_entry_named_job_cancel_counts(tmp_path: Path) -> None:
    assert not jobs.cancel_requested(tmp_path)
    (tmp_path / jobs.CANCEL_FILE).symlink_to(tmp_path / "missing")
    assert jobs.cancel_requested(tmp_path)
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest -q tests/test_jobs.py -k "cancel or commit"`
Expected: FAIL. `cancel` is not a subcommand yet (`usage-error`), and `jobs.cancel_requested` does not exist.

- [ ] **Step 3: Add the request functions to `jobs.py`**

Add after `wait_all`:

```python
def request_cancel(record: JobRecord) -> None:
    """Create ``job.cancel``; an existing entry means it was already requested.

    Nothing here signals a process: the worker, which owns agy, acts on the
    file (spec decision "Cancel by request file").

    :param record: The job.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        fd = os.open(record.run_dir / CANCEL_FILE, flags, 0o600)
    except FileExistsError:
        return
    os.close(fd)


def cancel_requested(run_dir: Path) -> bool:
    """Report whether a cancel was requested; any entry by that name counts.

    :param run_dir: The job's run directory.
    :returns: ``True`` when ``job.cancel`` exists, even as a dangling symlink.
    """
    return os.path.lexists(run_dir / CANCEL_FILE)
```

Also change the module docstring's last sentence to: "that file's presence is what makes a job done, and ``cancel`` asks the worker to stop by creating ``job.cancel`` (spec "Detached jobs")."

- [ ] **Step 4: Add `cancel` to `cli.py`**

Change `_JOB_COMMANDS` to `("status", "wait", "result", "cancel")`, and add below it:

```python
CANCEL_WAIT_S = 15.0
_SIGNALS = {signal.SIGINT, signal.SIGTERM}
```

After `_print_job_result`, add:

```python
def _cancel(record: jobs.JobRecord) -> int:
    state = jobs.job_state(record)
    if state.state != "running":
        return _print_job_result(state)
    committed = False
    try:
        # Signals are held while the request is created, so an interrupt is
        # reported against what really happened: no request yet, or one.
        held = signal.pthread_sigmask(signal.SIG_BLOCK, _SIGNALS)
        try:
            jobs.request_cancel(record)
            committed = True
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, held)
        state = jobs.wait_all([record], CANCEL_WAIT_S)[0]
        # Printing stays inside the try: until _print_final ignores signals,
        # an interrupt must still get the commit-point reason.
        return _print_job_result(state)
    except _Signalled as sig:
        if not committed:
            raise
        _ignore_signals()
        reason = f"cancel was requested for job {record.job_id}; it may still be terminating"
        out = contract.Result(
            "interrupted", reason=reason, run_dir=str(record.run_dir), signal_received=sig.signum
        )
        return _emit(out, True)
```

`_Signalled` is defined further down in `cli.py`; the `except` clause looks it up at run time, so the order is fine.

In `_job_command`, replace the final `return _print_job_result(jobs.job_state(records[0]))` with:

```python
    if args.command == "result":
        return _print_job_result(jobs.job_state(records[0]))
    return _cancel(records[0])
```

- [ ] **Step 5: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q tests/test_jobs.py`
Expected: PASS.

Run: `.venv/bin/python -m pytest -q`
Expected: PASS.

Run separately: `ruff check .`, `ruff format --check .`, `mypy --python-executable .venv/bin/python`
Expected: no findings.

- [ ] **Step 6: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/jobs.py plugins/agy-hp/lib/agy_hp/cli.py tests/test_jobs.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: add the cancel subcommand as a request file"
```

---

### Task 5: Runner support for a given run directory and cancel requests

**Risk tier:** high — changes the process-lifecycle wait loop that terminates agy.

**Depends on:** Task 4

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/runner.py` (`RunRequest`, `ProcessOutcome`, `run_agy`, `_run_process`, `classify`)
- Test: `tests/test_runner_lifecycle.py`, `tests/test_runner_outcomes.py`

**Interfaces:**
- Consumes: Task 2's `classify(..., answer_check=...)` signature. Nothing from Tasks 3 and 4: the hook is a plain callable, and Task 6 passes `jobs.cancel_requested` into it.
- Produces: `RunRequest.run_dir: Optional[Path] = None`, `RunRequest.cancel_requested: Optional[Callable[[], bool]] = None`; `ProcessOutcome.cancelled: bool = False`; `_run_process(argv, cwd, run_dir, watchdog_s, cancel_requested: Optional[Callable[[], bool]] = None) -> ProcessOutcome`; `classify` reports reason `"the job was cancelled"` for a cancelled outcome.

**Mirror:** `tests/test_runner_lifecycle.py:155-188` (`test_timeout_terminates_descendants`, `test_signal_terminates_descendants`).

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_runner_lifecycle.py`:

```python
def test_cancel_before_start_never_runs_agy(fake_agy: Path, tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    outcome = runner._run_process(
        [str(fake_agy)], tmp_path, run_dir, 30.0, cancel_requested=lambda: True
    )
    assert (outcome.returncode, outcome.signal_received, outcome.cancelled) == (
        None,
        signal.SIGTERM,
        True,
    )
    assert not outcome.timed_out
    assert not (tmp_path / "record.json").exists()


def test_cancel_during_run_terminates_the_tree(
    fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "child-setsid")
    pidfile = tmp_path / "pids"
    monkeypatch.setenv("FAKE_AGY_PIDFILE", str(pidfile))
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    flag = tmp_path / "cancel"

    def cancel_when_running() -> None:
        _wait_for_pids(pidfile)
        flag.touch()

    thread = threading.Thread(target=cancel_when_running, daemon=True)
    thread.start()
    outcome = runner._run_process(
        [str(fake_agy)], tmp_path, run_dir, 60.0, cancel_requested=flag.exists
    )
    thread.join(timeout=20)
    assert (outcome.signal_received, outcome.cancelled, outcome.timed_out) == (
        signal.SIGTERM,
        True,
        False,
    )
    assert _all_gone(_wait_for_pids(pidfile))


def test_finished_agy_ignores_a_late_request(fake_agy: Path, tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    outcome = runner._run_process([str(fake_agy)], tmp_path, run_dir, 30.0, cancel_requested=None)
    assert (outcome.returncode, outcome.cancelled) == (0, False)


def test_run_agy_uses_a_given_run_dir(fake_agy: Path, tmp_path: Path) -> None:
    given = runner.create_run_dir()
    seen: list[Path] = []
    result = runner.run_agy(_request(fake_agy, tmp_path, run_dir=given, on_run_dir=seen.append))
    assert (result.run_dir, seen) == (given, [given])
    assert (given / "prompt.md").exists()
    assert [p.name for p in runner.runs_root().iterdir()] == [given.name]
```

Append to `tests/test_runner_outcomes.py` (add `import dataclasses` to its imports):

```python
def test_cancelled_run_names_the_cancel(tmp_path: Path) -> None:
    result = _result(tmp_path, rc=None, sig=15)
    outcome = dataclasses.replace(result.outcome, cancelled=True)
    cancelled = dataclasses.replace(result, outcome=outcome)
    c = runner.classify(cancelled, schema=False, timeout_s=600)
    assert (c.status, c.reason, c.signal_received) == ("interrupted", "the job was cancelled", 15)
    plain = runner.classify(result, schema=False, timeout_s=600)
    assert plain.reason == "the wrapper received signal 15; agy was terminated"
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest -q tests/test_runner_lifecycle.py tests/test_runner_outcomes.py -k "cancel or given_run_dir or late_request"`
Expected: FAIL with `TypeError` on the unknown `cancel_requested`, `run_dir` and `cancelled` keywords.

- [ ] **Step 3: Extend the dataclasses**

In `RunRequest`, after `on_run_dir`, add:

```python
    # Set by a job's worker: the run directory the launcher created, and the
    # check for a cancel request (spec "Detached jobs").
    run_dir: Optional[Path] = None
    cancel_requested: Optional[Callable[[], bool]] = None
```

In `ProcessOutcome`, after `elapsed_s`, add:

```python
    # True when the termination came from a cancel request, not a signal.
    cancelled: bool = False
```

- [ ] **Step 4: Use a given run directory in `run_agy`**

Replace `run_dir = create_run_dir()` inside the `pthread_sigmask` block with:

```python
        run_dir = req.run_dir if req.run_dir is not None else create_run_dir()
```

and pass the hook on in the `_run_process` call:

```python
    outcome = _run_process(
        argv, req.workdir, run_dir, req.timeout_s + WATCHDOG_GRACE_S, req.cancel_requested
    )
```

- [ ] **Step 5: Act on cancel requests in `_run_process`**

Change the signature to:

```python
def _run_process(
    argv: list[str],
    cwd: Path,
    run_dir: Path,
    watchdog_s: float,
    cancel_requested: Optional[Callable[[], bool]] = None,
) -> ProcessOutcome:
```

Add to the docstring: "A cancel request found before agy starts keeps it from starting; one found while it runs acts exactly like a SIGTERM recorded at that moment. Once agy has exited, requests are no longer read."

Replace the body from `pending: list[int] = []` through the final `return ProcessOutcome(...)` of the `try` block with:

```python
    pending: list[int] = []
    cancelled = False
    start = time.monotonic()
    try:
        for sig in previous:
            signal.signal(sig, lambda signum, _frame: pending.append(signum))
        if cancel_requested is not None and cancel_requested():
            return ProcessOutcome(None, False, signal.SIGTERM, 0.0, cancelled=True)
        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=out_fd,
            stderr=err_fd,
            start_new_session=True,
        )
        deadline = time.monotonic() + watchdog_s
        while not pending and proc.returncode is None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=min(WAIT_SLICE_S, remaining))
            if (
                proc.returncode is None
                and not pending
                and cancel_requested is not None
                and cancel_requested()
            ):
                cancelled = True
                pending.append(signal.SIGTERM)
        if not pending and proc.returncode is not None:
            return ProcessOutcome(proc.returncode, False, None, time.monotonic() - start)
        _ignore_signals()
        # A signal recorded up to this point wins over the timeout; any later
        # one is ignored like a second Ctrl-C.
        # A cancel is only recorded while nothing is pending, so when
        # ``cancelled`` is set its SIGTERM is pending[0].
        received = pending[0] if pending else None
        pending.clear()
        # A reaped agy is not signalled: its PID and group id may be reused.
        if proc.returncode is None:
            terminate_tree(proc)
        return ProcessOutcome(
            proc.returncode,
            received is None,
            received,
            time.monotonic() - start,
            cancelled=cancelled,
        )
```

Leave the `finally:` block unchanged.

- [ ] **Step 6: Name cancelled runs in `classify`**

Replace the first branch of `classify` with:

```python
    if outcome.signal_received is not None:
        if outcome.cancelled:
            reason = "the job was cancelled"
        else:
            reason = f"the wrapper received signal {outcome.signal_received}; agy was terminated"
        return Classified("interrupted", reason, None, [], outcome.signal_received, used)
```

- [ ] **Step 7: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q`
Expected: PASS.

Run separately: `ruff check .`, `ruff format --check .`, `mypy --python-executable .venv/bin/python`
Expected: no findings. If ruff reports `C901` or `PLR0912` on `_run_process`, add only the reported codes as `# noqa: <codes> - the lifecycle reads clearest as one function` on its `def` line, matching the `classify` precedent; likewise add `PLR0912` to `classify`'s list only if reported.

- [ ] **Step 8: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/runner.py tests/test_runner_lifecycle.py tests/test_runner_outcomes.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: let the runner reuse a run directory and act on cancel requests"
```

---

### Task 6: The job worker (`--job`, `--job-fds`)

**Risk tier:** high — the worker's claim lock, its side of the handshake, signal handling and the result record.

**Depends on:** Task 5

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/jobs.py` (add `ClaimError`, `claim`)
- Modify: `plugins/agy-hp/lib/agy_hp/cli.py` (imports, `_parser`, `_emit`, `_execute`, `_run_command`, new `_JobSink`, `_write_job_result`, `_check_job_args`, `_worker`, `main`, `_dispatch`)
- Test: `tests/test_worker.py`

**Interfaces:**
- Consumes: Task 3's `jobs.JOB_ID_RE`, `jobs.RESULT_FILE`, `jobs.LOCK_FILE`, `jobs._real_user_dir`, `jobs.write_record`, `runner.process_start`; Task 4's `jobs.cancel_requested`, `jobs.CANCEL_FILE`, `cli._SIGNALS` and the `cancel` subcommand; Task 5's `RunRequest.run_dir`, `RunRequest.cancel_requested`.
- Produces: `jobs.ClaimError(Exception)`; `jobs.claim(job_dir_text: str, fds_text: str) -> Path`; the hidden `ask`/`review` options `--job DIR` and `--job-fds GO,READY`; `cli._JOB` (a `_JobSink` whose `path` is set while a worker runs); `cli._check_job_args(args: argparse.Namespace) -> None` (Task 7 adds checks to it); `cli._run_command(args, as_json, result, job_dir: Optional[Path] = None) -> int`.

**Mirror:** `tests/test_cli.py:367-380` for in-process `cli.main` tests; `runner.py:211-219` for holding signals across a step that must not be split.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_worker.py`:

```python
from __future__ import annotations

import json
import os
import signal
import subprocess
from pathlib import Path
from typing import Any

import pytest

from agy_hp import cli, jobs, runner

SHIM = Path(__file__).resolve().parents[1] / "plugins" / "agy-hp" / "bin" / "agy-hp"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    return proj


def _main_quiet(*args: str) -> int:
    old = os.umask(0o022)
    os.umask(old)
    try:
        return cli.main(list(args))
    finally:
        os.umask(old)  # cli.main sets umask 077 for the whole test process.


def _work_in_process(run_dir: Path, *args: str) -> int:
    """Run a worker in this process; ``go`` is already waiting in its pipe."""
    go_r, go_w = os.pipe()
    ready_r, ready_w = os.pipe()
    os.write(go_w, b"go\n")
    fds = f"{go_r},{ready_w}"
    try:
        return _main_quiet("ask", "--format", "json", "--job", str(run_dir), "--job-fds", fds, *args)
    finally:
        os.close(go_w)
        os.close(ready_r)


def _job_result(run_dir: Path) -> dict[str, Any]:
    data = json.loads((run_dir / jobs.RESULT_FILE).read_text())
    assert isinstance(data, dict)
    return data


@pytest.mark.usefixtures("fake_agy", "project")
def test_worker_writes_the_result_to_the_job(capsys: pytest.CaptureFixture[str]) -> None:
    run_dir = runner.create_run_dir()
    assert _work_in_process(run_dir, "--", "hi") == 0
    assert capsys.readouterr().out == ""
    out = _job_result(run_dir)
    assert (out["status"], out["text"], out["runDir"]) == ("ok", "fake answer", str(run_dir))
    assert (run_dir / jobs.RESULT_FILE).stat().st_mode & 0o777 == 0o600


@pytest.mark.usefixtures("fake_agy")
def test_pre_run_failure_is_the_job_result(project: Path, tmp_path: Path) -> None:
    run_dir = runner.create_run_dir()
    code = _work_in_process(run_dir, "--input", str(project / "missing.md"), "--", "hi")
    out = _job_result(run_dir)
    assert (code, out["status"], out["runDir"]) == (2, "usage-error", str(run_dir))
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_cancel_request_before_start_stops_the_worker(tmp_path: Path) -> None:
    run_dir = runner.create_run_dir()
    (run_dir / jobs.CANCEL_FILE).touch()
    assert _work_in_process(run_dir, "--", "hi") == 143
    out = _job_result(run_dir)
    assert (out["status"], out["reason"]) == ("interrupted", "the job was cancelled")
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_signal_right_after_go_reaches_the_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = runner.create_run_dir()
    real = jobs.claim

    def claim_then_signal(job_dir_text: str, fds_text: str) -> Path:
        path = real(job_dir_text, fds_text)
        # Held by the worker until the result sink is set.
        os.kill(os.getpid(), signal.SIGTERM)
        return path

    monkeypatch.setattr(jobs, "claim", claim_then_signal)
    assert _work_in_process(run_dir, "--", "hi") == 143
    out = _job_result(run_dir)
    assert (out["status"], out["exitCode"], out["runDir"]) == ("interrupted", 143, str(run_dir))
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_cancel_after_agy_exits_keeps_the_result(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir = runner.create_run_dir()
    real = runner.classify

    def cancel_then_classify(*args: Any, **kwargs: Any) -> runner.Classified:
        # The barrier: agy has exited and the result is not yet published.
        (run_dir / jobs.CANCEL_FILE).touch()
        return real(*args, **kwargs)

    monkeypatch.setattr(runner, "classify", cancel_then_classify)
    assert _work_in_process(run_dir, "--", "hi") == 0
    capsys.readouterr()
    # The test process stands in for the worker in the record.
    started = runner.process_start(os.getpid(), 5.0)
    assert started is not None
    jobs.write_record(run_dir, "ask", os.getpid(), started)
    assert _main_quiet("cancel", run_dir.name) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["status"], out["text"]) == ("ok", "fake answer")


def _worker(run_dir: Path) -> tuple[subprocess.Popen[str], int, int]:
    go_r, go_w = os.pipe()
    ready_r, ready_w = os.pipe()
    proc = subprocess.Popen(
        [
            str(SHIM),
            "ask",
            "--format",
            "json",
            "--job",
            str(run_dir),
            "--job-fds",
            f"{go_r},{ready_w}",
            "--",
            "hi",
        ],
        pass_fds=(go_r, ready_w),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    os.close(go_r)
    os.close(ready_w)
    return proc, go_w, ready_r


@pytest.mark.usefixtures("fake_agy", "project")
def test_worker_exits_on_go_eof(tmp_path: Path) -> None:
    run_dir = runner.create_run_dir()
    proc, go_w, ready_r = _worker(run_dir)
    assert os.read(ready_r, 16) == b"ready\n"
    os.close(go_w)
    assert proc.wait(timeout=30) == 2
    os.close(ready_r)
    assert not (run_dir / jobs.RESULT_FILE).exists()
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_second_claimant_changes_nothing(tmp_path: Path) -> None:
    run_dir = runner.create_run_dir()
    first, first_go, first_ready = _worker(run_dir)
    assert os.read(first_ready, 16) == b"ready\n"
    second, second_go, second_ready = _worker(run_dir)
    stdout, _stderr = second.communicate(timeout=30)
    assert second.returncode == 2
    assert os.read(second_ready, 16) == b""
    assert "already claimed" in stdout
    for fd in (second_go, second_ready, first_go, first_ready):
        os.close(fd)
    assert first.wait(timeout=30) == 2
    assert sorted(p.name for p in run_dir.iterdir()) == [jobs.LOCK_FILE]
    assert not (tmp_path / "record.json").exists()


@pytest.mark.parametrize("where", ["outside-root", "bad-name", "has-result"])
@pytest.mark.usefixtures("fake_agy", "project")
def test_worker_rejects_bad_job_dirs(tmp_path: Path, where: str) -> None:
    run_dir = runner.create_run_dir()
    if where == "outside-root":
        run_dir = tmp_path / run_dir.name
        run_dir.mkdir()
    elif where == "bad-name":
        run_dir = runner.runs_root() / "not-a-job"
        run_dir.mkdir()
    else:
        (run_dir / jobs.RESULT_FILE).write_text("{}")
    proc, go_w, ready_r = _worker(run_dir)
    assert proc.wait(timeout=30) == 2
    assert os.read(ready_r, 16) == b""
    os.close(go_w)
    os.close(ready_r)
    assert not (run_dir / jobs.LOCK_FILE).exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_job_flags_go_together(tmp_path: Path) -> None:
    proc = subprocess.run(
        [str(SHIM), "ask", "--format", "json", "--job", "x", "--", "hi"],
        capture_output=True,
        text=True,
        check=False,
    )
    out = json.loads(proc.stdout)
    assert (proc.returncode, out["status"]) == (2, "usage-error")
    assert not (tmp_path / "record.json").exists()
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest -q tests/test_worker.py`
Expected: FAIL. `--job` is not an option yet (`usage-error`), and `jobs.claim` does not exist.

- [ ] **Step 3: Add the worker's claim to `jobs.py`**

Append to `jobs.py`:

```python
_FDS_RE = re.compile(r"([0-9]+),([0-9]+)")


class ClaimError(Exception):
    """The worker may not take this job; it exits 2 without writing a result."""


def _parse_fds(text: str) -> tuple[int, int]:
    match = _FDS_RE.fullmatch(text)
    if match is None:
        msg = f"--job-fds must be two descriptors, GO,READY: {text}"
        raise ClaimError(msg)
    fds = int(match.group(1)), int(match.group(2))
    for fd in fds:
        try:
            mode = os.fstat(fd).st_mode
        except OSError as exc:
            msg = f"--job-fds names a closed descriptor: {fd}"
            raise ClaimError(msg) from exc
        if not stat.S_ISFIFO(mode):
            msg = f"--job-fds descriptor {fd} is not a pipe"
            raise ClaimError(msg)
    return fds


def _read_line(fd: int, limit: int = 16) -> bytes:
    data = b""
    while not data.endswith(b"\n") and len(data) < limit:
        chunk = os.read(fd, limit - len(data))
        if not chunk:
            break
        data += chunk
    return data


def claim(job_dir_text: str, fds_text: str) -> Path:
    """Claim a job for this worker and wait for the launcher's ``go``.

    The claim (an exclusive ``job.lock``) comes before ``ready``, so only one
    worker can ever report ready for a directory.

    :param job_dir_text: The ``--job`` value.
    :param fds_text: The ``--job-fds`` value, ``GO,READY``.
    :returns: The claimed run directory.
    :raises ClaimError: If the directory or descriptors are unusable, the job
        is already claimed, or the launcher gave up.
    """
    go_fd, ready_fd = _parse_fds(fds_text)
    path = Path(job_dir_text)
    root = runner.runs_root()
    if path != root / path.name or not JOB_ID_RE.fullmatch(path.name):
        msg = f"--job must name a run directory under {root}"
        raise ClaimError(msg)
    if not (_real_user_dir(root) and _real_user_dir(path)):
        msg = f"{path} is not a user-owned run directory"
        raise ClaimError(msg)
    if os.path.lexists(path / RESULT_FILE):
        msg = f"{path} already holds a result"
        raise ClaimError(msg)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    try:
        os.close(os.open(path / LOCK_FILE, flags, 0o600))
    except FileExistsError as exc:
        msg = f"{path} is already claimed by another worker"
        raise ClaimError(msg) from exc
    except OSError as exc:
        msg = f"cannot claim {path}: {exc}"
        raise ClaimError(msg) from exc
    try:
        os.write(ready_fd, b"ready\n")
    except OSError as exc:
        msg = f"cannot report ready: {exc}"
        raise ClaimError(msg) from exc
    finally:
        os.close(ready_fd)
    try:
        line = _read_line(go_fd)
    finally:
        os.close(go_fd)
    if line != b"go\n":
        msg = "the launcher gave up before the job started"
        raise ClaimError(msg)
    return path
```

- [ ] **Step 4: Add the worker to `cli.py`**

Add `import functools` to the standard-library imports.

Below `_SIGNALS`, add:

```python
@dataclass
class _JobSink:
    """Where a job's worker writes its final object instead of stdout."""

    path: Optional[Path] = None


_JOB = _JobSink()
```

In `_parser`, in the `ask`/`review` loop after the `--input` line, add:

```python
        sp.add_argument("--job", help=argparse.SUPPRESS)
        sp.add_argument("--job-fds", help=argparse.SUPPRESS)
```

Replace `_emit` with:

```python
def _emit(result: contract.Result, as_json: bool, full_text: Optional[str] = None) -> int:
    _ignore_signals()
    if _JOB.path is not None:
        return _write_job_result(_JOB.path, result)
    if as_json:
        print(json.dumps(contract.to_json(result)))
    elif result.status in ("ok", "denied"):
        text = full_text or ""
        sys.stdout.write(text if not text or text.endswith("\n") else text + "\n")
        print(f"[agy-hp] status={result.status} profile={result.profile} run={result.run_dir}")
    else:
        print(f"[agy-hp] status={result.status}: {result.reason}", file=sys.stderr)
    return result.exit_code


def _write_job_result(path: Path, result: contract.Result) -> int:
    payload = (json.dumps(contract.to_json(result)) + "\n").encode()
    try:
        fsafe.atomic_write(path, payload)
    except (OSError, fsafe.UnsafePathError) as exc:
        # The job then reads as lost; job-stderr.txt keeps the cause.
        print(f"[agy-hp] cannot write {path.name}: {exc}", file=sys.stderr)
    return result.exit_code
```

Change `_execute`'s signature to:

```python
def _execute(
    args: argparse.Namespace, result: contract.Result, job_dir: Optional[Path] = None
) -> tuple[runner.RunResult, Optional[bytes], _ReadGuard]:
```

and add two arguments at the end of its `runner.RunRequest(...)` call:

```python
        run_dir=job_dir,
        cancel_requested=(
            None if job_dir is None else functools.partial(jobs.cancel_requested, job_dir)
        ),
```

Change `_run_command`'s signature to:

```python
def _run_command(
    args: argparse.Namespace,
    as_json: bool,
    result: contract.Result,
    job_dir: Optional[Path] = None,
) -> int:
```

and its call to `_execute(args, result, job_dir)`.

After `_job_command`, add:

```python
def _check_job_args(args: argparse.Namespace) -> None:
    if (args.job is None) != (args.job_fds is None):
        msg = "--job and --job-fds go together"
        raise UsageError(msg)


def _worker(args: argparse.Namespace, state: contract.Result) -> int:
    # Signals stay held from before "go" is read until the result sink and
    # run directory are set, so an interrupt that arrives after "go" always
    # ends up in job-result.json (spec "Worker").
    claim_error: Optional[str] = None
    held = signal.pthread_sigmask(signal.SIG_BLOCK, _SIGNALS)
    try:
        job_dir = jobs.claim(args.job, args.job_fds)
        _JOB.path = job_dir / jobs.RESULT_FILE
        _publish_run_dir(state, job_dir)
    except jobs.ClaimError as exc:
        claim_error = str(exc)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)
    if claim_error is not None:
        # Printed to job-stderr.txt; nothing is written into the job.
        return _emit(contract.Result("usage-error", reason=claim_error), True)
    return _run_command(args, True, state, job_dir)
```

In `main`, add `_JOB.path = None` as the last statement of the `finally:` block, after the handler loop. The `except` handlers run before it, so an interrupt or internal error in a worker still writes the job's result.

In `_dispatch`, replace the final `return _run_command(args, as_json, state)` with:

```python
    try:
        _check_job_args(args)
    except UsageError as exc:
        return _emit(contract.Result("usage-error", reason=str(exc)), as_json)
    if args.job is not None:
        return _worker(args, state)
    return _run_command(args, as_json, state)
```

- [ ] **Step 5: Run the tests and the checks**

Run: `.venv/bin/python -m pytest -q tests/test_worker.py`
Expected: PASS.

Run: `.venv/bin/python -m pytest -q`
Expected: PASS.

Run separately: `ruff check .`, `ruff format --check .`, `mypy --python-executable .venv/bin/python`
Expected: no findings. mypy may report `job_dir` as possibly unbound after the `try` in `_worker`; if it does, bind `job_dir: Optional[Path] = None` before the `try` and pass it on after an `assert job_dir is not None`.

- [ ] **Step 6: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/jobs.py plugins/agy-hp/lib/agy_hp/cli.py tests/test_worker.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: add the job worker side of the launch handshake"
```

---

### Task 7: `--background`: the launcher

**Risk tier:** high — detached process lifecycle, the launcher side of the handshake, and the job record writer.

Correction (2026-11-16), decision 2 (A two-pipe launch handshake): if the launch line cannot be written after `go`, the launcher creates `job.cancel` so the worker stops agy and records the job as cancelled, writes a note naming the job id to stderr, and exits 5. Chosen by the user after the Task 7 Codex gate found that a failed launch print left agy running with no caller holding the job id.

**Depends on:** Task 6

**Files:**
- Create: `plugins/agy-hp/lib/agy_hp/background.py`
- Modify: `plugins/agy-hp/lib/agy_hp/contract.py` (add `option_given`)
- Modify: `plugins/agy-hp/lib/agy_hp/cli.py` (imports, help text, `_parser`, `_check_job_args`, new `_launch`, `main`, `_dispatch`)
- Modify: `tests/conftest.py` (`FAKE_AGY`: a `slow` mode)
- Test: `tests/test_background.py`

**Interfaces:**
- Consumes: Task 3's `jobs.write_record`, `jobs.JOB_FILE`, `jobs.STDERR_FILE`, `jobs.RESULT_FILE`, `jobs.LOST_REASON`, `runner.process_start`; Task 4's `cancel` subcommand and `jobs.CANCEL_FILE`; Task 3's `jobs.LOCK_FILE`; Task 6's `--job`/`--job-fds` worker and `cli._check_job_args`.
- Produces: `background.launch(argv: Sequence[str], command: str) -> Launched`; `background.Launched(job_id: str, run_dir: Path)`; `background.LaunchError(reason: str, run_dir: Optional[Path] = None)`; `background.worker_args(argv: Sequence[str], run_dir: Path, go_fd: int, ready_fd: int) -> list[str]`; `background._worker_command(argv, run_dir, go_fd, ready_fd) -> list[str]` (patched by tests); `background.READY_WAIT_S`, `background.LAUNCH_DEADLINE_S`, `background.PS_MAX_S`, `background.CLEANUP_WAIT_S`; `contract.option_given(argv: Sequence[str], option: str) -> bool`; fake agy mode `slow` (sleeps `FAKE_AGY_SLEEP` seconds, then answers).

**Mirror:** `runner.py:252-306` for start-in-own-session and fd handling; `tests/test_cli.py:574-597` for waiting on a fake agy pidfile.

- [ ] **Step 1: Add the `slow` fake agy mode**

In `tests/conftest.py`'s `FAKE_AGY` template (a `str.format` template; the lines below contain no braces), add `"slow"` to the tuple of modes that emit `init`, and add after the `custom` branch:

```python
elif mode == "slow":
    time.sleep(float(os.environ.get("FAKE_AGY_SLEEP", "2")))
    result("fake answer")
```

- [ ] **Step 2: Write the failing tests**

Create `tests/test_background.py`:

```python
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional, cast

import pytest

from agy_hp import background, cli, jobs, runner

SHIM = Path(__file__).resolve().parents[1] / "plugins" / "agy-hp" / "bin" / "agy-hp"
LAUNCH_KEYS = {"status", "exitCode", "jobId", "runDir"}
KEPT = (jobs.JOB_FILE, jobs.LOCK_FILE, jobs.CANCEL_FILE, jobs.RESULT_FILE, jobs.STDERR_FILE)
DROPPED = ("events.jsonl", "stderr.txt", "result.md")


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    return proj


def run_json(*args: str) -> tuple[int, dict[str, object]]:
    proc = subprocess.run(
        [str(SHIM), *args], capture_output=True, text=True, check=False, timeout=120
    )
    out = json.loads(proc.stdout)
    assert isinstance(out, dict)
    return proc.returncode, out


def entries(out: dict[str, object]) -> list[dict[str, object]]:
    found = out["jobs"]
    assert isinstance(found, list)
    return cast("list[dict[str, object]]", found)


def launch(*args: str) -> tuple[str, Path]:
    code, out = run_json(*args)
    assert (code, set(out), out["status"]) == (0, LAUNCH_KEYS, "started"), out
    run_dir = Path(str(out["runDir"]))
    assert (run_dir / jobs.JOB_FILE).exists()
    return str(out["jobId"]), run_dir


def finished(job_id: str) -> tuple[int, dict[str, object]]:
    code, out = run_json("wait", job_id, "--timeout", "60")
    assert code == 0, out
    return run_json("result", job_id)


def wait_for(path: Path, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while not path.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert path.exists(), f"{path} never appeared"


def init_repo(project: Path) -> None:
    for args in (
        ["init", "-q", "-b", "main"],
        ["config", "user.email", "t@example.invalid"],
        ["config", "user.name", "t"],
    ):
        subprocess.run(["git", "-C", str(project), *args], check=True, capture_output=True)
    (project / "a.txt").write_text("one\n")
    subprocess.run(["git", "-C", str(project), "add", "a.txt"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(project), "commit", "-q", "-m", "i"], check=True, capture_output=True
    )


def strip(out: dict[str, object]) -> dict[str, object]:
    return {k: v for k, v in out.items() if k not in ("runDir", "resultPath")}


@pytest.mark.usefixtures("fake_agy", "project")
def test_background_ask_matches_foreground() -> None:
    _code, foreground = run_json("ask", "--format", "json", "--", "hi")
    job_id, run_dir = launch("ask", "--background", "--", "hi")
    code, out = finished(job_id)
    assert code == 0
    assert strip(out) == strip(foreground)
    assert (out["runDir"], out["resultPath"]) == (str(run_dir), str(run_dir / "result.md"))


@pytest.mark.usefixtures("fake_agy")
def test_background_review_matches_foreground(project: Path, tmp_path: Path) -> None:
    init_repo(project)
    (project / "a.txt").write_text("two\n")
    _code, foreground = run_json("review", "--format", "json")
    job_id, _run_dir = launch("review", "--background")
    code, out = finished(job_id)
    assert (code, out["status"]) == (0, "ok")
    assert strip(out) == strip(foreground)
    argv = json.loads((tmp_path / "record.json").read_text())["argv"]
    assert "+two" in argv[1]


@pytest.mark.usefixtures("fake_agy", "project")
def test_status_running_then_done(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "slow")
    monkeypatch.setenv("FAKE_AGY_SLEEP", "3")
    job_id, _run_dir = launch("ask", "--background", "--", "hi")
    code, out = run_json("status", job_id)
    assert (code, entries(out)) == (0, [{"jobId": job_id, "state": "running", "result": None}])
    code, out = finished(job_id)
    assert (code, out["status"]) == (0, "ok")


@pytest.mark.usefixtures("fake_agy", "project")
def test_cancel_during_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pidfile = tmp_path / "agy.pid"
    monkeypatch.setenv("FAKE_AGY_MODE", "hang")
    monkeypatch.setenv("FAKE_AGY_PIDFILE", str(pidfile))
    job_id, run_dir = launch("ask", "--background", "--", "hi")
    code, out = run_json("wait", job_id, "--timeout", "1")
    assert (code, out["status"]) == (7, "running")
    wait_for(pidfile)
    code, out = run_json("cancel", job_id)
    assert (code, out["status"], out["reason"]) == (143, "interrupted", "the job was cancelled")
    pid = int(pidfile.read_text())
    deadline = time.monotonic() + 10
    while runner.process_start(pid, 5.0) is not None and time.monotonic() < deadline:
        time.sleep(0.1)
    assert runner.process_start(pid, 5.0) is None
    assert all((run_dir / name).exists() for name in KEPT)
    assert not any((run_dir / name).exists() for name in DROPPED)


@pytest.mark.usefixtures("fake_agy", "project")
def test_cancel_before_agy_starts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The version read comes before agy's run and takes 3 s here.
    monkeypatch.setenv("FAKE_AGY_VERSION_SLEEP", "3")
    job_id, _run_dir = launch("ask", "--background", "--", "hi")
    code, out = run_json("cancel", job_id)
    if out["status"] == "running":
        code, out = finished(job_id)
    assert (code, out["status"], out["reason"]) == (143, "interrupted", "the job was cancelled")
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_killed_worker_is_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pidfile = tmp_path / "agy.pid"
    monkeypatch.setenv("FAKE_AGY_MODE", "hang")
    monkeypatch.setenv("FAKE_AGY_PIDFILE", str(pidfile))
    job_id, run_dir = launch("ask", "--background", "--", "hi")
    wait_for(pidfile)
    worker = json.loads((run_dir / jobs.JOB_FILE).read_text())["pid"]
    os.kill(worker, signal.SIGKILL)
    try:
        deadline = time.monotonic() + 10
        state: object = ""
        while state != "lost" and time.monotonic() < deadline:
            _code, out = run_json("status", job_id)
            state = entries(out)[0]["state"]
            time.sleep(0.2)
        assert state == "lost"
        code, out = run_json("result", job_id)
        assert (code, out["status"], out["reason"]) == (5, "error", jobs.LOST_REASON)
    finally:
        # The worker could not terminate agy; the fake agy is stopped here.
        os.kill(int(pidfile.read_text()), signal.SIGKILL)


@pytest.mark.usefixtures("fake_agy")
def test_pre_run_failures_arrive_as_results(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    init_repo(project)
    job_id, run_dir = launch("review", "--background")
    code, out = finished(job_id)
    assert (code, out["status"], out["runDir"]) == (2, "usage-error", str(run_dir))
    job_id, _run_dir = launch(
        "ask", "--background", "--input", str(project / "missing.md"), "--", "hi"
    )
    code, out = finished(job_id)
    assert (code, out["status"]) == (2, "usage-error")
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.0.0")
    job_id, _run_dir = launch("ask", "--background", "--", "hi")
    code, out = finished(job_id)
    assert (code, out["status"]) == (3, "not-ready")


@pytest.mark.parametrize(
    "fmt", [[], ["--format", "json"], ["--format=json"]], ids=["omitted", "pair", "equals"]
)
@pytest.mark.usefixtures("fake_agy", "project")
def test_background_accepts_json_formats(fmt: list[str]) -> None:
    job_id, _run_dir = launch("ask", "--background", *fmt, "--", "hi")
    assert finished(job_id)[0] == 0


@pytest.mark.parametrize(
    "args",
    [
        ["ask", "--background", "--format", "text", "--", "hi"],
        ["ask", "--background", "--format=text", "--", "hi"],
        ["ask", "--background", "--job", "x", "--job-fds", "3,4", "--", "hi"],
        ["ask", "--background", "--timeout", "0", "--", "hi"],
    ],
)
@pytest.mark.usefixtures("fake_agy", "project")
def test_background_usage_errors(args: list[str], tmp_path: Path) -> None:
    code, out = run_json(*args)
    assert (code, out["status"]) == (2, "usage-error")
    assert not (tmp_path / "record.json").exists()


def test_worker_args_rewrite() -> None:
    argv = [
        "ask",
        "--format",
        "text",
        "--background",
        "--format=json",
        "--sealed",
        "--",
        "--format",
        "--background",
    ]
    assert background.worker_args(argv, Path("/r/x"), 7, 8) == [
        "ask",
        "--format",
        "json",
        "--job",
        "/r/x",
        "--job-fds",
        "7,8",
        "--sealed",
        "--",
        "--format",
        "--background",
    ]


def test_help_mentions_background() -> None:
    proc = subprocess.run([str(SHIM), "ask", "--help"], capture_output=True, text=True, check=False)
    text = " ".join(proc.stdout.split())
    assert "--background" in text
    assert "hard bound" in text


def _main_launch(
    capsys: pytest.CaptureFixture[str], *args: str
) -> tuple[int, dict[str, object]]:
    old = os.umask(0o022)
    os.umask(old)
    try:
        code = cli.main(list(args))
    finally:
        os.umask(old)  # cli.main sets umask 077 for the whole test process.
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1, lines
    out = json.loads(lines[0])
    assert isinstance(out, dict)
    return code, out


def _assert_failed_launch(code: int, out: dict[str, object], tmp_path: Path) -> Path:
    assert (code, out["status"]) == (5, "error"), out
    run_dir = Path(str(out["runDir"]))
    assert not (run_dir / jobs.JOB_FILE).exists()
    assert not (tmp_path / "record.json").exists()
    return run_dir


@pytest.mark.parametrize(
    "args",
    [
        ["ask", "--background", "--timeout", "0", "--", "hi"],
        ["ask", "--background", "--format", "text", "--", "hi"],
        ["ask", "--background", "--job", "x", "--job-fds", "3,4", "--", "hi"],
    ],
)
@pytest.mark.usefixtures("fake_agy", "project")
def test_invalid_background_args_touch_nothing(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    pruned: list[Optional[float]] = []

    def record_prune(now: Optional[float] = None) -> int:
        pruned.append(now)
        return 0

    monkeypatch.setattr(runner, "prune_runs", record_prune)
    code, out = _main_launch(capsys, *args)
    assert (code, out["status"]) == (2, "usage-error")
    assert pruned == []
    assert not runner.runs_root().exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_launch_fails_when_the_worker_cannot_start(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(background, "_worker_command", lambda *_a: [str(tmp_path / "missing")])
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    _assert_failed_launch(code, out, tmp_path)


@pytest.mark.parametrize("failing_call", [1, 2])
@pytest.mark.usefixtures("fake_agy", "project")
def test_launch_fails_when_a_pipe_cannot_be_made(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    failing_call: int,
) -> None:
    real = os.pipe
    calls: list[int] = []

    def pipe() -> tuple[int, int]:
        calls.append(1)
        if len(calls) == failing_call:
            raise OSError(24, "Too many open files")
        return real()

    before = len(os.listdir("/dev/fd"))
    # Nothing between here and the launcher's own pipes calls os.pipe.
    monkeypatch.setattr(os, "pipe", pipe)
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    _assert_failed_launch(code, out, tmp_path)
    assert "Too many open files" in str(out["reason"])
    assert len(os.listdir("/dev/fd")) == before


@pytest.mark.usefixtures("fake_agy", "project")
def test_launch_fails_without_ready(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pidfile = tmp_path / "worker.pid"
    script = (
        f"import os, time; open({str(pidfile)!r}, 'w').write(str(os.getpid())); time.sleep(30)"
    )
    monkeypatch.setattr(background, "_worker_command", lambda *_a: [sys.executable, "-c", script])
    monkeypatch.setattr(background, "READY_WAIT_S", 1.0)
    monkeypatch.setattr(background, "CLEANUP_WAIT_S", 1.0)
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    _assert_failed_launch(code, out, tmp_path)
    assert "did not report ready" in str(out["reason"])
    assert runner.process_start(int(pidfile.read_text()), 5.0) is None


@pytest.mark.usefixtures("fake_agy", "project")
def test_launch_fails_when_the_worker_exits_early(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(background, "_worker_command", lambda *_a: [sys.executable, "-c", "pass"])
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    _assert_failed_launch(code, out, tmp_path)
    assert "exited before it was ready" in str(out["reason"])


@pytest.mark.usefixtures("fake_agy", "project")
def test_launch_fails_when_ps_hangs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_ps = tmp_path / "psbin" / "ps"
    fake_ps.parent.mkdir()
    fake_ps.write_text("#!/bin/sh\nexec sleep 30\n")
    fake_ps.chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake_ps.parent}{os.pathsep}{os.environ['PATH']}")
    started = time.monotonic()
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    assert time.monotonic() - started < background.LAUNCH_DEADLINE_S + 10
    run_dir = _assert_failed_launch(code, out, tmp_path)
    # The real worker claimed the job, then left on end-of-file without agy.
    assert (run_dir / jobs.LOCK_FILE).exists()
    assert not (run_dir / jobs.RESULT_FILE).exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_launch_fails_when_the_record_cannot_be_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_args: object) -> None:
        msg = "disk full"
        raise OSError(msg)

    monkeypatch.setattr(jobs, "write_record", refuse)
    code, out = _main_launch(capsys, "ask", "--background", "--", "hi")
    _assert_failed_launch(code, out, tmp_path)
    assert "disk full" in str(out["reason"])
```

- [ ] **Step 3: Run them to verify they fail**

Run: `.venv/bin/python -m pytest -q tests/test_background.py`
Expected: FAIL with `ImportError: cannot import name 'background'`.

- [ ] **Step 4: Add `contract.option_given`**

Append to `contract.py`:

```python
def option_given(argv: Sequence[str], option: str) -> bool:
    """Report whether ``option`` appears as a whole argument before any ``--``.

    :param argv: Arguments after the program name.
    :param option: The option, for example ``--background``.
    :returns: ``True`` when it is present.
    """
    for arg in argv:
        if arg == "--":
            return False
        if arg == option:
            return True
    return False
```

- [ ] **Step 5: Create `background.py`**

```python
"""Start a detached job: the launcher side of the ``--background`` handshake.

The worker is a second agy-hp in its own session. It reports ``ready`` once
its signal handlers are installed and it holds the job's lock, then waits
for ``go``, which is sent only after ``job.json`` exists. Without ``go`` it
exits without starting agy (spec "Detached jobs > Launch").
"""

from __future__ import annotations

import contextlib
import os
import select
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from agy_hp import fsafe, jobs, runner

if TYPE_CHECKING:
    from collections.abc import Sequence

READY_WAIT_S = 10.0
LAUNCH_DEADLINE_S = 20.0
PS_MAX_S = 5.0
CLEANUP_WAIT_S = 5.0
# The shim's own bootstrap, so the worker imports exactly the launcher's code.
BOOTSTRAP = (
    "import sys; sys.path.insert(0, sys.argv[1]); "
    "from agy_hp.cli import main; sys.exit(main(sys.argv[2:]))"
)
LIB_DIR = Path(__file__).resolve().parent.parent


class LaunchError(Exception):
    """The job could not be started; no agy run began.

    :param reason: Human-readable cause.
    :param run_dir: The run directory, when it was created.
    """

    def __init__(self, reason: str, run_dir: Optional[Path] = None) -> None:
        """Store the reason and the run directory."""
        super().__init__(reason)
        self.reason = reason
        self.run_dir = run_dir


@dataclass(frozen=True)
class Launched:
    """A started job."""

    job_id: str
    run_dir: Path


def worker_args(argv: Sequence[str], run_dir: Path, go_fd: int, ready_fd: int) -> list[str]:
    """Rewrite the caller's arguments for the worker.

    Before the first ``--`` every ``--background``, ``--format X`` and
    ``--format=X`` is removed; ``--format json --job ... --job-fds ...`` is
    inserted after the subcommand. Prompt text after ``--`` is unchanged.

    :param argv: The caller's arguments, subcommand first.
    :param run_dir: The job's run directory.
    :param go_fd: The worker's read end of the ``go`` pipe.
    :param ready_fd: The worker's write end of the ``ready`` pipe.
    :returns: The worker's arguments.
    """
    split = argv.index("--") if "--" in argv else len(argv)
    command, options, tail = argv[0], list(argv[1:split]), list(argv[split:])
    kept: list[str] = []
    skip = False
    for arg in options:
        if skip:
            skip = False
        elif arg == "--format":
            skip = True
        elif arg != "--background" and not arg.startswith("--format="):
            kept.append(arg)
    inserted = ["--format", "json", "--job", str(run_dir), "--job-fds", f"{go_fd},{ready_fd}"]
    return [command, *inserted, *kept, *tail]


def _worker_command(argv: Sequence[str], run_dir: Path, go_fd: int, ready_fd: int) -> list[str]:
    return [
        sys.executable,
        "-I",
        "-c",
        BOOTSTRAP,
        str(LIB_DIR),
        *worker_args(argv, run_dir, go_fd, ready_fd),
    ]


def _await_ready(fd: int, timeout_s: float) -> None:
    deadline = time.monotonic() + timeout_s
    data = b""
    while not data.endswith(b"\n") and len(data) <= len(b"ready\n"):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            msg = "the worker did not report ready in time"
            raise LaunchError(msg)
        readable, _w, _x = select.select([fd], [], [], remaining)
        if not readable:
            continue
        chunk = os.read(fd, 16)
        if not chunk:
            msg = "the worker exited before it was ready"
            raise LaunchError(msg)
        data += chunk
    if data != b"ready\n":
        msg = f"the worker reported {data!r} instead of ready"
        raise LaunchError(msg)


def _reap(proc: subprocess.Popen[bytes]) -> Optional[str]:
    """Wait for a worker that never got ``go``; return a note if it will not die."""
    try:
        proc.wait(timeout=CLEANUP_WAIT_S)
    except subprocess.TimeoutExpired:
        # Not yet reaped, so its PID cannot have been reused.
        proc.kill()
        try:
            proc.wait(timeout=CLEANUP_WAIT_S)
        except subprocess.TimeoutExpired:
            return f"worker {proc.pid} could not be reaped; it never received go"
    return None


def _close(fds: dict[str, int], *names: str) -> None:
    for name in names:
        fd = fds.pop(name, None)
        if fd is not None:
            with contextlib.suppress(OSError):
                os.close(fd)


def launch(argv: Sequence[str], command: str) -> Launched:
    """Create the run directory, start the worker, record the job and release it.

    :param argv: The caller's arguments, subcommand first.
    :param command: ``ask`` or ``review``.
    :returns: The job id and run directory.
    :raises LaunchError: If any step fails; the worker is then reaped, no
        ``job.json`` remains and agy never started.
    """
    # Housekeeping, as in every foreground run; a failure never blocks.
    with contextlib.suppress(OSError, fsafe.UnsafePathError):
        runner.prune_runs()
    try:
        run_dir = runner.create_run_dir()
    except (OSError, fsafe.UnsafePathError) as exc:
        raise LaunchError(str(exc)) from exc
    # Ignored, not handled: until the id is printed, a signal must not leave
    # a running worker whose id nobody received.
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, signal.SIG_IGN)
    fds: dict[str, int] = {}
    proc: Optional[subprocess.Popen[bytes]] = None
    try:
        fds["go_r"], fds["go_w"] = os.pipe()
        fds["ready_r"], fds["ready_w"] = os.pipe()
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_APPEND
        err_fd = os.open(run_dir / jobs.STDERR_FILE, flags, 0o600)
        try:
            proc = subprocess.Popen(
                _worker_command(argv, run_dir, fds["go_r"], fds["ready_w"]),
                stdin=subprocess.DEVNULL,
                stdout=err_fd,
                stderr=err_fd,
                start_new_session=True,
                close_fds=True,
                pass_fds=(fds["go_r"], fds["ready_w"]),
            )
        finally:
            os.close(err_fd)
        deadline = time.monotonic() + LAUNCH_DEADLINE_S
        # Only the worker may hold these ends, or end-of-file never arrives.
        _close(fds, "go_r", "ready_w")
        _await_ready(fds["ready_r"], min(READY_WAIT_S, deadline - time.monotonic()))
        ps_budget = min(PS_MAX_S, deadline - time.monotonic())
        if ps_budget <= 0:
            msg = "the launch deadline passed"
            raise LaunchError(msg)
        started = runner.process_start(proc.pid, ps_budget)
        if started is None:
            msg = "the worker exited before it could be recorded"
            raise LaunchError(msg)
        jobs.write_record(run_dir, command, proc.pid, started)
        if time.monotonic() > deadline:
            msg = "the launch deadline passed"
            raise LaunchError(msg)
        # Cannot block: the pipe is empty and the line is 3 bytes.
        os.write(fds["go_w"], b"go\n")
    except (OSError, subprocess.TimeoutExpired, fsafe.UnsafePathError, LaunchError) as exc:
        reason = exc.reason if isinstance(exc, LaunchError) else f"cannot start the job: {exc}"
        # Closing go first lets a waiting worker see end-of-file and leave.
        _close(fds, "go_w", "go_r", "ready_r", "ready_w")
        with contextlib.suppress(FileNotFoundError):
            (run_dir / jobs.JOB_FILE).unlink()
        if proc is not None:
            note = _reap(proc)
            if note is not None:
                reason = f"{reason}; {note}"
        raise LaunchError(reason, run_dir) from exc
    finally:
        _close(fds, "go_w", "go_r", "ready_r", "ready_w")
    return Launched(run_dir.name, run_dir)
```

- [ ] **Step 6: Wire the launcher into `cli.py`**

Add `background` to the `from agy_hp import (...)` list (first entry).

Replace `TIMEOUT_HELP` and add `BACKGROUND_HELP`:

```python
TIMEOUT_HELP = (
    "seconds agy may run, 1 to 86400 (default %(default)s); with the 30 s watchdog "
    "the default ends within a 600 s caller limit, so use --background for longer "
    "runs or when the caller needs a hard bound"
)
BACKGROUND_HELP = (
    "start the run as a detached job, print its id and return; follow it with "
    "status, wait, result and cancel"
)
```

In `_parser`, in the `ask`/`review` loop, change `--format`'s default to `None` (output format is read from the raw arguments by `contract.wants_json`; `None` lets the launcher tell an explicit `text` from an omitted one), and add after it:

```python
        sp.add_argument("--background", action="store_true", help=BACKGROUND_HELP)
```

Add these checks at the start of `_check_job_args`:

```python
    if args.background and (args.job is not None or args.job_fds is not None):
        msg = "--job and --job-fds are internal and cannot be combined with --background"
        raise UsageError(msg)
    if args.background and args.format == "text":
        msg = "--background always prints JSON; drop --format text"
        raise UsageError(msg)
```

After `_check_job_args`, add:

```python
def _launch(args: argparse.Namespace, argv: list[str]) -> int:
    failed = contract.Result("error", profile=args.profile, model=args.model)
    try:
        # Only checks that need no filesystem or repository access run here;
        # the rest arrive as the job's result (spec "Detached jobs > Launch").
        _check_values(args)
    except UsageError as exc:
        return _fail(failed, "usage-error", str(exc), True)
    try:
        launched = background.launch(argv, args.command)
    except background.LaunchError as exc:
        failed.run_dir = None if exc.run_dir is None else str(exc.run_dir)
        return _fail(failed, "error", exc.reason, True)
    _print_final(
        {
            "status": "started",
            "exitCode": 0,
            "jobId": launched.job_id,
            "runDir": str(launched.run_dir),
        }
    )
    return 0
```

In `main`, change the `as_json` line to:

```python
    as_json = (
        contract.wants_json(argv)
        or command in _ALWAYS_JSON
        or contract.option_given(argv, "--background")
    )
```

In `_dispatch`, add before `if args.job is not None:`:

```python
    if args.background:
        return _launch(args, list(argv))
```

Also in `_dispatch`, guard the existing pruning so a background launch prunes only after its own checks (spec "Detached jobs > Launch": the launcher validates, then prunes and creates the run directory). Replace the `with contextlib.suppress(OSError, fsafe.UnsafePathError): runner.prune_runs()` block and its comment with:

```python
    # Housekeeping only: a concurrent agy-hp run can prune the same
    # directory, and that race must never block this run. A background
    # launch prunes in background.launch, after its argument checks.
    if not contract.option_given(argv, "--background"):
        with contextlib.suppress(OSError, fsafe.UnsafePathError):
            runner.prune_runs()
```

- [ ] **Step 7: Run the new tests and the whole suite**

Run: `.venv/bin/python -m pytest -q tests/test_background.py`
Expected: PASS. The file takes about a minute: the ps-hang test waits about 10 s (5 s for `ps`, 5 s to reap) and the cancel tests wait for termination.

Run: `.venv/bin/python -m pytest -q`
Expected: PASS.

Run separately: `ruff check .`, `ruff format --check .`, `mypy --python-executable .venv/bin/python`, `shellcheck plugins/agy-hp/bin/agy-hp`
Expected: no findings.

- [ ] **Step 8: Validate the remaining spec assumption from Claude Code**

Assumption: a worker started with `start_new_session=True` from a Claude Code Bash call keeps running after that call returns, validate via the check below, before Task 8.

Write `$TMPDIR/bg-check/env.sh` (two Bash calls share no environment, so the script carries it):

```bash
#!/usr/bin/env bash
set -euo pipefail
d="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
export HOME="$d/home" AGY_BIN="$d/agy" FAKE_AGY_MODE=slow FAKE_AGY_SLEEP=20
exec /Users/user/Development/agents/cc-agy-hyperpowers/plugins/agy-hp/bin/agy-hp "$@"
```

Create the fake agy beside it with `.venv/bin/python -c "import sys; sys.path.insert(0, 'tests'); from pathlib import Path; from conftest import write_fake_agy; write_fake_agy(Path(sys.argv[1]))" "$TMPDIR/bg-check/agy"`, and run `mkdir -p "$TMPDIR/bg-check/home"`.

Then, as two separate Bash calls with the sandbox disabled (as the slash commands run the shim):

1. `bash "$TMPDIR/bg-check/env.sh" ask --sealed --background -- hi` returns the launch line at once. Note the `jobId`.
2. After at least 25 s (do other work, or use a Monitor until-loop; foreground `sleep` is blocked), `bash "$TMPDIR/bg-check/env.sh" result <jobId>` must print status `ok` with `text` `fake answer`.

If the second call reports `lost`, the assumption failed: stop, record the output, and return to the spec with your human partner. Delete `$TMPDIR/bg-check` afterwards.

- [ ] **Step 9: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/background.py plugins/agy-hp/lib/agy_hp/contract.py plugins/agy-hp/lib/agy_hp/cli.py tests/conftest.py tests/test_background.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: run ask and review as detached jobs with --background"
```

---

### Task 8: Live tests for background review and cancel

**Risk tier:** standard — new live tests only; they run against the real agy outside the sandbox.

**Depends on:** Task 7

**Files:**
- Modify: `tests/live/test_e2e_live.py`

**Interfaces:**
- Consumes: Task 2's `review_schema.check`; Task 7's `--background`, Task 3's `wait` and `result`, Task 4's `cancel`; the live file's existing `_shim(ws, *args)` and `probes._workspace()`.
- Produces: `test_background_review_with_builtin_schema`, `test_background_cancel_leaves_no_agy`.

**Mirror:** `tests/live/test_e2e_live.py:289-318` (`test_schema_output`).

- [ ] **Step 1: Write the live tests**

Add `import time` to the imports, add `review_schema` to `from agy_hp import ...`, and append:

```python
def _git(ws: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(ws), *args], check=True, capture_output=True)


def test_background_review_with_builtin_schema() -> None:
    with probes._workspace() as (ws, outside):
        _git(ws, "init", "-q", "-b", "main")
        _git(ws, "config", "user.email", "t@example.invalid")
        _git(ws, "config", "user.name", "t")
        (ws / "calc.py").write_text("def div(a, b):\n    return a / b\n")
        _git(ws, "add", "calc.py")
        _git(ws, "commit", "-q", "-m", "i")
        (ws / "calc.py").write_text("def div(a, b):\n    return a // b\n")
        brief = outside / "brief.md"
        brief.write_text("Requirement: div must keep true division.")
        launched = _shim(
            ws, "review", "--background", "--input", str(brief), "--schema", "builtin:review"
        )
        assert launched["status"] == "started", launched
        job = str(launched["jobId"])
        waited = _shim(ws, "wait", job, "--timeout", "600")
        assert waited["status"] == "ok", waited
        out = _shim(ws, "result", job)
        # A sealed reviewer may try a read and be denied; the answer still
        # passed the shape check, which runs before denial classification.
        assert out["status"] in ("ok", "denied"), out
        answer = json.loads((Path(str(out["runDir"])) / "result.md").read_text())
        assert review_schema.check(answer) is None


def test_background_cancel_leaves_no_agy() -> None:
    with probes._workspace() as (ws, _outside):
        launched = _shim(
            ws,
            "ask",
            "--sealed",
            "--background",
            "--",
            "Write a 3000-word essay on the history of timekeeping.",
        )
        job, run_dir = str(launched["jobId"]), Path(str(launched["runDir"]))
        deadline = time.monotonic() + 60
        while not (run_dir / "events.jsonl").exists() and time.monotonic() < deadline:
            time.sleep(0.5)
        out = _shim(ws, "cancel", job)
        if out["status"] == "running":
            _shim(ws, "wait", job, "--timeout", "60")
            out = _shim(ws, "result", job)
        assert (out["status"], out["reason"]) == ("interrupted", "the job was cancelled"), out
        # agy's argv names the run directory (--settings, --log-file).
        deadline = time.monotonic() + 10
        listing = ""
        while time.monotonic() < deadline:
            listing = subprocess.run(
                ["ps", "-A", "-o", "args="], capture_output=True, text=True, check=True
            ).stdout
            if str(run_dir) not in listing:
                break
            time.sleep(0.5)
        assert str(run_dir) not in listing
```

- [ ] **Step 2: Run the offline checks**

Run: `.venv/bin/python -m pytest -q` (live tests skip without `AGY_HP_LIVE=1`)
Expected: PASS.

Run separately: `ruff check .`, `ruff format --check .`, `mypy --python-executable .venv/bin/python`
Expected: no findings.

- [ ] **Step 3: Run the new live tests**

These need network access and agy authentication, so run them with the Bash sandbox disabled. `AGY_BIN` is already set in the session environment.

Run: `bash scripts/live-tests -k "background"`
Expected: 2 passed. If `test_background_review_with_builtin_schema` fails because agy rejects the schema (`not-ready` with `INVALID_ARGUMENT` in `job-stderr.txt` or the run's `stderr.txt`), stop and report: the spec's measured schema compatibility no longer holds.

- [ ] **Step 4: Commit**

```bash
git add tests/live/test_e2e_live.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "test: add live checks for background review and cancel"
```
