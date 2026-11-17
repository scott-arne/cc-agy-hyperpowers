# agy-hp Triggers Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use hyperpowers:subagent-driven-development (recommended) or hyperpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. A correction added during execution that alters one of the spec's decisions names it: `Correction (<date>), decision <N> (<title>):`.

**Spec:** docs/hyperpowers/specs/2026-11-16-agy-hp-triggers-design.md

**Goal:** Let Claude Code run agy on its own at four user-chosen moments (change done, before a commit, stuck on a bug, before presenting a design), each off until the user turns it on in `/agy-hp:setup`.

**Architecture:** A new `config` module reads and writes `~/.config/agy-hp/config.json` (or `$XDG_CONFIG_HOME/agy-hp/config.json`). A new `session_context` module turns the enabled triggers into instruction text, which `agy-hp session-context` prints as SessionStart hook JSON; the plugin's `hooks/hooks.json` runs it at every session start. `agy-hp config` reads and writes the settings for `/agy-hp:setup`, and `review --staged` reviews the index for the commit trigger.

**Tech Stack:** Python 3.9+ standard library behind the `bin/agy-hp` shim; pytest, ruff (`ruff check`, `ruff format`), `mypy --strict`; Claude Code plugin command files and `hooks/hooks.json`.

## Global Constraints

- Every v1 and companion global constraint applies unchanged: read-only with no commands, Python 3.9+ standard library only at runtime behind the `bin/agy-hp` shim, the dev tooling (pytest, Hypothesis, ruff with `ruff format`, `mypy --strict` over `lib/` and `tests/`, shellcheck), reST docstrings, no secrets in the repository, the leak scan before every commit, and never `--dangerously-skip-permissions` or caller-supplied agy flags.
- agy-hp never edits Claude Code settings files or anything under `~/.claude`. The only file this spec adds that agy-hp writes is its own config file.
- The four trigger names are `change-done`, `commit`, `stuck` and `design`, always in that order.
- Leak scan before each commit: `git diff --cached | python3 ~/.claude/scripts/realval-scan.py` must print `hits: 0`.
- Commit messages: one conventional-commit subject line, no `Co-Authored-By` or any other attribution line.
- Comments explain why, not what. No emojis anywhere.
- Run tests with `.venv/bin/pytest`. `ruff` and `mypy` are on `PATH`. A test that fails with `Operation not permitted` from `ps` is the Bash sandbox, not the code: rerun that command outside the sandbox.
- **Merge-expected files:** `plugins/agy-hp/lib/agy_hp/cli.py`, `tests/test_commands.py`

## Grounding

- Module shape, docstrings, status-carrying exception: `plugins/agy-hp/lib/agy_hp/gitdiff.py:1-68` (module docstring with rationale, `DiffError(status, reason)` with `# noqa: D107`).
- Private directories and exclusive private files: `plugins/agy-hp/lib/agy_hp/fsafe.py:30-76` (`ensure_private_dir`, `write_new_file` with `O_EXCL | O_NOFOLLOW` and mode 0600, temporary name `.{name}.{token_hex(4)}.tmp`).
- Bounded read without following symlinks: `plugins/agy-hp/lib/agy_hp/fsafe.py:79-109` (`read_private_file`, reads one byte past the limit).
- Subcommand parsers and always-JSON commands: `plugins/agy-hp/lib/agy_hp/cli.py:69` (`_ALWAYS_JSON`) and `cli.py:81-126` (`_parser`, job commands accept and ignore `--format`).
- Error output in a command's own shape: `plugins/agy-hp/lib/agy_hp/cli.py:204-209` (`_emit_any`, list commands print the jobs object).
- Top-level dispatch, pruning, catch-all: `plugins/agy-hp/lib/agy_hp/cli.py:737-814` (`main`, `_dispatch`).
- Shim path: `plugins/agy-hp/lib/agy_hp/locate.py:177-182` (`shim_path`).
- Review diff: `plugins/agy-hp/lib/agy_hp/gitdiff.py:249-360` (`build_review_diff`).
- Test isolation: `tests/conftest.py` fixture `isolated_home` (autouse, sets `HOME` for non-live tests).
- Shim-level CLI tests: `tests/test_cli.py:29-63` (`SHIM`, `run`, `run_json`) and in-process tests with umask restore: `tests/test_cli.py:383-395` (`_main_json`).
- Git fixture repositories: `tests/test_gitdiff.py:17-31` (`_git`, `repo` fixture) and `tests/test_cli.py:681-693` (`_init_repo`).
- Command file content tests: `tests/test_commands.py:1-124`.
- Plugin SessionStart hook file: none in this repository; the format follows Claude Code's plugin `hooks/hooks.json` (`{"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": ..., "timeout": 5}]}]}}`).
- Config file reader and writer: none: no existing pattern for a user-level config file; Task 1 builds it on the fsafe conventions above.

---

### Task 1: Config module

**Risk tier:** high — writes a durable user file outside Claude's sandbox and refuses symlinks; crash and failure semantics are part of the contract.

**Depends on:** none

**Files:**
- Create: `plugins/agy-hp/lib/agy_hp/config.py`
- Create: `tests/test_config.py`
- Modify: `tests/conftest.py` (fixture `isolated_home`)

**Interfaces:**
- Consumes: `fsafe.ensure_private_dir(path: Path) -> Path`, `fsafe.UnsafePathError`.
- Produces:
  - `config.TRIGGERS: tuple[str, ...] = ("change-done", "commit", "stuck", "design")`
  - `config.MAX_BYTES: int = 65536`
  - `config.ConfigError(status: str, reason: str)` with attributes `.status` (`"usage-error"` or `"error"`) and `.reason`
  - `config.NotDurableError(triggers: dict[str, bool], cause: OSError)`, a `ConfigError` subclass with status `"error"`, reason `"the new settings are in place but may not survive a crash: <cause>"` and attribute `.triggers`
  - `config.all_off() -> dict[str, bool]`
  - `config.config_path() -> Path`
  - `config.read_triggers(path: Path) -> dict[str, bool]` (raises `ConfigError`)
  - `config.parse_list(value: str) -> dict[str, bool]` (raises `ConfigError` with status `usage-error`)
  - `config.write_triggers(path: Path, triggers: Mapping[str, bool]) -> dict[str, bool]` (raises `ConfigError` or `NotDurableError`; returns the settings written)

**Mirror:** `plugins/agy-hp/lib/agy_hp/gitdiff.py:58-68` for the exception, `plugins/agy-hp/lib/agy_hp/fsafe.py:56-109` for file handling, `tests/test_fsafe.py` for test shape.

Behaviour (from the spec's Config section):

- `config_path()` is `$XDG_CONFIG_HOME/agy-hp/config.json` when `XDG_CONFIG_HOME` is a non-empty absolute path, otherwise `~/.config/agy-hp/config.json`.
- Reading: a missing file means all off. A symlink or non-regular entry is refused with a reason that names the entry and ends `remove it, then run /agy-hp:setup again`. A file over 64 KiB, invalid JSON, a non-object, a `schema` other than the integer 1 (`true` does not count), a non-object `triggers`, or a known trigger with a non-boolean value is malformed: reason `<path> is not a valid agy-hp config: <detail>`. A missing `triggers` key and a known trigger absent from `triggers` read as off. Unknown keys are ignored.
- Writing: the directory comes from `fsafe.ensure_private_dir`; an existing `config.json` that is a symlink or not a regular file is refused (same "remove it" reason); a malformed regular file is replaced. The temporary file is created with `O_EXCL | O_NOFOLLOW`, mode 0600, flushed and fsynced, then renamed over `config.json` (the commit point), then the directory is fsynced. A failure or interrupt before the rename removes the temporary file and keeps the old file. A directory fsync failure raises `NotDurableError`.

- [ ] **Step 1: Isolate `XDG_CONFIG_HOME` in every non-live test**

Without this, a developer's own `XDG_CONFIG_HOME` would send test writes to their real config. In `tests/conftest.py`, change the end of `isolated_home` from:

```python
    if request.node.get_closest_marker("live"):
        return
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
```

to:

```python
    if request.node.get_closest_marker("live"):
        return
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    # A developer's own XDG_CONFIG_HOME would point config writes at their real file.
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
```

and update its docstring's first line to `"""Point HOME at an empty directory and drop XDG_CONFIG_HOME for every non-live test.`

- [ ] **Step 2: Write the failing tests**

Create `tests/test_config.py`:

```python
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from agy_hp import config

ALL_OFF = {"change-done": False, "commit": False, "stuck": False, "design": False}


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "cfg" / "agy-hp" / "config.json"


def _write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text(data if isinstance(data, str) else json.dumps(data))


def test_config_path_defaults_to_home() -> None:
    assert config.config_path() == Path.home() / ".config" / "agy-hp" / "config.json"


def test_config_path_uses_absolute_xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert config.config_path() == tmp_path / "xdg" / "agy-hp" / "config.json"


@pytest.mark.parametrize("value", ["", "relative/dir"])
def test_config_path_ignores_empty_or_relative_xdg(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", value)
    assert config.config_path() == Path.home() / ".config" / "agy-hp" / "config.json"


def test_missing_file_is_all_off(path: Path) -> None:
    assert config.read_triggers(path) == ALL_OFF


def test_valid_file(path: Path) -> None:
    _write(path, {"schema": 1, "triggers": {**ALL_OFF, "commit": True, "design": True}})
    assert config.read_triggers(path) == {**ALL_OFF, "commit": True, "design": True}


def test_absent_trigger_is_off_and_unknown_keys_are_ignored(path: Path) -> None:
    _write(path, {"schema": 1, "extra": [1], "triggers": {"stuck": True, "later": "x"}})
    assert config.read_triggers(path) == {**ALL_OFF, "stuck": True}


def test_missing_triggers_object_is_all_off(path: Path) -> None:
    _write(path, {"schema": 1})
    assert config.read_triggers(path) == ALL_OFF


@pytest.mark.parametrize(
    ("content", "detail"),
    [
        ("{not json", "not valid JSON"),
        ("[" * 100000 + "]" * 100000, "larger than 65536 bytes"),
        # Deep nesting raises RecursionError on some Pythons and parses as a
        # list on others; both must be refused.
        ("[" * 30000 + "]" * 30000, "config: it is not"),
        ("[1, 2]", "not a JSON object"),
        ('{"schema": 2, "triggers": {}}', "schema must be 1"),
        ('{"schema": true, "triggers": {}}', "schema must be 1"),
        ('{"triggers": {}}', "schema must be 1"),
        ('{"schema": 1, "triggers": []}', "triggers must be an object"),
        ('{"schema": 1, "triggers": {"commit": "yes"}}', "trigger commit must be true or false"),
        ('{"schema": 1, "triggers": {"stuck": 1}}', "trigger stuck must be true or false"),
    ],
)
def test_malformed_file_is_an_error(path: Path, content: str, detail: str) -> None:
    _write(path, content)
    with pytest.raises(config.ConfigError) as info:
        config.read_triggers(path)
    assert info.value.status == "error"
    assert info.value.reason.startswith(f"{path} is not a valid agy-hp config: ")
    assert detail in info.value.reason


def test_invalid_utf8_is_malformed(path: Path) -> None:
    path.parent.mkdir(parents=True, mode=0o700)
    path.write_bytes(b'{"schema": 1, "triggers": {"\xff": true}}')
    with pytest.raises(config.ConfigError) as info:
        config.read_triggers(path)
    assert "not valid JSON" in info.value.reason


def test_symlink_is_refused_on_read(path: Path, tmp_path: Path) -> None:
    target = tmp_path / "real.json"
    target.write_text(json.dumps({"schema": 1, "triggers": {"commit": True}}))
    path.parent.mkdir(parents=True, mode=0o700)
    path.symlink_to(target)
    with pytest.raises(config.ConfigError) as info:
        config.read_triggers(path)
    assert info.value.status == "error"
    assert info.value.reason == f"{path} is a symlink; remove it, then run /agy-hp:setup again"


@pytest.mark.parametrize("kind", ["fifo", "directory"])
def test_non_regular_entry_is_refused_on_read(path: Path, kind: str) -> None:
    path.parent.mkdir(parents=True, mode=0o700)
    if kind == "fifo":
        os.mkfifo(path)
    else:
        path.mkdir()
    with pytest.raises(config.ConfigError) as info:
        config.read_triggers(path)
    assert info.value.reason == (
        f"{path} is not a regular file; remove it, then run /agy-hp:setup again"
    )


@pytest.mark.parametrize(
    ("value", "on"),
    [
        ("none", []),
        ("commit", ["commit"]),
        ("design,change-done", ["design", "change-done"]),
        ("change-done,commit,stuck,design", ["change-done", "commit", "stuck", "design"]),
    ],
)
def test_parse_list(value: str, on: list[str]) -> None:
    assert config.parse_list(value) == {**ALL_OFF, **dict.fromkeys(on, True)}


@pytest.mark.parametrize(
    ("value", "detail"),
    [
        ("bogus", "unknown trigger 'bogus'"),
        ("", "empty element"),
        ("commit,", "empty element"),
        ("commit,commit", "named twice"),
        ("none,commit", "cannot be combined"),
        ("commit,none", "cannot be combined"),
        ("Commit", "unknown trigger 'Commit'"),
    ],
)
def test_parse_list_refuses(value: str, detail: str) -> None:
    with pytest.raises(config.ConfigError) as info:
        config.parse_list(value)
    assert info.value.status == "usage-error"
    assert detail in info.value.reason


def test_write_creates_private_file_and_directory(path: Path) -> None:
    written = config.write_triggers(path, {"commit": True})
    assert written == {**ALL_OFF, "commit": True}
    assert json.loads(path.read_text()) == {"schema": 1, "triggers": written}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert config.read_triggers(path) == written
    assert [p.name for p in path.parent.iterdir()] == ["config.json"]


def test_write_drops_unknown_keys_and_replaces_malformed_file(path: Path) -> None:
    _write(path, {"schema": 1, "extra": 1, "triggers": {"later": True}})
    config.write_triggers(path, {"stuck": True})
    assert json.loads(path.read_text()) == {"schema": 1, "triggers": {**ALL_OFF, "stuck": True}}
    _write(path, "{broken")
    config.write_triggers(path, {})
    assert config.read_triggers(path) == ALL_OFF


def test_write_refuses_symlinked_file(path: Path, tmp_path: Path) -> None:
    target = tmp_path / "real.json"
    target.write_text("{}")
    path.parent.mkdir(parents=True, mode=0o700)
    path.symlink_to(target)
    with pytest.raises(config.ConfigError) as info:
        config.write_triggers(path, {"commit": True})
    assert info.value.reason == f"{path} is a symlink; remove it, then run /agy-hp:setup again"
    assert target.read_text() == "{}"
    assert path.is_symlink()


def test_write_refuses_non_regular_file(path: Path) -> None:
    path.parent.mkdir(parents=True, mode=0o700)
    path.mkdir()
    with pytest.raises(config.ConfigError) as info:
        config.write_triggers(path, {"commit": True})
    assert "is not a regular file; remove it" in info.value.reason
    assert path.is_dir()


def test_write_refuses_symlinked_directory(path: Path, tmp_path: Path) -> None:
    real = tmp_path / "elsewhere"
    real.mkdir(mode=0o700)
    path.parent.parent.mkdir(parents=True)
    path.parent.symlink_to(real)
    with pytest.raises(config.ConfigError) as info:
        config.write_triggers(path, {"commit": True})
    assert info.value.status == "error"
    assert list(real.iterdir()) == []


def test_write_fsyncs_file_then_directory(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced: list[tuple[bool, int]] = []
    real_fsync = os.fsync

    def spy(fd: int) -> None:
        st = os.fstat(fd)
        synced.append((stat.S_ISDIR(st.st_mode), st.st_ino))
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy)
    config.write_triggers(path, {"design": True})
    assert synced == [(False, path.stat().st_ino), (True, path.parent.stat().st_ino)]


def test_failure_before_rename_keeps_old_file(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config.write_triggers(path, {"stuck": True})
    before = path.read_bytes()

    def no_space(_self: Path, _target: object) -> Path:
        raise OSError(28, "No space left on device")

    # Path.replace, not os.replace: on Python 3.9 and 3.10 Path binds
    # os.replace at import time, so patching os would not reach it.
    monkeypatch.setattr(Path, "replace", no_space)
    with pytest.raises(config.ConfigError) as info:
        config.write_triggers(path, {"commit": True})
    assert not isinstance(info.value, config.NotDurableError)
    assert info.value.status == "error"
    assert "No space left on device" in info.value.reason
    assert path.read_bytes() == before
    assert [p.name for p in path.parent.iterdir()] == ["config.json"]


def test_interrupted_write_keeps_old_file(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config.write_triggers(path, {"stuck": True})
    before = path.read_bytes()

    def interrupted(_self: Path, _target: object) -> Path:
        raise KeyboardInterrupt

    monkeypatch.setattr(Path, "replace", interrupted)
    with pytest.raises(KeyboardInterrupt):
        config.write_triggers(path, {"commit": True})
    assert path.read_bytes() == before
    assert [p.name for p in path.parent.iterdir()] == ["config.json"]


def test_directory_fsync_failure_reports_written_settings(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_fsync = os.fsync

    def fail_on_directory(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(5, "Input/output error")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fail_on_directory)
    with pytest.raises(config.NotDurableError) as info:
        config.write_triggers(path, {"commit": True})
    assert info.value.status == "error"
    assert info.value.reason.startswith(
        "the new settings are in place but may not survive a crash: "
    )
    assert info.value.triggers == {**ALL_OFF, "commit": True}
    assert config.read_triggers(path) == {**ALL_OFF, "commit": True}
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_config.py -q`
Expected: collection error, `ImportError: cannot import name 'config' from 'agy_hp'`.

- [ ] **Step 4: Write the module**

Create `plugins/agy-hp/lib/agy_hp/config.py`:

```python
"""The user-level agy-hp config: which triggers Claude runs agy at on its own.

Every trigger is off unless the file turns it on, and a file that cannot be
read turns them all off, so a damaged config never starts an agy run.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import stat
from pathlib import Path
from typing import TYPE_CHECKING

from agy_hp import fsafe

if TYPE_CHECKING:
    from collections.abc import Mapping

TRIGGERS: tuple[str, ...] = ("change-done", "commit", "stuck", "design")
SCHEMA = 1
MAX_BYTES = 64 * 1024
_USAGE = "usage-error"
_ERROR = "error"


class ConfigError(Exception):
    """The config cannot be read or written, or a trigger list is invalid.

    :param status: Contract status (``usage-error`` or ``error``).
    :param reason: Human-readable cause.
    """

    def __init__(self, status: str, reason: str) -> None:  # noqa: D107 - documented on the class
        super().__init__(reason)
        self.status = status
        self.reason = reason


class NotDurableError(ConfigError):
    """The new file replaced the old one, but the directory fsync after it failed.

    :param triggers: The settings written, which every reader now sees.
    :param cause: The failed fsync.
    """

    def __init__(self, triggers: dict[str, bool], cause: OSError) -> None:  # noqa: D107 - documented on the class
        super().__init__(
            _ERROR, f"the new settings are in place but may not survive a crash: {cause}"
        )
        self.triggers = triggers


def all_off() -> dict[str, bool]:
    """Return every trigger set to off.

    :returns: A new mapping from each trigger name to ``False``.
    """
    return dict.fromkeys(TRIGGERS, False)


def config_path() -> Path:
    """Return the config file path without touching the filesystem.

    :returns: ``$XDG_CONFIG_HOME/agy-hp/config.json`` when the variable is a
        non-empty absolute path, otherwise ``~/.config/agy-hp/config.json``.
    """
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    # The XDG spec says a relative value is invalid and must be ignored.
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".config"
    return base / "agy-hp" / "config.json"


def _remove_it(path: Path, what: str) -> ConfigError:
    # /agy-hp:setup looks for "remove it" to tell a refused entry from a
    # malformed file that a write would replace.
    return ConfigError(_ERROR, f"{path} is {what}; remove it, then run /agy-hp:setup again")


def _malformed(path: Path, detail: str) -> ConfigError:
    return ConfigError(_ERROR, f"{path} is not a valid agy-hp config: {detail}")


def _entry_exists(path: Path) -> bool:
    """Report whether ``path`` exists, refusing anything but a regular file."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        raise _remove_it(path, "a symlink")
    if not stat.S_ISREG(st.st_mode):
        raise _remove_it(path, "not a regular file")
    return True


def read_triggers(path: Path) -> dict[str, bool]:
    """Read the trigger settings.

    :param path: The config file, normally :func:`config_path`.
    :returns: Every trigger name mapped to whether it is on; all off when
        the file does not exist.
    :raises ConfigError: With status ``error`` when the file is a symlink,
        not a regular file, unreadable or malformed.
    """
    try:
        if not _entry_exists(path):
            return all_off()
        # O_NONBLOCK: an entry swapped for a FIFO after the check must not
        # hang the SessionStart hook until its timeout.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                raise _remove_it(path, "not a regular file")
            # One byte past the limit: the file may have grown since the check.
            raw = fh.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return all_off()
    except OSError as exc:
        raise ConfigError(_ERROR, f"cannot read {path}: {exc}") from exc
    return _parse(path, raw)


def _parse(path: Path, raw: bytes) -> dict[str, bool]:
    if len(raw) > MAX_BYTES:
        raise _malformed(path, f"it is larger than {MAX_BYTES} bytes")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        # ValueError covers both bad UTF-8 and bad JSON; deep nesting within
        # the size limit raises RecursionError.
        raise _malformed(path, "it is not valid JSON") from exc
    if not isinstance(data, dict):
        raise _malformed(path, "it is not a JSON object")
    schema = data.get("schema")
    # bool is an int subclass, so true would otherwise pass as 1.
    if type(schema) is not int or schema != SCHEMA:
        raise _malformed(path, f"schema must be {SCHEMA}")
    triggers = data.get("triggers", {})
    if not isinstance(triggers, dict):
        raise _malformed(path, "triggers must be an object")
    settings = all_off()
    for name in TRIGGERS:
        value = triggers.get(name, False)
        if not isinstance(value, bool):
            raise _malformed(path, f"trigger {name} must be true or false")
        settings[name] = value
    return settings


def parse_list(value: str) -> dict[str, bool]:
    """Turn a ``--triggers`` value into settings.

    :param value: Comma-separated trigger names, or ``none``.
    :returns: The named triggers on and the rest off.
    :raises ConfigError: With status ``usage-error`` for an unknown, empty
        or repeated element, or ``none`` combined with names.
    """
    items = value.split(",")
    settings = all_off()
    if items == ["none"]:
        return settings
    for item in items:
        if not item:
            msg = "--triggers has an empty element"
            raise ConfigError(_USAGE, msg)
        if item == "none":
            msg = "--triggers none cannot be combined with trigger names"
            raise ConfigError(_USAGE, msg)
        if item not in settings:
            msg = f"unknown trigger {item!r}; choose from {', '.join(TRIGGERS)} or none"
            raise ConfigError(_USAGE, msg)
        if settings[item]:
            msg = f"trigger {item} is named twice"
            raise ConfigError(_USAGE, msg)
        settings[item] = True
    return settings


def write_triggers(path: Path, triggers: Mapping[str, bool]) -> dict[str, bool]:
    """Replace the config file with ``triggers``.

    The rename is the commit point: a failure before it keeps the old file,
    and a crash leaves either the old file or the new one.

    :param path: The config file, normally :func:`config_path`.
    :param triggers: Settings to write; missing triggers are written as off.
    :returns: The settings written.
    :raises ConfigError: When the directory or an existing entry is unsafe,
        or the write fails before the rename.
    :raises NotDurableError: When the directory fsync after the rename fails.
    """
    settings = {name: bool(triggers.get(name, False)) for name in TRIGGERS}
    directory = path.parent
    try:
        fsafe.ensure_private_dir(directory)
        _entry_exists(path)
    except (OSError, fsafe.UnsafePathError) as exc:
        raise ConfigError(_ERROR, f"cannot use {directory}: {exc}") from exc
    data = (json.dumps({"schema": SCHEMA, "triggers": settings}) + "\n").encode()
    tmp = directory / f".{path.name}.{secrets.token_hex(4)}.tmp"
    created = committed = False
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        created = True
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)
        committed = True
    except OSError as exc:
        raise ConfigError(_ERROR, f"cannot write {path}: {exc}") from exc
    finally:
        # finally, not except: the CLI turns SIGINT and SIGTERM into a
        # BaseException, and an interrupted write must not leave the file behind.
        if created and not committed:
            with contextlib.suppress(OSError):
                tmp.unlink()
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError as exc:
        raise NotDurableError(settings, exc) from exc
    return settings
```

Note: `_entry_exists` raises `ConfigError`, which is neither `OSError` nor `UnsafePathError`, so its "remove it" reason reaches the caller unchanged; only an `OSError` from `lstat` itself is wrapped as `cannot use <directory>`.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_config.py tests/test_fsafe.py -q`
Expected: all pass.

- [ ] **Step 6: Lint and type-check**

Run: `ruff check plugins/agy-hp/lib/agy_hp/config.py tests/test_config.py tests/conftest.py && ruff format --check plugins/agy-hp/lib/agy_hp/config.py tests/test_config.py tests/conftest.py && mypy`
Expected: no findings. Fix any by the narrowest change (for a too-long `noqa` line, wrap the signature).

- [ ] **Step 7: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/config.py tests/test_config.py tests/conftest.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: add the agy-hp trigger config file"
```

---

### Task 2: `agy-hp config` command

**Risk tier:** high — the CLI entry point that drives the durable config writer, and its JSON output is what `/agy-hp:setup` trusts to decide whether to write.

**Depends on:** Task 1

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/cli.py` (imports, `_ALWAYS_JSON`, `_parser`, `_emit_any`, new `_config_object` and `_config`, `_dispatch`)
- Create: `tests/test_cli_config.py`

**Interfaces:**
- Consumes: everything Task 1 produces.
- Produces: `agy-hp config [--triggers LIST] [--format text|json]`, printing one line `{"status", "exitCode", "reason", "path", "triggers"}` on every exit path (`path` is null only when the path itself cannot be determined). Exit codes: 0 ok, 2 usage-error, 5 error. Task 5's `setup.md` relies on this shape.

**Mirror:** `plugins/agy-hp/lib/agy_hp/cli.py:204-209` (`_emit_any`), `cli.py:603-620` (`_job_command`) and `cli.py:574-591` (`_cancel`, holding signals with `pthread_sigmask` around a commit point); tests mirror `tests/test_cli.py:29-63` and `tests/test_cli.py:383-395`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_cli_config.py`:

```python
from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from agy_hp import cli, config

if TYPE_CHECKING:
    from collections.abc import Mapping

SHIM = Path(__file__).resolve().parents[1] / "plugins" / "agy-hp" / "bin" / "agy-hp"
KEYS = {"status", "exitCode", "reason", "path", "triggers"}
ALL_OFF = {"change-done": False, "commit": False, "stuck": False, "design": False}


def _path() -> Path:
    return Path.home() / ".config" / "agy-hp" / "config.json"


def run_config(*args: str) -> tuple[int, dict[str, object]]:
    proc = subprocess.run([str(SHIM), "config", *args], capture_output=True, text=True, check=False)
    lines = proc.stdout.splitlines()
    assert len(lines) == 1, (proc.stdout, proc.stderr)
    out = json.loads(lines[0])
    assert isinstance(out, dict)
    assert set(out) == KEYS
    assert out["exitCode"] == proc.returncode
    assert out["path"] == str(_path())
    return proc.returncode, out


def main_config(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, object]]:
    old = os.umask(0o022)
    os.umask(old)
    try:
        code = cli.main(["config", *args])
    finally:
        os.umask(old)  # cli.main sets umask 077 for the whole test process.
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1, lines
    out = json.loads(lines[0])
    assert isinstance(out, dict)
    assert set(out) == KEYS
    assert out["exitCode"] == code
    return code, out


def test_read_without_a_file() -> None:
    code, out = run_config()
    assert (code, out["status"], out["reason"], out["triggers"]) == (0, "ok", None, ALL_OFF)
    assert not _path().exists()


@pytest.mark.parametrize(
    ("value", "on"),
    [("commit,stuck", ["commit", "stuck"]), ("none", []), ("design", ["design"])],
)
def test_write_then_read(value: str, on: list[str]) -> None:
    expected = {**ALL_OFF, **dict.fromkeys(on, True)}
    code, out = run_config("--triggers", value)
    assert (code, out["status"], out["triggers"]) == (0, "ok", expected)
    assert json.loads(_path().read_text()) == {"schema": 1, "triggers": expected}
    assert stat.S_IMODE(_path().stat().st_mode) == 0o600
    assert stat.S_IMODE(_path().parent.stat().st_mode) == 0o700
    assert run_config()[1]["triggers"] == expected


@pytest.mark.parametrize("value", ["bogus", "", "commit,commit", "none,commit", "commit,"])
def test_bad_lists_write_nothing(value: str) -> None:
    code, out = run_config("--triggers", value)
    assert (code, out["status"], out["triggers"]) == (2, "usage-error", ALL_OFF)
    assert isinstance(out["reason"], str)
    assert not _path().exists()


@pytest.mark.parametrize("args", [["--bogus"], ["--triggers"], ["--format", "xml"]])
def test_parse_errors_keep_the_config_shape(args: list[str]) -> None:
    code, out = run_config(*args)
    assert (code, out["status"], out["triggers"]) == (2, "usage-error", ALL_OFF)


def test_format_text_still_prints_json() -> None:
    code, out = run_config("--format", "text")
    assert (code, out["status"]) == (0, "ok")


def test_unreadable_file_is_an_error() -> None:
    _path().parent.mkdir(parents=True, mode=0o700)
    _path().write_text("{broken")
    code, out = run_config()
    assert (code, out["status"], out["triggers"]) == (5, "error", ALL_OFF)
    assert "is not a valid agy-hp config" in str(out["reason"])


def test_symlinked_file_is_refused() -> None:
    _path().parent.mkdir(parents=True, mode=0o700)
    target = _path().parent / "real.json"
    target.write_text("{}")
    _path().symlink_to(target)
    code, out = run_config("--triggers", "commit")
    assert (code, out["status"], out["triggers"]) == (5, "error", ALL_OFF)
    assert "remove it" in str(out["reason"])
    assert target.read_text() == "{}"


def test_xdg_config_home_moves_the_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    proc = subprocess.run(
        [str(SHIM), "config", "--triggers", "stuck"], capture_output=True, text=True, check=False
    )
    out = json.loads(proc.stdout)
    assert out["path"] == str(tmp_path / "xdg" / "agy-hp" / "config.json")
    assert (tmp_path / "xdg" / "agy-hp" / "config.json").is_file()


def test_not_durable_reports_the_written_settings(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    written = {**ALL_OFF, "commit": True}

    def not_durable(_path: Path, _triggers: object) -> dict[str, bool]:
        raise config.NotDurableError(written, OSError(5, "Input/output error"))

    monkeypatch.setattr(config, "write_triggers", not_durable)
    code, out = main_config(capsys, "--triggers", "commit")
    assert (code, out["status"], out["triggers"]) == (5, "error", written)
    assert str(out["reason"]).startswith("the new settings are in place but may not survive")


def test_internal_error_keeps_the_config_shape(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_path: Path) -> dict[str, bool]:
        msg = "unexpected"
        raise RuntimeError(msg)

    monkeypatch.setattr(config, "read_triggers", boom)
    code, out = main_config(capsys)
    assert (code, out["status"], out["triggers"]) == (5, "error", ALL_OFF)
    assert out["reason"] == "internal error: RuntimeError: unexpected"


def test_interrupt_during_the_write_reports_what_is_on_disk(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    real_write = config.write_triggers

    def interrupted_write(path: Path, triggers: Mapping[str, bool]) -> dict[str, bool]:
        # Delivered while _config holds the signals, so it cannot cut the
        # write short between creating the temporary file and the fsyncs.
        os.kill(os.getpid(), signal.SIGINT)
        return real_write(path, triggers)

    monkeypatch.setattr(config, "write_triggers", interrupted_write)
    code, out = main_config(capsys, "--triggers", "commit")
    assert (code, out["status"], out["triggers"]) == (0, "ok", {**ALL_OFF, "commit": True})
    assert json.loads(_path().read_text())["triggers"] == {**ALL_OFF, "commit": True}
    assert [p.name for p in _path().parent.iterdir()] == ["config.json"]


@pytest.mark.parametrize("args", [[], ["--bogus"]])
def test_unresolvable_path_keeps_the_config_shape(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    def no_home() -> Path:
        msg = "Could not determine home directory."
        raise RuntimeError(msg)

    monkeypatch.setattr(config, "config_path", no_home)
    code, out = main_config(capsys, *args)
    assert out["path"] is None
    assert out["triggers"] == ALL_OFF
    assert (code, out["status"]) == ((5, "error") if not args else (2, "usage-error"))
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_cli_config.py -q`
Expected: FAIL; the shim prints a 13-key usage-error object (`invalid choice: 'config'`), so the `set(out) == KEYS` assertions fail.

- [ ] **Step 3: Implement the command**

In `plugins/agy-hp/lib/agy_hp/cli.py`:

1. Add `config` to the `from agy_hp import (...)` list, in alphabetical order after `claude_rules`.
2. Change `_ALWAYS_JSON` to:

```python
_ALWAYS_JSON = ("preflight", "validate", "config", "status", "wait", "result", "cancel")
```

3. In `_parser()`, after the `for name in ("preflight", "validate"):` loop, add:

```python
    sp = sub.add_parser("config", allow_abbrev=False)
    sp.add_argument("--triggers", help="comma-separated triggers to turn on, or none")
    # Accepted and ignored: config always prints JSON.
    sp.add_argument("--format", choices=("text", "json"), default="json")
```

4. Add these three functions directly above `_emit_any`:

```python
def _config_object(
    status: str, code: int, reason: Optional[str], path: Optional[Path], triggers: dict[str, bool]
) -> dict[str, object]:
    return {
        "status": status,
        "exitCode": code,
        "reason": reason,
        "path": None if path is None else str(path),
        "triggers": triggers,
    }


def _config_path_or_none() -> Optional[Path]:
    # The error path must print its line even when the path itself is what
    # failed (Path.home() raises without HOME or a passwd entry).
    try:
        return config.config_path()
    except Exception:  # noqa: BLE001 - the JSON contract must hold on every path.
        return None


def _config(args: argparse.Namespace) -> int:
    path = config.config_path()
    status, reason = "ok", None
    # Signals are held from before the write until the line is printed, as in
    # _cancel: an interrupt can then neither leave the temporary file nor skip
    # the directory fsync after the rename, and the line always reports what
    # is on disk. _print_final ignores both signals, so any that arrived in
    # the meantime are discarded when the mask is restored.
    held = signal.pthread_sigmask(signal.SIG_BLOCK, _SIGNALS)
    try:
        try:
            if args.triggers is None:
                triggers = config.read_triggers(path)
            else:
                triggers = config.write_triggers(path, config.parse_list(args.triggers))
        except config.NotDurableError as exc:
            # The rename already happened, so the written settings are what
            # every reader now sees.
            status, reason, triggers = exc.status, exc.reason, exc.triggers
        except config.ConfigError as exc:
            status, reason, triggers = exc.status, exc.reason, config.all_off()
        code = contract.STATUS_EXIT[status]
        _print_final(_config_object(status, code, reason, path, triggers))
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, held)
    return code
```

5. In `_emit_any`, add a branch before the `_LIST_COMMANDS` one:

```python
    if command == "config":
        path = _config_path_or_none()
        triggers = config.all_off()
        _print_final(_config_object(result.status, result.exit_code, result.reason, path, triggers))
        return result.exit_code
```

(`result.exit_code` already maps `interrupted` through the signal table, which `STATUS_EXIT` alone does not.)

6. In `_dispatch`, after the `validate` block and before `if args.command == "overlay":`, add:

```python
    if args.command == "config":
        return _config(args)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_cli_config.py tests/test_cli.py -q`
Expected: all pass.

- [ ] **Step 5: Lint and type-check**

Run: `ruff check plugins/agy-hp/lib/agy_hp/cli.py tests/test_cli_config.py && ruff format --check plugins/agy-hp/lib/agy_hp/cli.py tests/test_cli_config.py && mypy`
Expected: no findings. If ruff reports a new `PLR0911` or `C901` on `_dispatch`, widen its existing `noqa` comment rather than restructuring.

- [ ] **Step 6: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/cli.py tests/test_cli_config.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: add agy-hp config to read and set the triggers"
```

---

### Task 3: `review --staged`

**Risk tier:** high — changes the hardened review-diff builder, whose git hardening and Read-rule exclusions are a security boundary.

**Depends on:** none

**Files:**
- Modify: `plugins/agy-hp/lib/agy_hp/gitdiff.py:249-360` (`build_review_diff`)
- Modify: `plugins/agy-hp/lib/agy_hp/cli.py` (`_parser` review options, `_review_prompt`)
- Modify: `plugins/agy-hp/commands/review.md`
- Modify: `tests/test_gitdiff.py`, `tests/test_cli.py`, `tests/test_commands.py`

**Interfaces:**
- Consumes: nothing from other tasks.
- Produces: `gitdiff.build_review_diff(root: Path, base: Optional[str], patterns: Optional[Sequence[str]], *, staged: bool = False) -> ReviewDiff`; `agy-hp review --staged` (mutually exclusive with `--base`). Task 4's commit procedure text calls `review --staged --schema builtin:review`.

**Mirror:** `tests/test_gitdiff.py:41-81` for diff tests, `tests/test_cli.py:695-706` (`test_review`) for the shim-level review test.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_gitdiff.py`:

```python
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


def test_empty_index_is_usage_error(repo: Path) -> None:
    (repo / "a.txt").write_text("unstaged only\n")
    (repo / "new.txt").write_text("untracked\n")
    with pytest.raises(gitdiff.DiffError) as info:
        gitdiff.build_review_diff(repo, None, [], staged=True)
    assert (info.value.status, info.value.reason) == ("usage-error", "no staged changes to review")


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
```

Append to `tests/test_cli.py` (after `test_review`):

```python
@pytest.mark.usefixtures("fake_agy")
def test_review_staged_sends_only_the_index(project: Path, tmp_path: Path) -> None:
    _init_repo(project)
    code, out = run_json("review", "--format", "json", "--staged")
    assert (code, out["status"], out["reason"]) == (2, "usage-error", "no staged changes to review")
    (project / "a.txt").write_text("staged\n")
    subprocess.run(["git", "-C", str(project), "add", "a.txt"], check=True, capture_output=True)
    (project / "a.txt").write_text("unstaged\n")
    code, out = run_json("review", "--format", "json", "--staged")
    assert (code, out["status"]) == (0, "ok")
    argv = recorded(tmp_path)["argv"]
    assert isinstance(argv, list)
    assert "+staged" in argv[1]
    assert "unstaged" not in argv[1]


@pytest.mark.usefixtures("fake_agy", "project")
def test_review_staged_with_base_is_usage_error() -> None:
    code, out = run_json("review", "--format", "json", "--staged", "--base", "main")
    assert (code, out["status"]) == (2, "usage-error")
    assert set(out) == KEYS
```

Append to `tests/test_commands.py`:

```python
def test_review_lists_staged() -> None:
    head, _, body = _body("review").partition("\n---\n")
    assert "--staged]" in head
    assert "`--staged`" in body
    assert "no staged changes to review" in body
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_gitdiff.py tests/test_cli.py tests/test_commands.py -q -k "staged"`
Expected: FAIL with `TypeError: build_review_diff() got an unexpected keyword argument 'staged'`, `unrecognized arguments: --staged`, and the missing `[--staged]` hint.

- [ ] **Step 3: Teach `build_review_diff` the staged mode**

In `plugins/agy-hp/lib/agy_hp/gitdiff.py`, change the signature and docstring:

```python
def build_review_diff(
    root: Path, base: Optional[str], patterns: Optional[Sequence[str]], *, staged: bool = False
) -> ReviewDiff:
    """Build the diff ``review`` sends to agy.

    With ``base``: changes since the merge base (committed and uncommitted).
    Without it: ``git diff HEAD``. Untracked, non-ignored files are appended
    as new-file diffs without touching the index. With ``staged``: the index
    against ``HEAD`` only (``git diff --cached``), with no untracked files.
    Paths matching a Claude Read rule are excluded.

    :param root: Repository root.
    :param base: Base ref, or ``None``.
    :param patterns: Patterns from :func:`guards.read_patterns`.
    :param staged: Review the staged changes only; excludes ``base``.
    :returns: The diff.
    :raises guards.Blocked: When a Claude Read rule is malformed.
    :raises DiffError: Not a repository, bad base, ``staged`` with ``base``,
        empty diff, or git failure.
    """
```

Directly after the `if patterns is None:` block, add:

```python
    if staged and base is not None:
        msg = "--staged cannot be combined with --base"
        raise DiffError(_USAGE, msg)
```

After the `if base is not None:` block that sets `target`, add:

```python
    # --cached compares the index with HEAD, or with the empty tree before
    # the first commit, so the review covers exactly what a commit would take.
    revs = ("--cached",) if staged else (target,)
```

In the `tracked = _split_z(_git(top, "diff", "--name-only", "-z", *SAFE_DIFF, target, "--", ...))` call and in the content diff `_git(top, "diff", *SAFE_DIFF, target, "--", ".", *exclude_specs, ...)`, replace `target` with `*revs`.

Replace the untracked listing with:

```python
    untracked = (
        []
        if staged
        else [
            p
            for p in _split_z(_git(top, "ls-files", "--others", "--exclude-standard", "-z"))
            if not p.endswith("/")
        ]
    )
```

keeping the existing comment about nested repositories above it. Replace the final empty check with:

```python
    if not text.strip():
        msg = (
            "no staged changes to review"
            if staged
            else "there is nothing to review: the diff is empty"
        )
        raise DiffError(_USAGE, msg)
```

- [ ] **Step 4: Add the CLI option**

In `plugins/agy-hp/lib/agy_hp/cli.py` `_parser()`, replace

```python
        else:
            sp.add_argument("--base")
            sp.add_argument("--focus")
```

with

```python
        else:
            # Exclusive in the parser so a background launch refuses the pair
            # at once instead of reporting it as the job's result.
            source = sp.add_mutually_exclusive_group()
            source.add_argument("--base")
            source.add_argument(
                "--staged", action="store_true", help="review only the staged changes"
            )
            sp.add_argument("--focus")
```

In `_review_prompt`, change the first line to:

```python
    diff = gitdiff.build_review_diff(root, args.base, patterns, staged=args.staged)
```

- [ ] **Step 5: Update `review.md`**

In `plugins/agy-hp/commands/review.md`:

- Change the `argument-hint` line to:

```
argument-hint: "[--base REF | --staged] [--background] [--input FILE]... [--schema S] [--model M] [--effort E] [--timeout N] [focus]"
```

- Change the known-options sentence to: ``Take the known options in turn: `--base REF`, `--staged`, `--background`, `--input FILE` (any number of times), `--schema S`, `--model M`, `--effort E`, `--timeout N`.``
- After that paragraph's last sentence, add: ```--staged` reviews only the staged changes and cannot be combined with `--base`.``
- Change both "For an empty diff, also suggest making or staging changes, or passing `--base`." sentences to: ``For an empty diff, also suggest making or staging changes, or passing `--base`; when the reason is `no staged changes to review`, suggest staging the changes with `git add`.``

- [ ] **Step 6: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_gitdiff.py tests/test_cli.py tests/test_commands.py -q`
Expected: all pass.

- [ ] **Step 7: Lint and type-check**

Run: `ruff check plugins/agy-hp/lib/agy_hp tests && ruff format --check plugins/agy-hp/lib/agy_hp tests && mypy`
Expected: no findings.

- [ ] **Step 8: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/gitdiff.py plugins/agy-hp/lib/agy_hp/cli.py plugins/agy-hp/commands/review.md tests/test_gitdiff.py tests/test_cli.py tests/test_commands.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: add review --staged to review only the index"
```

---

### Task 4: `session-context` and the SessionStart hook

**Risk tier:** high — its SessionStart output becomes instructions Claude trusts, including shim commands run with `dangerouslyDisableSandbox: true`, and it adds a new first branch in `main`.

**Depends on:** Task 1, Task 3

**Files:**
- Create: `plugins/agy-hp/lib/agy_hp/session_context.py`
- Create: `plugins/agy-hp/hooks/hooks.json`
- Modify: `plugins/agy-hp/lib/agy_hp/cli.py` (imports, `main`, new `_session_context`)
- Create: `tests/test_session_context.py`
- Modify: `tests/test_commands.py` (hook content test)

**Interfaces:**
- Consumes: `config.TRIGGERS`, `config.config_path()`, `config.read_triggers(path)`, `config.ConfigError` from Task 1; `locate.shim_path() -> Path`; `review --staged` from Task 3, which the commit procedure calls.
- Produces:
  - `session_context.build_context(triggers: Mapping[str, bool], shim: str) -> Optional[str]` (`None` when every trigger is off)
  - `session_context.hook_output(text: str) -> str` (one JSON object, no trailing newline)
  - `agy-hp session-context`: prints the hook JSON line or nothing, always exits 0.

**Mirror:** `plugins/agy-hp/lib/agy_hp/review_schema.py` for a small module holding fixed text; `tests/test_cli.py:756-767` for patching `runner.prune_runs`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_session_context.py`:

```python
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from agy_hp import cli, config, runner, session_context

SHIM = Path(__file__).resolve().parents[1] / "plugins" / "agy-hp" / "bin" / "agy-hp"
ALL_OFF = {"change-done": False, "commit": False, "stuck": False, "design": False}
HEADINGS = {name: f"Trigger {name}:" for name in ALL_OFF}


def _enable(*names: str) -> None:
    config.write_triggers(config.config_path(), dict.fromkeys(names, True))


def _run() -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SHIM), "session-context"], capture_output=True, text=True, check=False
    )


def test_all_off_builds_nothing() -> None:
    assert session_context.build_context(ALL_OFF, "/x/agy-hp") is None


@pytest.mark.parametrize("name", list(ALL_OFF))
def test_one_trigger_names_only_itself(name: str) -> None:
    text = session_context.build_context({**ALL_OFF, name: True}, "/x/agy-hp")
    assert text is not None
    assert text.count("Trigger ") == 1
    assert HEADINGS[name] in text
    assert "dangerouslyDisableSandbox: true" in text
    assert "600000 ms" in text
    assert "agy's findings are advice" in text
    assert "skip the run" in text
    assert "resultPath" in text


def test_all_triggers_in_order() -> None:
    text = session_context.build_context(dict.fromkeys(ALL_OFF, True), "/x/agy-hp")
    assert text is not None
    positions = [text.index(HEADINGS[name]) for name in config.TRIGGERS]
    assert positions == sorted(positions)


def test_procedures_name_their_commands() -> None:
    text = session_context.build_context(dict.fromkeys(ALL_OFF, True), "/x/agy-hp")
    assert text is not None
    for command in (
        "/x/agy-hp review --background --schema builtin:review",
        "/x/agy-hp wait --timeout 540 <jobId>",
        "/x/agy-hp result <jobId>",
        "/x/agy-hp cancel <jobId>",
        "/x/agy-hp review --staged --schema builtin:review",
        "/x/agy-hp ask -- '<prompt>'",
        "/x/agy-hp ask --sealed -- '<prompt>'",
    ):
        assert command in text
    assert "plain git commit (no -a, no pathspec)" in text
    assert "'\\''" in text


def test_shim_path_with_a_space_is_quoted() -> None:
    text = session_context.build_context({**ALL_OFF, "commit": True}, "/a b/agy-hp")
    assert text is not None
    assert "'/a b/agy-hp' review --staged" in text


def test_hook_output_shape() -> None:
    out = json.loads(session_context.hook_output("hello"))
    assert out == {
        "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "hello"}
    }


def test_shim_prints_nothing_without_a_config() -> None:
    proc = _run()
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")


def test_shim_prints_nothing_when_all_off() -> None:
    _enable()
    proc = _run()
    assert (proc.returncode, proc.stdout) == (0, "")


def test_shim_names_exactly_the_enabled_triggers() -> None:
    _enable("commit", "design")
    proc = _run()
    assert proc.returncode == 0
    lines = proc.stdout.splitlines()
    assert len(lines) == 1
    out = json.loads(lines[0])
    assert out["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    text = out["hookSpecificOutput"]["additionalContext"]
    assert f"{SHIM.resolve()} review --staged" in text
    assert HEADINGS["commit"] in text
    assert HEADINGS["design"] in text
    assert HEADINGS["change-done"] not in text
    assert HEADINGS["stuck"] not in text


@pytest.mark.parametrize(
    "content",
    [
        b"{broken",
        b'{"schema": 1, "triggers": {"\xff": true}}',
        b"[1]",
        b'{"schema": 2}',
        b'{"schema": 1, "triggers": []}',
        b'{"schema": 1, "triggers": {"commit": "yes"}}',
        b"x" * 70000,
    ],
)
def test_shim_is_silent_on_a_malformed_config(content: bytes) -> None:
    path = config.config_path()
    path.parent.mkdir(parents=True, mode=0o700)
    path.write_bytes(content)
    proc = _run()
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")


@pytest.mark.parametrize("kind", ["fifo", "directory"])
def test_shim_is_silent_on_a_non_regular_config(kind: str) -> None:
    path = config.config_path()
    path.parent.mkdir(parents=True, mode=0o700)
    if kind == "fifo":
        os.mkfifo(path)
    else:
        path.mkdir()
    proc = _run()
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")


def test_shim_is_silent_on_a_symlinked_config(tmp_path: Path) -> None:
    target = tmp_path / "real.json"
    target.write_text(json.dumps({"schema": 1, "triggers": {"commit": True}}))
    path = config.config_path()
    path.parent.mkdir(parents=True, mode=0o700)
    path.symlink_to(target)
    proc = _run()
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "", "")


def _main(capsys: pytest.CaptureFixture[str]) -> tuple[int, str]:
    old = os.umask(0o022)
    os.umask(old)
    try:
        code = cli.main(["session-context"])
    finally:
        os.umask(old)
    return code, capsys.readouterr().out


def test_error_before_the_config_read_is_silent(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom() -> Path:
        msg = "no home"
        raise RuntimeError(msg)

    monkeypatch.setattr(config, "config_path", boom)
    assert _main(capsys) == (0, "")


def test_error_during_the_config_read_is_silent(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(_path: Path) -> dict[str, bool]:
        msg = "disk on fire"
        raise RuntimeError(msg)

    monkeypatch.setattr(config, "read_triggers", boom)
    assert _main(capsys) == (0, "")


def test_session_context_never_prunes(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []

    def record(*args: object) -> int:
        calls.append(args)
        return 0

    monkeypatch.setattr(runner, "prune_runs", record)
    _enable("stuck")
    code, out = _main(capsys)
    assert code == 0
    assert "Trigger stuck:" in out
    assert calls == []


def test_expired_run_directory_survives() -> None:
    if not shutil.rmtree.avoids_symlink_attacks:
        pytest.skip("prune_runs never removes anything on this platform")
    cache = Path.home() / ".cache" / "agy-hp"
    old_run = cache / "runs" / "20200101T000000Z-0123abcd"
    old_run.mkdir(parents=True)
    for d in (cache, cache / "runs", old_run):
        d.chmod(0o700)
    stamp = time.time() - runner.PRUNE_AGE_S - 3600
    os.utime(old_run, (stamp, stamp))
    assert _run().returncode == 0
    assert old_run.is_dir()
    # Control: an ordinary command prunes before parsing, so the setup above is valid.
    subprocess.run([str(SHIM), "status", old_run.name], capture_output=True, check=False)
    assert not old_run.exists()
```

Append to `tests/test_commands.py`:

```python
def test_session_start_hook_runs_session_context() -> None:
    data = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())
    entries = data["hooks"]["SessionStart"]
    assert len(entries) == 1
    # No matcher: the hook runs on startup, resume, clear and compact.
    assert "matcher" not in entries[0]
    assert entries[0]["hooks"] == [
        {
            "type": "command",
            "command": '"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" session-context',
            "timeout": 5,
        }
    ]
    assert set(data["hooks"]) == {"SessionStart"}
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_session_context.py tests/test_commands.py -q`
Expected: collection error `cannot import name 'session_context'`, and `FileNotFoundError` for `hooks.json`.

- [ ] **Step 3: Write the text module**

Create `plugins/agy-hp/lib/agy_hp/session_context.py`:

```python
"""Instruction text the SessionStart hook adds for the enabled triggers.

Only enabled triggers appear, and nothing is produced when every trigger is
off, so a default install adds nothing to a session.
"""

from __future__ import annotations

import json
import shlex
from typing import TYPE_CHECKING, Optional

from agy_hp.config import TRIGGERS

if TYPE_CHECKING:
    from collections.abc import Mapping

# "{shim}" is replaced with the quoted shim path. str.replace is used rather
# than str.format so a literal brace added to the text later cannot break it.
_COMMON_LINES: tuple[str, ...] = (
    (
        "agy-hp triggers: the user turned the agy-hp triggers below on in the agy-hp config, "
        "usually through /agy-hp:setup. agy (Antigravity) runs read-only."
    ),
    "",
    "Rules for every trigger below:",
    (
        "- Make each shim call as one Bash call to {shim}, with dangerouslyDisableSandbox: true, "
        "no cd, no environment prefix, no chaining, and a Bash tool timeout of 600000 ms."
    ),
    (
        "- agy's findings are advice. Check each one against the code or the draft before acting "
        "on it. Afterwards, tell the user in a line or two which findings you acted on and which "
        "you rejected, and why."
    ),
    (
        "- When a call fails (any status other than ok, denied or started), mention it to the "
        "user once, do not retry, and leave that trigger off for the rest of the session."
    ),
    (
        "- When the user says to skip agy, skip it for that moment; when they say to stop using "
        "agy, stop for the rest of the session."
    ),
    "- Never run a trigger twice on unchanged code or an unchanged draft.",
    (
        "- The three rules above depend on what happened earlier in the session, which a "
        "compaction summary can drop. When it is unclear whether the user stopped agy, a trigger "
        "failed, or a review already covered the current code, skip the run."
    ),
    (
        "- When a result's text is null, read the answer from the file named by resultPath with "
        "the Read tool."
    ),
)
COMMON = "\n".join(_COMMON_LINES)

_QUOTING = (
    "The prompt is one single-quoted shell argument, with each ' inside it written as '\\''. "
    "Do not write a prompt file."
)

PROCEDURES: dict[str, str] = {
    "change-done": (
        "Trigger change-done: when you have written a non-trivial code change, before reporting "
        "it as done. A change is non-trivial when it changes behaviour; documentation-only, "
        "comment-only, formatting-only and mechanical edits of a few lines do not count. As soon "
        "as the code is written, start `{shim} review --background --schema builtin:review`, "
        "adding `--base <commit before the work started>` when the work is already committed. "
        "Run the final checks and tests while it runs, then `{shim} wait --timeout 540 <jobId>` "
        "and `{shim} result <jobId>`. If wait reports the job still running, run "
        "`{shim} cancel <jobId>` and treat the review as a failed call. Check the findings, fix "
        "the ones that hold, rerun the affected checks, and include agy's outcome in your report."
    ),
    "commit": (
        "Trigger commit: before each commit you make, stage the final content first (git add), "
        "then run `{shim} review --staged --schema builtin:review` in the foreground, then "
        "commit that index with a plain git commit (no -a, no pathspec). Any change to the index "
        "after the review, including a fix for one of its findings, means staging again and "
        "reviewing again before committing. For git commit --amend, the review covers only the "
        "newly staged changes. Skip the review when a change-done review already covered exactly "
        "the staged changes and nothing changed since. If a high-severity finding holds up, fix "
        "it or ask the user before committing; mention the others."
    ),
    "stuck": (
        "Trigger stuck: after two failed attempts to fix the same bug (a fix was applied and the "
        "failure remains), compose a prompt holding the symptom, the exact error, each attempt "
        "and why it failed, and the relevant file paths, and asking for a diagnosis rather than "
        "a patch. Run `{shim} ask -- '<prompt>'` in the foreground (the read-only profile, so "
        "agy can read the repository). Treat the answer as a hypothesis to test. " + _QUOTING
    ),
    "design": (
        "Trigger design: before presenting a design, plan or comparison of approaches that has "
        "real alternatives, compose a prompt holding the draft and asking for its weaknesses, "
        "missed alternatives and risks. Run `{shim} ask --sealed -- '<prompt>'` in the "
        "foreground. Fold in the points that hold up and tell the user which came from agy. "
        + _QUOTING
    ),
}


def build_context(triggers: Mapping[str, bool], shim: str) -> Optional[str]:
    """Build the session text for the enabled triggers.

    :param triggers: Trigger settings from :func:`agy_hp.config.read_triggers`.
    :param shim: Absolute path of the shim; it is written literally so each
        call matches the user's ``Bash(<shimPath>:*)`` permission entry.
    :returns: The common rules followed by one paragraph per enabled trigger
        in :data:`agy_hp.config.TRIGGERS` order, or ``None`` when none is on.
    """
    enabled = [name for name in TRIGGERS if triggers.get(name)]
    if not enabled:
        return None
    # shlex.quote leaves an ordinary path unchanged and quotes one with a space.
    quoted = shlex.quote(shim)
    parts = [COMMON, *(PROCEDURES[name] for name in enabled)]
    return "\n\n".join(part.replace("{shim}", quoted) for part in parts)


def hook_output(text: str) -> str:
    """Wrap ``text`` in the SessionStart hook output object.

    :param text: Instruction text from :func:`build_context`.
    :returns: One JSON object, without a trailing newline.
    """
    return json.dumps(
        {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}
    )
```

- [ ] **Step 4: Dispatch `session-context` first in `main`**

In `plugins/agy-hp/lib/agy_hp/cli.py`, add `session_context` to the `from agy_hp import (...)` list (alphabetical, after `runner`), and `config` after `claude_rules` if Task 2 has not already added it. Add this function directly above `main`:

```python
def _session_context() -> int:
    """Print the SessionStart hook JSON for the enabled triggers, or nothing.

    A session hook must never disturb session start, so every failure,
    including a config that cannot be read, prints nothing and exits 0.
    """
    with contextlib.suppress(Exception):
        triggers = config.read_triggers(config.config_path())
        text = session_context.build_context(triggers, str(locate.shim_path()))
        if text is not None:
            # One write of the whole line, so a failure cannot leave half an object.
            sys.stdout.write(session_context.hook_output(text) + "\n")
            sys.stdout.flush()
    return 0
```

Then make it the first statement of `main`, before `os.umask`, and extend the docstring:

```python
def main(argv: Sequence[str]) -> int:
    """Run one agy-hp command.

    ``session-context`` is dispatched before anything else (umask, signal
    handlers, run pruning, argument parsing), because it must read only the
    config and always exit 0; any further arguments are ignored.

    :param argv: Arguments after the program name.
    :returns: The process exit code.
    """
    if argv[:1] == ["session-context"]:
        return _session_context()
    os.umask(0o077)
```

(the rest of `main` is unchanged).

- [ ] **Step 5: Add the hook file**

Create `plugins/agy-hp/hooks/hooks.json`:

```json
{
  "description": "Add the procedures for the agy-hp triggers the user turned on; prints nothing when every trigger is off.",
  "hooks": {
    "SessionStart": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "\"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp\" session-context",
            "timeout": 5
          }
        ]
      }
    ]
  }
}
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_session_context.py tests/test_commands.py tests/test_cli.py -q`
Expected: all pass.

- [ ] **Step 7: Lint and type-check**

Run: `ruff check plugins/agy-hp/lib/agy_hp tests && ruff format --check plugins/agy-hp/lib/agy_hp tests && mypy`
Expected: no findings.

- [ ] **Step 8: Commit**

```bash
git add plugins/agy-hp/lib/agy_hp/session_context.py plugins/agy-hp/lib/agy_hp/cli.py plugins/agy-hp/hooks/hooks.json tests/test_session_context.py tests/test_commands.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: add the agy-hp SessionStart hook for enabled triggers"
```

---

### Task 5: Setup flow and manifest descriptions

**Risk tier:** standard — rewrites the setup command file that asks the user and writes the config.

**Depends on:** Task 2, Task 4

**Files:**
- Modify: `plugins/agy-hp/commands/setup.md`
- Modify: `plugins/agy-hp/.claude-plugin/plugin.json` (`description`)
- Modify: `.claude-plugin/marketplace.json` (`plugins[0].description`)
- Modify: `tests/test_commands.py`

**Interfaces:**
- Consumes: the `agy-hp config` output shape from Task 2 (`status`, `reason`, `path`, `triggers`; refused entries carry `remove it` in `reason`); the hook from Task 4.
- Produces: nothing other tasks use.

**Mirror:** the current `plugins/agy-hp/commands/setup.md` (keep its preflight report and settings entries word for word); `tests/test_commands.py:37-42` (`test_setup_prints_both_entries`).

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_commands.py`:

```python
TRIGGERS = ["change-done", "commit", "stuck", "design"]


def test_setup_reads_asks_and_writes_triggers_in_order() -> None:
    body = _body("setup")
    preflight = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" preflight')
    read = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" config\n')
    ask = body.index("multi-select")
    write = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" config --triggers')
    assert preflight < read < ask < write
    assert "--triggers none" in body
    for name in TRIGGERS:
        assert f"`{name}`" in body
    assert "remove it" in body
    assert "a new session, `/clear`, a resume or a compaction" in body
    assert "Do not edit any settings file yourself" in body


@pytest.mark.parametrize("manifest", MANIFESTS)
def test_manifest_descriptions_mention_the_triggers(manifest: Path) -> None:
    data = json.loads(manifest.read_text())
    entry = data if "plugins" not in data else data["plugins"][0]
    assert "triggers" in entry["description"]
    assert "off until chosen in /agy-hp:setup" in entry["description"]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/test_commands.py -q`
Expected: the two new tests FAIL (`ValueError: substring not found`, missing `triggers`).

- [ ] **Step 3: Rewrite `setup.md`**

Replace the whole of `plugins/agy-hp/commands/setup.md` with:

````markdown
---
description: Check the agy-hp wrapper, print the Claude Code settings entries it needs, and choose which agy triggers Claude runs on its own
---

Make these three Bash calls in this order, each with `dangerouslyDisableSandbox: true`, no `cd`, no environment prefix and no chaining. Make no other Bash calls.

1. Run the preflight:

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" preflight
   ```

   It prints one JSON line. Report to the user, briefly:

   - `status` and `reason`;
   - the agy binary (`agyPath`, `agyVersion`) and whether it came from `AGY_BIN` (`source`);
   - with `<shimPath>` replaced by the `shimPath` value, the exact entries to add to their Claude Code settings:
     - `permissions.allow`: `"Bash(<shimPath>:*)"`
     - `sandbox.excludedCommands`: `"<shimPath> *"`

   Tell them the entries hold the shim's absolute path, so they must be re-added whenever that path changes, for example after a plugin update when the plugin is installed from a versioned marketplace cache. If `status` is `not-ready` and the reason names `agy-hp validate`, tell them to run `"<shimPath>" validate` once, outside Claude's sandbox.

2. Read the trigger settings:

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" config
   ```

   It prints one JSON line with `status`, `reason`, `path` and `triggers`, which maps each of `change-done`, `commit`, `stuck` and `design` to true or false. Tell the user which triggers are on now.

   - If `status` is `error` and `reason` says to remove it, show the reason, tell the user to remove the entry at `path`, and stop here: ask nothing and make no further call.
   - If `status` is `error` otherwise, show the reason and say that choosing settings below replaces the file.

3. Ask the user one multi-select question (AskUserQuestion with `multiSelect: true`) that names the triggers on now and says every trigger is off by default. Offer these four options:

   - `change-done`: when Claude finishes a non-trivial code change, agy reviews the diff in the background before Claude reports the work as done.
   - `commit`: before each commit Claude makes, agy reviews the staged changes.
   - `stuck`: after two failed fixes for the same bug, Claude asks agy for a diagnosis.
   - `design`: before Claude presents a design or plan with real alternatives, agy critiques the draft.

   If the user dismisses the question without answering, leave the settings unchanged and skip the next call.

4. Write the answer:

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" config --triggers <names>
   ```

   with `<names>` the chosen trigger names joined by commas and no spaces, for example `--triggers commit,stuck`, or `--triggers none` when nothing was chosen. Report `status`, `reason` when it is not null, and which triggers are now on.

Finally, tell the user that trigger settings take effect at the next session start: a new session, `/clear`, a resume or a compaction. Do not edit any settings file yourself.
````

- [ ] **Step 4: Update the manifest descriptions**

In `plugins/agy-hp/.claude-plugin/plugin.json`, set `description` to:

```
Read-only Antigravity CLI (agy) for Claude Code and hyperpowers: /agy-hp:setup, /agy-hp:ask, /agy-hp:review, and /agy-hp:status, /agy-hp:result, /agy-hp:cancel for background jobs. Optional triggers, off until chosen in /agy-hp:setup, let Claude run agy on its own when a change is done, before a commit, when stuck on a bug, or before presenting a design. Enforces agy settings and Claude Code permissions together.
```

In `.claude-plugin/marketplace.json`, set `plugins[0].description` to:

```
Read-only Antigravity CLI (agy) for Claude Code and hyperpowers: /agy-hp:setup, /agy-hp:ask, /agy-hp:review, and /agy-hp:status, /agy-hp:result, /agy-hp:cancel for background jobs. Optional triggers, off until chosen in /agy-hp:setup, let Claude run agy on its own when a change is done, before a commit, when stuck on a bug, or before presenting a design.
```

Keep both files' other keys and formatting unchanged.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/test_commands.py -q`
Expected: all pass, including `test_setup_prints_both_entries` and `test_manifest_descriptions_list_every_command`.

- [ ] **Step 6: Run the full suite**

Run (outside the Bash sandbox, because the job tests call `ps`): `.venv/bin/pytest -q`
Expected: all pass apart from the live tests, which skip.

- [ ] **Step 7: Commit**

```bash
git add plugins/agy-hp/commands/setup.md plugins/agy-hp/.claude-plugin/plugin.json .claude-plugin/marketplace.json tests/test_commands.py
git diff --cached | python3 ~/.claude/scripts/realval-scan.py
git commit -m "feat: choose agy-hp triggers in /agy-hp:setup"
```

---

## Manual acceptance (after the branch is finished)

This is not an SDD task: it needs a plugin update, new Claude Code sessions, `/clear`, a resume and a compaction, which a subagent inside one session cannot perform. The spec places it "after a plugin update, recorded in the hand-back". The controller runs it with the user once the branch is merged and the plugin updated, and records each result (pass, fail, or not run, with what was observed) in the hand-back:

1. Run `/agy-hp:setup` and turn all four triggers on. In a new session, confirm the session context names all four triggers. Then run `/clear`, resume the session, and force a compaction, confirming the context is present after each.
2. `change-done`: make a small behaviour change and watch the background review start, its findings get checked, and agy's outcome reach the report.
3. `commit`: ask for a commit and watch `review --staged` run before it; stage one more change after the review and confirm a second review runs before the commit.
4. `stuck`: plant a bug whose first two fixes fail and watch the diagnosis request after the second failure.
5. `design`: ask for a design with alternatives and watch the critique request before it is presented.
6. Say "skip agy" once and confirm the next trigger moment is skipped.
7. Turn every trigger off with `/agy-hp:setup` and confirm a new session carries no agy-hp context.

This pass also validates the spec's two assumptions (SessionStart context delivery on every source, and Claude following the procedures) and the v1 assumption that Claude Code expands `${CLAUDE_PLUGIN_ROOT}` in command files. A failed step 2 to 6 means the procedure wording in `session_context.py` is revised before release, as the spec's second assumption says.
