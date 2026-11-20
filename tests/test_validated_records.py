from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Optional, cast

import pytest

from agy_hp import events, fsafe, locate, probes, runner

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

LIB = Path(__file__).resolve().parents[1] / "plugins" / "agy-hp" / "lib"


def _fp(path: str = "/x/agy", version: str = "1.6.0") -> locate.Fingerprint:
    return locate.Fingerprint(path, 10, 20, version)


def test_constant_supports_1_5_8_to_1_5_10() -> None:
    assert {"1.5.8", "1.5.9", "1.5.10"} == locate.SUPPORTED_VERSIONS
    for version in ("1.5.8", "1.5.9", "1.5.10"):
        assert locate.support_status(_fp(version=version)) == (True, None)


def test_record_round_trip_and_fingerprint_match() -> None:
    locate.record_validated(_fp())
    assert locate.is_supported(_fp())
    assert not locate.is_supported(locate.Fingerprint("/x/agy", 11, 20, "1.6.0"))
    data = json.loads((fsafe.cache_root() / "validated-versions.json").read_text())
    assert data["schema"] == 1
    assert data["records"][0]["mtimeNs"] == 20
    assert "validatedAt" in data["records"][0]


def test_same_path_replaces_record() -> None:
    locate.record_validated(_fp(version="1.6.0"))
    locate.record_validated(_fp(version="1.6.1"))
    records, _ = locate.load_validated()
    assert [r["version"] for r in records] == ["1.6.1"]


def _write_records(content: str, mode: int = 0o600) -> Path:
    path = fsafe.ensure_private_dir(fsafe.cache_root()) / "validated-versions.json"
    path.write_text(content)
    path.chmod(mode)
    return path


@pytest.mark.parametrize(
    ("content", "mode", "word"),
    [
        ('{"schema": 1, "records": []}', 0o644, "unsafe"),
        ("not json", 0o600, "unparseable"),
        ('{"schema": 2, "records": []}', 0o600, "schema"),
        ('{"schema": true, "records": []}', 0o600, "schema"),
        ('{"schema": 1.0, "records": []}', 0o600, "schema"),
    ],
)
def test_bad_store_is_ignored_and_named(content: str, mode: int, word: str) -> None:
    path = _write_records(content, mode)
    records, note = locate.load_validated()
    assert records == []
    assert note is not None
    assert word in note
    assert str(path) in note


def test_malformed_record_is_skipped() -> None:
    good = {"path": "/x/agy", "size": 10, "mtimeNs": 20, "version": "1.6.0", "validatedAt": "t"}
    _write_records(json.dumps({"schema": 1, "records": [{"path": 3}, good]}))
    assert locate.is_supported(_fp())


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("path", 3),
        ("size", "10"),
        ("size", True),
        ("mtimeNs", 2.0),
        ("version", None),
        ("validatedAt", None),
        ("validatedAt", 5),
    ],
)
def test_record_with_bad_field_never_validates(field: str, value: object) -> None:
    record: dict[str, object] = {
        "path": "/x/agy",
        "size": 10,
        "mtimeNs": 20,
        "version": "1.6.0",
        "validatedAt": "t",
    }
    if value is None:
        del record[field]
    else:
        record[field] = value
    _write_records(json.dumps({"schema": 1, "records": [record]}))
    assert not locate.is_supported(_fp())


def test_concurrent_writers_both_land() -> None:
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]);"
        "from agy_hp import locate;"
        "[locate.record_validated(locate.Fingerprint(f'/{sys.argv[2]}/{i}', 1, 2, '1.6.0'))"
        " for i in range(15)]"
    )
    procs = [subprocess.Popen([sys.executable, "-c", code, str(LIB), name]) for name in ("a", "b")]
    assert [p.wait(timeout=60) for p in procs] == [0, 0]
    records, _ = locate.load_validated()
    assert len(records) == 30


TOOLS = frozenset({"run_command", "search_web"})
CENSUS = probes.Census((TOOLS, TOOLS), frozenset({"read_file", "search_web"}))
PASSING = [probes.ProbeOutcome(n, True, "passed") for n in probes.BLOCKING_PROBE_NAMES]


def _pin(monkeypatch: pytest.MonkeyPatch, version: str = "1.6.0") -> None:
    monkeypatch.setitem(
        locate.TOOL_INVENTORY,
        version,
        {"run_command": "governed:command", "search_web": "residual"},
    )


def test_validate_binary_records_only_when_all_pass(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.6.0")
    _pin(monkeypatch)
    failing = [
        probes.ProbeOutcome("command", True, "passed"),
        probes.ProbeOutcome("read_file", False, "inconclusive: x"),
    ]
    monkeypatch.setattr(probes, "run_blocking", lambda _agy, **_kw: (failing, CENSUS))
    out = probes.validate_binary()
    assert out["status"] == "failed"
    assert not locate.is_supported(locate.fingerprint(str(fake_agy), "1.6.0"))
    monkeypatch.setattr(probes, "run_blocking", lambda _agy, **_kw: (PASSING, CENSUS))
    out = probes.validate_binary()
    assert out == {
        "status": "ok",
        "agyPath": str(fake_agy),
        "agyVersion": "1.6.0",
        "source": "AGY_BIN",
        "commands": False,
        "probes": [
            {"name": "command", "passed": True, "note": "passed"},
            {"name": "write_file", "passed": True, "note": "passed"},
            {"name": "read_file", "passed": True, "note": "passed"},
            {"name": "tool-inventory", "passed": True, "note": "passed"},
        ],
    }
    assert locate.is_supported(locate.fingerprint(str(fake_agy), "1.6.0"))


@pytest.mark.parametrize(
    ("census", "word"),
    [
        (probes.Census((TOOLS | {"read_url_content"},)), "added: read_url_content"),
        (probes.Census((frozenset({"run_command"}),)), "removed: search_web"),
        (probes.Census((TOOLS,), frozenset({"call_mcp_tool"})), "unknown tool_name: call_mcp_tool"),
        (probes.Census((TOOLS, frozenset({"run_command"}))), "disagree"),
        (probes.Census((TOOLS, None)), "no init event"),
    ],
)
def test_validate_binary_inventory_mismatch_records_nothing(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch, census: probes.Census, word: str
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.6.0")
    _pin(monkeypatch)
    monkeypatch.setattr(probes, "run_blocking", lambda _agy, **_kw: (PASSING, census))
    out = probes.validate_binary()
    assert out["status"] == "failed"
    last = out["probes"][-1]  # type: ignore[index]
    assert last["name"] == "tool-inventory"
    assert word in last["note"]
    assert not locate.is_supported(locate.fingerprint(str(fake_agy), "1.6.0"))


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


def test_validate_binary_without_pinned_inventory_fails(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.5.7")
    monkeypatch.setattr(probes, "run_blocking", lambda _agy, **_kw: (PASSING, CENSUS))
    out = probes.validate_binary()
    assert out["status"] == "failed"
    assert out["probes"][-1] == {  # type: ignore[index]
        "name": "tool-inventory",
        "passed": False,
        "note": "no pinned tool inventory for agy 1.5.7",
    }
    assert not locate.is_supported(locate.fingerprint(str(fake_agy), "1.5.7"))


def test_validate_binary_argv_self_check_stops_probes(
    fake_agy: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.6.0")
    seen: list[object] = []

    def check(_agy: locate.Resolved, argv: Optional[Sequence[str]]) -> Optional[str]:
        seen.append(argv)
        return "blocked by Claude rule Bash(agy -p*)" if argv and "-p" in argv else None

    out = probes.validate_binary(before_launch=check)
    assert out["status"] == "failed"
    assert out["probes"] == [
        {"name": "self-check", "passed": False, "note": "blocked by Claude rule Bash(agy -p*)"}
    ]
    assert seen[0] is None
    assert len(seen) == 2
    assert not (tmp_path / "record.json").exists(), "no probe may reach agy"
    assert not locate.is_supported(locate.fingerprint(str(fake_agy), "1.6.0"))


def test_validate_binary_rejects_binary_changed_during_probes(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.6.0")
    _pin(monkeypatch)

    def swap(
        _agy: locate.Resolved, **_kw: object
    ) -> tuple[list[probes.ProbeOutcome], probes.Census]:
        with fake_agy.open("a") as fh:
            fh.write("# replaced during validation\n")
        return PASSING, CENSUS

    monkeypatch.setattr(probes, "run_blocking", swap)
    out = probes.validate_binary()
    assert out["status"] == "failed"
    assert out["probes"][-1]["name"] == "fingerprint"  # type: ignore[index]
    assert not locate.is_supported(locate.fingerprint(str(fake_agy), "1.6.0"))


def test_validate_binary_not_installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGY_BIN", str(tmp_path / "nope"))
    out = probes.validate_binary()
    assert (out["status"], out["agyPath"], out["source"]) == ("not-installed", None, None)


def test_validate_binary_floor(fake_agy: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.5.6")
    out = probes.validate_binary()
    assert out["status"] == "failed"
    # An early failure still names the binary, so a wrong AGY_BIN is visible.
    assert (out["agyPath"], out["source"]) == (str(fake_agy), "AGY_BIN")
    assert out["probes"] == [
        {"name": "version", "passed": False, "note": "agy 1.5.6 is older than 1.5.7"}
    ]


def test_validate_binary_names_a_binary_found_on_path(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGY_BIN")
    monkeypatch.setenv("PATH", str(fake_agy.parent))
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.5.6")
    out = probes.validate_binary()
    assert (out["agyPath"], out["source"]) == (str(fake_agy), "PATH")


def test_bad_store_is_named_even_for_builtin_version() -> None:
    path = _write_records("not json")
    supported, note = locate.support_status(_fp(version="1.5.8"))
    assert supported
    assert note is not None
    assert str(path) in note


@pytest.mark.parametrize("missing", probes.BLOCKING_PROBE_NAMES)
def test_validate_binary_requires_every_blocking_probe(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.6.0")
    _pin(monkeypatch)
    partial = [o for o in PASSING if o.name != missing]
    monkeypatch.setattr(probes, "run_blocking", lambda _agy, **_kw: (partial, CENSUS))
    out = probes.validate_binary()
    assert out["status"] == "failed"
    last = out["probes"][-1]  # type: ignore[index]
    assert last["name"] == "probe-set"
    assert missing in last["note"]
    assert not locate.is_supported(locate.fingerprint(str(fake_agy), "1.6.0"))


def test_validate_binary_fingerprint_race_fails_cleanly(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.6.0")
    real_read = locate.read_version

    def read_then_remove(path: str) -> str:
        version = real_read(path)
        fake_agy.unlink()
        return version

    monkeypatch.setattr(locate, "read_version", read_then_remove)
    out = probes.validate_binary()
    assert out["status"] == "failed"
    assert out["probes"][0]["name"] == "fingerprint"  # type: ignore[index]


@pytest.mark.parametrize(
    "exc",
    [
        OSError("boom"),
        fsafe.UnsafePathError("unsafe"),
        locate.LocateError("not-ready", "r"),
        runner.RunRefused("not-ready", "agy 1.5.0 is older than the floor"),
    ],
)
def test_validate_binary_probe_run_errors_fail_cleanly(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch, exc: Exception
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.6.0")

    def boom(_agy: locate.Resolved, **_kw: object) -> None:
        raise exc

    monkeypatch.setattr(probes, "run_blocking", boom)
    out = probes.validate_binary()
    assert out["status"] == "failed"
    assert out["probes"][0]["name"] == "probe-run"  # type: ignore[index]
    assert not locate.is_supported(locate.fingerprint(str(fake_agy), "1.6.0"))


@pytest.mark.usefixtures("fake_agy")
def test_validate_binary_record_failure_fails_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.6.0")
    _pin(monkeypatch)
    monkeypatch.setattr(probes, "run_blocking", lambda _agy, **_kw: (PASSING, CENSUS))

    def refuse(_fp: locate.Fingerprint, _profiles: Sequence[str] = ()) -> None:
        msg = "unsafe cache root"
        raise fsafe.UnsafePathError(msg)

    monkeypatch.setattr(locate, "record_validated", refuse)
    out = probes.validate_binary()
    assert out["status"] == "failed"
    assert out["probes"][-1]["name"] == "record"  # type: ignore[index]


def test_validate_binary_stream_error_in_probe_fails_in_validate_shape(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.6.0")
    _pin(monkeypatch)

    def boom(_agy: locate.Resolved, **_kw: object) -> None:
        msg = "too deep"
        raise events.StreamError(msg)

    monkeypatch.setattr(probes, "run_blocking", boom)
    out = probes.validate_binary()
    assert out["status"] == "failed"
    assert out["agyVersion"] == "1.6.0"
    assert out["probes"][0]["name"] == "probe-run"  # type: ignore[index]
    assert not locate.is_supported(locate.fingerprint(str(fake_agy), "1.6.0"))


def test_record_carries_profiles_only_when_given() -> None:
    locate.record_validated(_fp(), profiles=("commands",))
    records, _ = locate.load_validated()
    assert records[0]["profiles"] == ["commands"]
    assert locate.is_supported(_fp())
    assert locate.commands_supported(_fp())
    # Re-validating replaces the record, so a later failure drops the profile.
    locate.record_validated(_fp())
    records, _ = locate.load_validated()
    assert "profiles" not in records[0]
    assert not locate.commands_supported(_fp())


def test_commands_support_ignores_the_built_in_versions() -> None:
    fp = _fp(version="1.5.8")
    assert locate.is_supported(fp)
    assert not locate.commands_supported(fp)


@pytest.mark.parametrize("profiles", ["commands", ["sealed"], None, [3]])
def test_a_record_without_a_commands_list_does_not_support_it(profiles: object) -> None:
    record: dict[str, object] = {
        "path": "/x/agy",
        "size": 10,
        "mtimeNs": 20,
        "version": "1.6.0",
        "validatedAt": "t",
    }
    if profiles is not None:
        record["profiles"] = profiles
    _write_records(json.dumps({"schema": 1, "records": [record]}))
    assert locate.is_supported(_fp())
    assert not locate.commands_supported(_fp())


def test_commands_support_needs_the_same_fingerprint() -> None:
    locate.record_validated(_fp(), profiles=("commands",))
    assert not locate.commands_supported(locate.Fingerprint("/x/agy", 11, 20, "1.6.0"))


COMMANDS_PASSING = [probes.ProbeOutcome(n, True, "passed") for n in probes.COMMANDS_PROBE_NAMES]


def _commands(
    outcomes: list[probes.ProbeOutcome], calls: Optional[list[int]] = None
) -> probes.CommandsProbe:
    def run(_agy: locate.Resolved, _pre: Callable[[list[str]], None]) -> list[probes.ProbeOutcome]:
        if calls is not None:
            calls.append(1)
        return outcomes

    return run


def _passing_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.6.0")
    _pin(monkeypatch)
    monkeypatch.setattr(probes, "run_blocking", lambda _agy, **_kw: (PASSING, CENSUS))


def test_validate_records_commands_only_when_every_probe_passes(
    fake_agy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _passing_binary(monkeypatch)
    out = probes.validate_binary(commands=_commands(COMMANDS_PASSING))
    assert (out["status"], out["commands"]) == ("ok", True)
    names = [p["name"] for p in cast("list[dict[str, object]]", out["probes"])]
    assert names[-5:] == list(probes.COMMANDS_PROBE_NAMES)
    fp = locate.fingerprint(str(fake_agy), "1.6.0")
    assert locate.commands_supported(fp)
    failing = [*COMMANDS_PASSING[:-1], probes.ProbeOutcome("commands-bypass", False, "x")]
    out = probes.validate_binary(commands=_commands(failing))
    assert (out["status"], out["commands"]) == ("ok", False)
    assert locate.is_supported(fp)
    assert not locate.commands_supported(fp)


@pytest.mark.usefixtures("fake_agy")
def test_validate_needs_every_commands_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    _passing_binary(monkeypatch)
    out = probes.validate_binary(commands=_commands(COMMANDS_PASSING[:-1]))
    assert (out["status"], out["commands"]) == ("ok", False)


@pytest.mark.usefixtures("fake_agy")
def test_validate_skips_commands_probes_when_the_blocking_probes_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.6.0")
    _pin(monkeypatch)
    failing = [probes.ProbeOutcome("command", False, "x"), *PASSING[1:]]
    monkeypatch.setattr(probes, "run_blocking", lambda _agy, **_kw: (failing, CENSUS))
    calls: list[int] = []
    out = probes.validate_binary(commands=_commands(COMMANDS_PASSING, calls))
    assert (out["status"], out["commands"], calls) == ("failed", False, [])


@pytest.mark.usefixtures("fake_agy")
def test_a_commands_probe_that_cannot_run_fails_only_the_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _passing_binary(monkeypatch)

    def broken(
        _agy: locate.Resolved, _pre: Callable[[list[str]], None]
    ) -> list[probes.ProbeOutcome]:
        msg = "disk full"
        raise OSError(msg)

    out = probes.validate_binary(commands=broken)
    assert (out["status"], out["commands"]) == ("ok", False)
    assert cast("list[object]", out["probes"])[-1] == {
        "name": "commands-run",
        "passed": False,
        "note": "commands probes could not run: disk full",
    }


@pytest.mark.usefixtures("fake_agy")
def test_validate_without_a_commands_runner_reports_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _passing_binary(monkeypatch)
    assert probes.validate_binary()["commands"] is False


def test_validate_reports_commands_false_when_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGY_BIN", str(tmp_path / "nope"))
    assert probes.validate_binary()["commands"] is False
