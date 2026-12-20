from __future__ import annotations

import errno
import json
import os
import stat
from typing import TYPE_CHECKING, NoReturn

import pytest

from agy_hp import settings_update
from agy_hp.settings_update import (
    ALLOW,
    EXCLUDED,
    SETTINGS_CHANGED_REASON,
    Plan,
    SettingsFile,
    SettingsUpdateError,
    current_entries,
    discover,
    entry_path,
    make_plan,
    plan_id,
    run,
    serialize,
    write_file,
)

if TYPE_CHECKING:
    from pathlib import Path
    from typing import IO

Layout = tuple["Path", "Path", "Path"]

SHIM = "/opt/new/agy-hp/0.7.0/bin/agy-hp"
OLD = "/opt/old/agy-hp/0.6.1/bin/agy-hp"
CLONE = "/src/cc/plugins/agy-hp/bin/agy-hp"
RESULT_KEYS = {
    "status",
    "exitCode",
    "reason",
    "shimPath",
    "planId",
    "applied",
    "written",
    "changes",
    "unchanged",
}


def write(path: Path, obj: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2) + "\n")
    return path


@pytest.fixture
def layout(tmp_path: Path) -> Layout:
    root, home, managed = tmp_path / "proj", tmp_path / "home", tmp_path / "managed"
    (root / ".claude").mkdir(parents=True)
    (home / ".claude").mkdir(parents=True)
    return root, home, managed


def files_for(layout: Layout) -> list[SettingsFile]:
    root, home, managed = layout
    return discover(root, home=home, managed_root=managed, launch_dir=None)


def plan_for(layout: Layout) -> Plan:
    return make_plan(files_for(layout), SHIM)


def user_path(layout: Layout) -> Path:
    return layout[1] / ".claude" / "settings.json"


def shared_path(layout: Layout) -> Path:
    return layout[0] / ".claude" / "settings.json"


def local_path(layout: Layout) -> Path:
    return layout[0] / ".claude" / "settings.local.json"


def managed_path(layout: Layout) -> Path:
    return layout[2] / "managed-settings.json"


def get(data: dict[str, object], key: str) -> object:
    section, field = key.split(".")
    value = data[section]
    assert isinstance(value, dict)
    return value[field]


def test_current_entries() -> None:
    assert current_entries(SHIM) == {ALLOW: f"Bash({SHIM}:*)", EXCLUDED: f"{SHIM} *"}


@pytest.mark.parametrize(
    ("key", "entry", "expected"),
    [
        (ALLOW, f"Bash({OLD}:*)", OLD),
        (EXCLUDED, f"{CLONE} *", CLONE),
        (ALLOW, "Bash(/x/bin/agy-hp *)", None),
        (ALLOW, "Bash(bin/agy-hp:*)", None),
        (EXCLUDED, "/x/bin/agy-hp-dev *", None),
        (EXCLUDED, f"Bash({OLD}:*)", None),
        (ALLOW, f"{OLD} *", None),
        ("permissions.deny", f"Bash({OLD}:*)", None),
    ],
)
def test_entry_path(key: str, entry: str, expected: str | None) -> None:
    assert entry_path(key, entry) == expected


@pytest.mark.parametrize("old", [OLD, CLONE])
def test_stale_user_entry_is_replaced_in_place(layout: Layout, old: str) -> None:
    write(
        user_path(layout),
        {
            "permissions": {"allow": ["Read(x)", f"Bash({old}:*)", "Edit(y)"]},
            "sandbox": {"excludedCommands": [f"{old} *"]},
        },
    )
    plan = plan_for(layout)
    [change] = plan.changes
    assert change.file.role == "user"
    assert get(change.new_data, ALLOW) == ["Read(x)", f"Bash({SHIM}:*)", "Edit(y)"]
    assert get(change.new_data, EXCLUDED) == [f"{SHIM} *"]
    assert change.remove == [(ALLOW, f"Bash({old}:*)"), (EXCLUDED, f"{old} *")]
    assert change.add == [(ALLOW, f"Bash({SHIM}:*)"), (EXCLUDED, f"{SHIM} *")]


def test_two_stale_entries_leave_one_current(layout: Layout) -> None:
    write(
        user_path(layout),
        {"permissions": {"allow": [f"Bash({OLD}:*)", "Read(x)", f"Bash({CLONE}:*)"]}},
    )
    [change] = plan_for(layout).changes
    new_allow = get(change.new_data, ALLOW)
    assert new_allow == [f"Bash({SHIM}:*)", "Read(x)"]


def test_missing_entries_are_appended_creating_keys(layout: Layout) -> None:
    write(user_path(layout), {"model": "x"})
    [change] = plan_for(layout).changes
    assert change.new_data == {
        "model": "x",
        "permissions": {"allow": [f"Bash({SHIM}:*)"]},
        "sandbox": {"excludedCommands": [f"{SHIM} *"]},
    }


def test_missing_user_file_is_planned_from_empty(layout: Layout) -> None:
    [change] = plan_for(layout).changes
    assert change.file.role == "user"
    assert change.file.raw is None
    assert change.reformats is False
    assert change.new_data == {
        "permissions": {"allow": [f"Bash({SHIM}:*)"]},
        "sandbox": {"excludedCommands": [f"{SHIM} *"]},
    }


def test_missing_claude_dir_is_an_error(layout: Layout) -> None:
    root, home, managed = layout
    (home / ".claude").rmdir()
    with pytest.raises(SettingsUpdateError) as exc:
        discover(root, home=home, managed_root=managed, launch_dir=None)
    assert str(home / ".claude") in exc.value.reason


def test_current_and_other_forms_are_untouched(layout: Layout) -> None:
    write(
        user_path(layout),
        {
            "permissions": {
                "allow": [f"Bash({SHIM}:*)", "Bash(/x/bin/agy-hp *)", "Bash(bin/agy-hp:*)"]
            },
            "sandbox": {"excludedCommands": [f"{SHIM} *", "/x/bin/agy-hp-dev *"]},
        },
    )
    plan = plan_for(layout)
    assert plan.changes == []
    assert plan.unchanged == []


def test_stale_next_to_current_is_removed(layout: Layout) -> None:
    write(
        user_path(layout),
        {
            "permissions": {"allow": [f"Bash({SHIM}:*)", f"Bash({OLD}:*)"]},
            "sandbox": {"excludedCommands": [f"{SHIM} *"]},
        },
    )
    [change] = plan_for(layout).changes
    new_allow = get(change.new_data, ALLOW)
    assert new_allow == [f"Bash({SHIM}:*)"]
    assert change.add == []
    assert change.remove == [(ALLOW, f"Bash({OLD}:*)")]


def test_non_string_items_are_kept(layout: Layout) -> None:
    write(user_path(layout), {"permissions": {"allow": [1, f"Bash({OLD}:*)", None]}})
    [change] = plan_for(layout).changes
    assert get(change.new_data, ALLOW) == [1, f"Bash({SHIM}:*)", None]


def test_local_stale_removed_and_current_goes_to_user(layout: Layout) -> None:
    write(local_path(layout), {"permissions": {"allow": [f"Bash({OLD}:*)", "Read(z)"]}})
    write(user_path(layout), {})
    plan = plan_for(layout)
    assert [c.file.role for c in plan.changes] == ["user", "local"]
    assert get(plan.changes[1].new_data, ALLOW) == ["Read(z)"]
    assert plan.changes[1].add == []


def test_shared_and_managed_stale_entries_are_reported(layout: Layout) -> None:
    write(shared_path(layout), {"permissions": {"allow": [f"Bash({OLD}:*)"]}})
    write(managed_path(layout), {"sandbox": {"excludedCommands": [f"{OLD} *"]}})
    plan = plan_for(layout)
    assert {(u["role"], u["key"]) for u in plan.unchanged} == {
        ("shared", ALLOW),
        ("managed", EXCLUDED),
    }
    assert all(c.file.role in ("user", "local") for c in plan.changes)
    shared = {"path": str(shared_path(layout)), "role": "shared", "key": ALLOW}
    assert {**shared, "entry": f"Bash({OLD}:*)"} in plan.unchanged


def test_current_entries_in_managed_add_nothing(layout: Layout) -> None:
    write(
        managed_path(layout),
        {
            "permissions": {"allow": [f"Bash({SHIM}:*)"]},
            "sandbox": {"excludedCommands": [f"{SHIM} *"]},
        },
    )
    write(user_path(layout), {})
    assert plan_for(layout).changes == []


def test_current_entries_only_in_shared_still_go_to_user(layout: Layout) -> None:
    write(
        shared_path(layout),
        {
            "permissions": {"allow": [f"Bash({SHIM}:*)"]},
            "sandbox": {"excludedCommands": [f"{SHIM} *"]},
        },
    )
    write(user_path(layout), {})
    plan = plan_for(layout)
    assert plan.changes[0].file.role == "user"
    assert len(plan.changes[0].add) == 2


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


def test_stale_user_entries_are_replaced_while_managed_holds_current(layout: Layout) -> None:
    write(
        managed_path(layout),
        {
            "permissions": {"allow": [f"Bash({SHIM}:*)"]},
            "sandbox": {"excludedCommands": [f"{SHIM} *"]},
        },
    )
    write(
        user_path(layout),
        {
            "permissions": {"allow": ["Read(x)", f"Bash({OLD}:*)"]},
            "sandbox": {"excludedCommands": [f"{OLD} *"]},
        },
    )
    plan = plan_for(layout)
    [change] = plan.changes
    assert get(change.new_data, ALLOW) == ["Read(x)", f"Bash({SHIM}:*)"]
    assert get(change.new_data, EXCLUDED) == [f"{SHIM} *"]
    assert change.remove == [(ALLOW, f"Bash({OLD}:*)"), (EXCLUDED, f"{OLD} *")]
    assert change.add == [(ALLOW, f"Bash({SHIM}:*)"), (EXCLUDED, f"{SHIM} *")]
    assert plan.unchanged == []


@pytest.mark.parametrize("role", ["user", "local", "managed"])
@pytest.mark.parametrize(
    "content",
    [
        "{",
        "[]",
        '{"permissions": []}',
        '{"sandbox": 1}',
        '{"permissions": {"allow": {}}}',
        '{"sandbox": {"excludedCommands": "x"}}',
        '{"model": NaN}',
        '{"model": Infinity}',
        '{"model": -Infinity}',
        '{"model": 1e999}',
        '{"model": "\\ud800"}',
    ],
)
def test_malformed_files_are_errors(layout: Layout, role: str, content: str) -> None:
    root, home, managed = layout
    path = {"user": user_path, "local": local_path, "managed": managed_path}[role](layout)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    with pytest.raises(SettingsUpdateError) as exc:
        discover(root, home=home, managed_root=managed, launch_dir=None)
    assert exc.value.reason.startswith(str(path))


@pytest.mark.parametrize("content", ['{"x": 1e999}', '{"x": "\\ud800"}'])
def test_unwritable_content_is_rejected_without_writing(layout: Layout, content: str) -> None:
    path = user_path(layout)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'{{"permissions": {{"allow": ["Bash({OLD}:*)"]}}, {content[1:]}')
    before = path.read_bytes()
    out = run_for(layout)
    assert out["status"] == "error"
    assert "is not valid JSON" in str(out["reason"])
    assert path.read_bytes() == before
    out = run_for(layout, "0123456789abcdef")
    assert out["status"] == "error"
    assert path.read_bytes() == before


def test_unreadable_file_is_an_error(layout: Layout) -> None:
    root, home, managed = layout
    user_path(layout).mkdir()
    with pytest.raises(SettingsUpdateError) as exc:
        discover(root, home=home, managed_root=managed, launch_dir=None)
    assert exc.value.reason.startswith(f"{user_path(layout)}: cannot be read (")


def test_malformed_shared_file_is_skipped(layout: Layout) -> None:
    shared_path(layout).write_text("{")
    write(user_path(layout), {"permissions": {"allow": [f"Bash({OLD}:*)"]}})
    files = files_for(layout)
    [shared] = [f for f in files if f.role == "shared"]
    assert shared.raw is None
    assert shared.data is None
    plan = make_plan(files, SHIM)
    assert plan.unchanged == []
    assert plan.changes[0].file.role == "user"


def test_shared_file_with_non_finite_constant_is_skipped(layout: Layout) -> None:
    shared_path(layout).write_text(f'{{"permissions": {{"allow": ["Bash({OLD}:*)"]}}, "x": NaN}}')
    write(user_path(layout), {})
    files = files_for(layout)
    [shared] = [f for f in files if f.role == "shared"]
    assert shared.raw is None
    assert shared.data is None
    assert make_plan(files, SHIM).unchanged == []


@pytest.mark.parametrize(
    "exc",
    [
        RuntimeError("Symlink loop from 'x'"),
        OSError(errno.ELOOP, "Too many levels of symbolic links"),
    ],
)
def test_resolve_falls_back_to_abspath(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    path = tmp_path / "a" / ".." / "settings.json"

    # Python 3.13 and later no longer raise on a symlink loop, so the
    # fallback is reached by making resolve() raise directly.
    def raising(*_args: object, **_kwargs: object) -> NoReturn:
        raise exc

    monkeypatch.setattr(type(path), "resolve", raising)
    assert settings_update._resolve(path) == tmp_path / "settings.json"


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


def link_user_to_managed(layout: Layout, obj: object) -> None:
    write(managed_path(layout), obj)
    user_path(layout).symlink_to(managed_path(layout))


@pytest.mark.parametrize(
    "obj",
    [
        {},
        {"permissions": {"allow": [f"Bash({SHIM}:*)"]}},
        {"sandbox": {"excludedCommands": [f"{SHIM} *"]}},
    ],
    ids=["lacks-both", "lacks-excluded", "lacks-allow"],
)
def test_user_path_resolving_to_managed_file_cannot_add(layout: Layout, obj: object) -> None:
    link_user_to_managed(layout, obj)
    files = files_for(layout)
    assert "user" not in [f.role for f in files]
    with pytest.raises(SettingsUpdateError) as exc:
        make_plan(files, SHIM)
    assert exc.value.reason.startswith(f"{user_path(layout)}: ")
    assert "managed settings file" in exc.value.reason


def test_user_path_resolving_to_managed_file_holding_both_is_fine(layout: Layout) -> None:
    link_user_to_managed(
        layout,
        {
            "permissions": {"allow": [f"Bash({SHIM}:*)"]},
            "sandbox": {"excludedCommands": [f"{SHIM} *", f"{OLD} *"]},
        },
    )
    plan = plan_for(layout)
    assert plan.changes == []
    assert [(u["role"], u["key"]) for u in plan.unchanged] == [("managed", EXCLUDED)]


def test_home_as_project_root_plans_user_file_once(tmp_path: Path) -> None:
    home = tmp_path / "home"
    user = write(home / ".claude" / "settings.json", {"permissions": {"allow": [f"Bash({OLD}:*)"]}})
    files = discover(home, home=home, managed_root=None, launch_dir=None)
    assert [f.role for f in files].count("user") == 1
    assert "shared" not in [f.role for f in files if f.resolved == user.resolve()]
    plan = make_plan(files, SHIM)
    assert [c.file.role for c in plan.changes] == ["user"]
    assert plan.unchanged == []


def test_local_symlink_to_shared_is_only_reported(layout: Layout) -> None:
    write(shared_path(layout), {"permissions": {"allow": [f"Bash({OLD}:*)"]}})
    local_path(layout).symlink_to("settings.json")
    write(user_path(layout), {})
    plan = plan_for(layout)
    assert [(u["role"], u["key"]) for u in plan.unchanged] == [("shared", ALLOW)]
    assert all(c.file.role != "local" for c in plan.changes)


def test_local_symlink_to_user_is_planned_as_user(layout: Layout) -> None:
    user = write(user_path(layout), {"permissions": {"allow": [f"Bash({OLD}:*)"]}})
    local_path(layout).symlink_to(user)
    files = files_for(layout)
    user_resolved = user.resolve()
    assert [f.role for f in files if f.resolved == user_resolved] == ["user"]
    [entry] = [f for f in files if f.resolved == user_resolved]
    assert entry.path == user


def test_user_file_symlinked_into_project_is_the_user_file(layout: Layout) -> None:
    shared = write(shared_path(layout), {"permissions": {"allow": [f"Bash({OLD}:*)"]}})
    user_path(layout).symlink_to(shared)
    plan = plan_for(layout)
    assert plan.changes[0].file.role == "user"
    assert plan.changes[0].file.resolved == shared.resolve()
    assert plan.unchanged == []


def test_reformats_flag(layout: Layout) -> None:
    obj = {"permissions": {"allow": [f"Bash({OLD}:*)"]}}
    write(user_path(layout), obj)
    assert plan_for(layout).changes[0].reformats is False
    user_path(layout).write_text(json.dumps(obj, indent=4) + "\n")
    assert plan_for(layout).changes[0].reformats is True


def test_serialize() -> None:
    assert serialize({"a": ["é"]}) == '{\n  "a": [\n    "é"\n  ]\n}\n'.encode()


def test_plan_id_changes_with_any_input(layout: Layout) -> None:
    write(shared_path(layout), {"model": "x"})
    write(user_path(layout), {})
    first = plan_id(SHIM, files_for(layout))
    assert first == plan_id(SHIM, files_for(layout))
    assert len(first) == 16
    assert all(c in "0123456789abcdef" for c in first)
    assert first == plan_for(layout).plan_id
    write(shared_path(layout), {"model": "y"})
    touched = plan_id(SHIM, files_for(layout))
    assert touched != first
    assert plan_id(OLD, files_for(layout)) != touched


def failing_discover(*_args: object, **_kwargs: object) -> NoReturn:
    raise OSError(errno.EACCES, "Permission denied")


def fail(*_args: object) -> NoReturn:
    raise OSError(errno.ENOSPC, "No space left on device")


class FailingWriter:
    """Stands in for the file object, failing on write and passing the rest through."""

    def __init__(self, real: IO[bytes]) -> None:
        self.real = real

    # typing.Self needs Python 3.11, and the package supports 3.9.
    def __enter__(self) -> FailingWriter:  # noqa: PYI034
        self.real.__enter__()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.real.__exit__(None, None, None)

    def fileno(self) -> int:
        return self.real.fileno()

    def flush(self) -> None:
        self.real.flush()

    def write(self, _data: bytes) -> NoReturn:
        fail()


def run_for(layout: Layout, apply_id: str | None = None) -> dict[str, object]:
    root, home, managed = layout
    return run(root, None, home=home, managed_root=managed, shim=SHIM, apply_id=apply_id)


def plan_id_of(out: dict[str, object]) -> str:
    value = out["planId"]
    assert isinstance(value, str)
    return value


def stale(*, excluded: bool = False) -> dict[str, object]:
    obj: dict[str, object] = {"permissions": {"allow": [f"Bash({OLD}:*)"]}}
    if excluded:
        obj["sandbox"] = {"excludedCommands": [f"{OLD} *"]}
    return obj


def wrap_write_file(
    monkeypatch: pytest.MonkeyPatch, after_first: object
) -> list[tuple[Path, bytes, int]]:
    """Record write_file calls and run ``after_first`` once the first returns."""
    calls: list[tuple[Path, bytes, int]] = []
    real = settings_update.write_file

    def wrapped(target: Path, data: bytes, mode: int) -> None:
        calls.append((target, data, mode))
        if len(calls) == 2 and isinstance(after_first, BaseException):
            raise after_first
        real(target, data, mode)
        if len(calls) == 1 and callable(after_first):
            after_first()

    monkeypatch.setattr(settings_update, "write_file", wrapped)
    return calls


def test_apply_writes_and_reports(layout: Layout) -> None:
    user = write(user_path(layout), stale())
    local = write(local_path(layout), stale(excluded=True))
    first = run_for(layout)
    assert set(first) == RESULT_KEYS
    assert (first["status"], first["exitCode"], first["reason"]) == ("ok", 0, None)
    assert (first["shimPath"], first["applied"], first["written"]) == (SHIM, False, [])
    assert first["changes"] == [
        {
            "path": str(user),
            "role": "user",
            "remove": [{"key": ALLOW, "entry": f"Bash({OLD}:*)"}],
            "add": [
                {"key": ALLOW, "entry": f"Bash({SHIM}:*)"},
                {"key": EXCLUDED, "entry": f"{SHIM} *"},
            ],
            "reformats": False,
        },
        {
            "path": str(local),
            "role": "local",
            "remove": [
                {"key": ALLOW, "entry": f"Bash({OLD}:*)"},
                {"key": EXCLUDED, "entry": f"{OLD} *"},
            ],
            "add": [],
            "reformats": False,
        },
    ]
    out = run_for(layout, plan_id_of(first))
    assert set(out) == RESULT_KEYS
    assert (out["status"], out["exitCode"], out["applied"]) == ("ok", 0, True)
    assert out["written"] == [str(user.resolve()), str(local.resolve())]
    assert out["planId"] == first["planId"]
    again = run_for(layout)
    assert again["changes"] == []
    empty = run_for(layout, plan_id_of(again))
    assert (empty["applied"], empty["written"]) == (True, [])


def test_apply_leaves_unrelated_content_byte_identical(layout: Layout) -> None:
    user = user_path(layout)
    obj = {"hooks": {"x": "echo é"}, **stale(excluded=True), "model": "m"}
    before = json.dumps(obj, indent=2, ensure_ascii=False) + "\n"
    user.write_bytes(before.encode("utf-8"))
    out = run_for(layout, plan_id_of(run_for(layout)))
    assert out["applied"] is True
    assert user.read_bytes() == before.replace(OLD, SHIM).encode("utf-8")


def test_apply_keeps_non_string_items(layout: Layout) -> None:
    user = write(user_path(layout), {"permissions": {"allow": [None, 3, f"Bash({OLD}:*)"]}})
    run_for(layout, plan_id_of(run_for(layout)))
    data = json.loads(user.read_text())
    assert get(data, ALLOW) == [None, 3, f"Bash({SHIM}:*)"]


def test_stale_plan_id_writes_nothing(layout: Layout) -> None:
    user = write(user_path(layout), stale())
    first = run_for(layout)
    write(user, {"permissions": {"allow": [f"Bash({OLD}:*)", "Read(q)"]}})
    out = run_for(layout, plan_id_of(first))
    assert (out["status"], out["reason"], out["written"]) == ("error", SETTINGS_CHANGED_REASON, [])
    assert (out["exitCode"], out["applied"]) == (5, False)
    assert out["planId"] != first["planId"]
    assert out["changes"]
    assert f"Bash({OLD}:*)" in user.read_text()


def test_change_between_files_stops_after_first(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = write(user_path(layout), stale())
    local = write(local_path(layout), stale())
    first = run_for(layout)

    def edit_local() -> None:
        write(local, {"permissions": {"allow": [f"Bash({OLD}:*)", "Read(q)"]}})

    calls = wrap_write_file(monkeypatch, edit_local)
    out = run_for(layout, plan_id_of(first))
    assert len(calls) == 1
    assert out["status"] == "error"
    assert out["reason"] == SETTINGS_CHANGED_REASON
    assert out["written"] == [str(user.resolve())]
    assert out["applied"] is False
    monkeypatch.undo()
    assert out["planId"] == run_for(layout)["planId"]
    assert "Read(q)" in local.read_text()


def test_write_failure_on_second_file(layout: Layout, monkeypatch: pytest.MonkeyPatch) -> None:
    user = write(user_path(layout), stale())
    local = write(local_path(layout), stale())
    local_before = local.read_bytes()
    first = run_for(layout)
    wrap_write_file(monkeypatch, PermissionError(errno.EACCES, "Permission denied"))
    out = run_for(layout, plan_id_of(first))
    assert (out["status"], out["applied"]) == ("error", False)
    assert out["written"] == [str(user.resolve())]
    reason = out["reason"]
    assert isinstance(reason, str)
    assert reason.startswith(f"cannot write {local.resolve()}")
    assert local.read_bytes() == local_before
    assert out["planId"] is not None
    assert out["planId"] != first["planId"]


def test_not_durable_is_reported_as_written(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = write(user_path(layout), stale())
    write(local_path(layout), stale())
    first = run_for(layout)
    real_fsync = os.fsync

    def fsync(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(errno.EIO, "Input/output error")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fsync)
    out = run_for(layout, plan_id_of(first))
    assert out["status"] == "error"
    assert out["written"] == [str(user.resolve())]
    reason = out["reason"]
    assert isinstance(reason, str)
    assert reason.startswith(f"{user.resolve()} was written but may not survive a crash: ")
    assert out["applied"] is False
    assert f"Bash({SHIM}:*)" in user.read_text()


def test_apply_keeps_mode_and_symlink(layout: Layout) -> None:
    target = write(layout[0].parent / "dotfiles" / "settings.json", stale())
    target.chmod(0o644)
    link = user_path(layout)
    link.symlink_to(target)
    out = run_for(layout, plan_id_of(run_for(layout)))
    assert out["applied"] is True
    assert link.is_symlink()
    assert stat.S_IMODE(target.stat().st_mode) == 0o644
    assert out["written"] == [str(target.resolve())]
    assert f"Bash({SHIM}:*)" in target.read_text()


def test_new_user_file_is_created_0600(layout: Layout) -> None:
    user = user_path(layout)
    out = run_for(layout, plan_id_of(run_for(layout)))
    assert out["applied"] is True
    assert stat.S_IMODE(user.stat().st_mode) == 0o600
    assert json.loads(user.read_text()) == {
        "permissions": {"allow": [f"Bash({SHIM}:*)"]},
        "sandbox": {"excludedCommands": [f"{SHIM} *"]},
    }


def test_refresh_failure_after_partial_write(
    layout: Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = write(user_path(layout), stale())
    local = write(local_path(layout), stale())
    first = run_for(layout)
    wrap_write_file(monkeypatch, lambda: local.write_text("{"))
    out = run_for(layout, plan_id_of(first))
    assert (out["status"], out["reason"]) == ("error", SETTINGS_CHANGED_REASON)
    assert out["written"] == [str(user.resolve())]
    assert out["applied"] is False
    assert (out["planId"], out["changes"], out["unchanged"]) == (None, [], [])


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
    # The fresh plan cannot read the local file either.
    assert (out["planId"], out["changes"]) == (None, [])
    assert local.read_bytes() == before


def test_plan_oserror_becomes_error_object(layout: Layout, monkeypatch: pytest.MonkeyPatch) -> None:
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

    def edit_local_then_fail_discovery() -> None:
        write(local, {"permissions": {"allow": [f"Bash({OLD}:*)", "Read(q)"]}})
        monkeypatch.setattr(settings_update, "discover", failing_discover)

    wrap_write_file(monkeypatch, edit_local_then_fail_discovery)
    out = run_for(layout, plan_id_of(first))
    assert (out["status"], out["reason"]) == ("error", SETTINGS_CHANGED_REASON)
    assert out["written"] == [str(user.resolve())]
    assert (out["planId"], out["changes"], out["unchanged"]) == (None, [], [])


def test_malformed_gives_error_object(layout: Layout) -> None:
    user_path(layout).write_text("{")
    out = run_for(layout)
    assert set(out) == RESULT_KEYS
    assert (out["planId"], out["changes"], out["unchanged"]) == (None, [], [])
    assert (out["status"], out["exitCode"], out["applied"]) == ("error", 5, False)
    reason = out["reason"]
    assert isinstance(reason, str)
    assert reason.startswith(str(user_path(layout)))


def test_user_path_to_managed_gives_error_object(layout: Layout) -> None:
    link_user_to_managed(layout, {})
    out = run_for(layout, "0" * 16)
    assert (out["status"], out["planId"], out["written"]) == ("error", None, [])
    assert "managed settings file" in str(out["reason"])


def test_unchanged_files_stay_byte_identical(layout: Layout) -> None:
    shared = write(shared_path(layout), stale())
    managed = write(managed_path(layout), stale(excluded=True))
    user = write(user_path(layout), stale())
    before = {shared: shared.read_bytes(), managed: managed.read_bytes()}
    first = run_for(layout)
    unchanged = first["unchanged"]
    assert isinstance(unchanged, list)
    assert len(unchanged) == 3
    out = run_for(layout, plan_id_of(first))
    assert out["applied"] is True
    assert out["written"] == [str(user.resolve())]
    assert {p: p.read_bytes() for p in before} == before


def test_write_file_failure_keeps_target_and_removes_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "settings.json"
    target.write_bytes(b"old")

    def replace(*_args: object) -> None:
        raise OSError(errno.EXDEV, "Cross-device link")

    monkeypatch.setattr(type(target), "replace", replace)
    with pytest.raises(OSError, match="Cross-device"):
        write_file(target, b"new", 0o600)
    assert target.read_bytes() == b"old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.json"]


@pytest.mark.parametrize("point", ["write", "fchmod", "fsync"])
def test_write_file_failure_before_rename_keeps_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    target = tmp_path / "settings.json"
    target.write_bytes(b"old")
    if point == "write":
        real_fdopen = os.fdopen

        def fdopen(fd: int, mode: str) -> FailingWriter:
            return FailingWriter(real_fdopen(fd, mode))

        monkeypatch.setattr(os, "fdopen", fdopen)
    else:
        # The file fsync runs before the rename, so it fails ahead of the
        # directory fsync that would raise NotDurableError.
        monkeypatch.setattr(os, point, fail)
    with pytest.raises(OSError, match="No space left"):
        write_file(target, b"new", 0o600)
    assert target.read_bytes() == b"old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["settings.json"]


def test_result_object_takes_exit_code_override() -> None:
    out = settings_update.result_object("interrupted", "x", SHIM, None, [], False, exit_code=130)
    assert set(out) == RESULT_KEYS
    assert (out["status"], out["exitCode"], out["planId"]) == ("interrupted", 130, None)
