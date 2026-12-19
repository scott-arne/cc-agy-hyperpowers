from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from agy_hp.settings_update import (
    ALLOW,
    EXCLUDED,
    Plan,
    SettingsFile,
    SettingsUpdateError,
    current_entries,
    discover,
    entry_path,
    make_plan,
    plan_id,
    serialize,
)

if TYPE_CHECKING:
    from pathlib import Path

Layout = tuple["Path", "Path", "Path"]

SHIM = "/opt/new/agy-hp/0.7.0/bin/agy-hp"
OLD = "/opt/old/agy-hp/0.6.1/bin/agy-hp"
CLONE = "/src/cc/plugins/agy-hp/bin/agy-hp"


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
