from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Optional, cast

import pytest

from agy_hp import (
    claude_rules,
    cli,
    commands_probes,
    contract,
    events,
    expand,
    fsafe,
    globmatch,
    guards,
    locate,
    probes,
    readcheck,
    review_schema,
    runner,
    sandbox,
    settings_update,
    workcopy,
)
from conftest import DENY_MESSAGE, ev_init, ev_result, ev_step

SHIM = Path(__file__).resolve().parents[1] / "plugins" / "agy-hp" / "bin" / "agy-hp"
KEYS = {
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


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    proj = tmp_path / "proj"
    proj.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    return proj


def run(*args: str, cwd: Optional[Path] = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(SHIM), *args], capture_output=True, text=True, cwd=cwd, check=False)


def run_json(*args: str) -> tuple[int, dict[str, object]]:
    proc = run(*args)
    return proc.returncode, json.loads(proc.stdout)


def recorded(tmp_path: Path) -> dict[str, object]:
    data = json.loads((tmp_path / "record.json").read_text())
    assert isinstance(data, dict)
    return data


def settings(project: Path, data: object) -> None:
    path = project / ".claude" / "settings.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data))


@pytest.mark.usefixtures("fake_agy", "project")
def test_preflight() -> None:
    code, out = run_json("preflight")
    assert code == 0
    assert out["status"] == "ok"
    assert out["shimPath"] == str(SHIM.resolve())


@pytest.mark.usefixtures("fake_agy", "project")
def test_ask_ok_json(tmp_path: Path) -> None:
    code, out = run_json("ask", "--format", "json", "--", "hello")
    assert code == 0
    assert set(out) == KEYS
    assert out["status"] == "ok"
    assert out["profile"] == "read-only"
    assert out["text"] == "fake answer"
    assert out["toolsUsed"] == []
    run_dir = Path(str(out["runDir"]))
    assert json.loads((run_dir / "result.json").read_text())["status"] == "ok"
    argv = recorded(tmp_path)["argv"]
    assert isinstance(argv, list)
    assert argv[:2] == ["-p", "hello"]
    assert "--dangerously-skip-permissions" not in argv


@pytest.mark.usefixtures("fake_agy", "project")
def test_text_format_footer() -> None:
    proc = run("ask", "--", "hello")
    assert proc.returncode == 0
    lines = proc.stdout.splitlines()
    assert lines[0] == "fake answer"
    assert lines[1].startswith("[agy-hp] status=ok profile=read-only run=")


@pytest.mark.usefixtures("fake_agy", "project")
def test_prompt_text_never_selects_json() -> None:
    proc = run("ask", "--", "please --format json")
    assert proc.stdout.startswith("fake answer")


@pytest.mark.usefixtures("fake_agy", "project")
def test_usage_error_is_json() -> None:
    code, out = run_json("ask", "--format", "json", "--bogus")
    assert code == 2
    assert set(out) == KEYS
    assert out["status"] == "usage-error"


@pytest.mark.parametrize(
    "args",
    [
        ["ask", "--format", "json", "--dangerously-skip-permissions", "--", "hi"],
        ["ask", "--format", "json", "--model=-x", "--", "hi"],
        ["ask", "--format", "json", "--timeout", "0", "--", "hi"],
        ["ask", "--format", "json"],
        ["ask", "--format", "json", "--prompt-file", "p.md", "--", "hi"],
        ["ask", "--format", "json", "--profile", "read-only", "--sealed", "--", "hi"],
    ],
)
@pytest.mark.usefixtures("fake_agy", "project")
def test_rejected_arguments(args: list[str]) -> None:
    code, out = run_json(*args)
    assert (code, out["status"]) == (2, "usage-error")


@pytest.mark.usefixtures("fake_agy")
def test_sealed_alias_and_inputs(project: Path, tmp_path: Path) -> None:
    note = project / "note.txt"
    note.write_text("NOTE-BODY")
    for extra in ([], ["--sealed"]):
        code, out = run_json("ask", *extra, "--format", "json", "--input", str(note), "--", "hi")
        assert code == 0
        argv = recorded(tmp_path)["argv"]
        assert isinstance(argv, list)
        assert f"### {note}\nNOTE-BODY" in argv[1]
        overlay = recorded(tmp_path)["settings"]
        assert isinstance(overlay, dict)
        sealed = "read_file(/)" in overlay["permissions"]["deny"]
        assert sealed is bool(extra)
        assert out["profile"] == ("sealed" if extra else "read-only")


@pytest.mark.usefixtures("fake_agy", "project")
def test_overlay_subcommand() -> None:
    code, out = run_json("overlay", "--sealed")
    assert code == 0
    assert out["profile"] == "sealed"
    assert "read_url(regex:.*)" in out["overlay"]["permissions"]["deny"]  # type: ignore[index]


@pytest.mark.usefixtures("fake_agy")
def test_read_only_expands_read_globs(project: Path, tmp_path: Path) -> None:
    (project / "a").mkdir()
    for rel in (".env", "a/.env", "a/keep.txt"):
        (project / rel).write_text("x")
    settings(project, {"permissions": {"deny": ["Read(.env)"]}})
    code, out = run_json("ask", "--format", "json", "--", "hi")
    assert (code, out["status"]) == (0, "ok")
    assert out["restricted"] == []
    overlay = recorded(tmp_path)["settings"]
    assert isinstance(overlay, dict)
    deny = overlay["permissions"]["deny"]
    root = project.resolve()
    assert f"read_file({root / '.env'})" in deny
    assert f"read_file({root / 'a' / '.env'})" in deny
    assert not any("keep.txt" in rule for rule in deny)
    _, preview = run_json("overlay")
    # Complement entries track the parent directory, which the run itself
    # changes (record.json), so only the other rules must match exactly.
    preview_deny = preview["overlay"]["permissions"]["deny"]  # type: ignore[index]
    assert _not_complement(deny, root) == _not_complement(preview_deny, root)


@pytest.mark.usefixtures("fake_agy")
def test_nested_literal_read_rule_overlay_goes_by_file(project: Path, tmp_path: Path) -> None:
    # 14 letters give 2**14 case spellings per root spelling; inline in argv
    # that overlay is over 1 MiB, past macOS's ARG_MAX.
    (project / "packages" / "web").mkdir(parents=True)
    (project / "packages" / "web" / ".env").write_text("x")
    settings(project, {"permissions": {"deny": ["Read(./packages/web/.env)"]}})
    code, out = run_json("ask", "--format", "json", "--", "hi")
    assert (code, out["status"]) == (0, "ok"), out
    data = recorded(tmp_path)
    argv, overlay = data["argv"], data["settings"]
    assert isinstance(argv, list)
    assert isinstance(overlay, dict)
    run_dir = Path(str(out["runDir"]))
    assert argv[argv.index("--settings") + 1] == str(run_dir / "overlay.json")
    assert ((run_dir / "overlay.json").stat().st_mode & 0o777) == 0o600
    assert json.loads((run_dir / "overlay.json").read_text()) == overlay
    deny = overlay["permissions"]["deny"]
    root = project.resolve()
    assert f"read_file({root / 'packages' / 'web' / '.env'})" in deny
    if globmatch.CASE_INSENSITIVE:
        assert f"read_file({root / 'PACKAGES' / 'Web' / '.ENV'})" in deny
        assert len(deny) > 1 << 14


def _not_complement(deny: list[str], root: Path) -> list[str]:
    inside = f"read_file({root}/"
    return [r for r in deny if not r.startswith("read_file(/") or r.startswith(inside)]


@pytest.mark.usefixtures("fake_agy")
def test_read_only_denies_the_workspace_complement(project: Path, tmp_path: Path) -> None:
    (tmp_path / "sibling.txt").write_text("x")
    root = project.resolve()
    code, out = run_json("overlay")
    assert code == 0
    deny = out["overlay"]["permissions"]["deny"]  # type: ignore[index]
    assert f"read_file({root.parent / 'sibling.txt'})" in deny
    assert f"read_file({root})" not in deny
    assert out["restricted"] == []
    _, sealed = run_json("overlay", "--sealed")
    sealed_deny = sealed["overlay"]["permissions"]["deny"]  # type: ignore[index]
    assert not any("sibling.txt" in r for r in sealed_deny)


@pytest.mark.usefixtures("fake_agy")
def test_sealed_and_bare_read_do_not_walk(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def no_walk(*_args: object, **_kwargs: object) -> expand.Expansion:
        msg = "expansion must not run"
        raise AssertionError(msg)

    for name in ("expand", "complement", "launch_denies"):
        monkeypatch.setattr(expand, name, no_walk)
    old = os.umask(0o022)
    os.umask(old)
    try:
        settings(project, {"permissions": {"deny": ["Read(.env)"]}})
        assert cli.main(["overlay", "--sealed"]) == 0
        settings(project, {"permissions": {"deny": ["Read(.env)", "Read"]}})
        assert cli.main(["overlay"]) == 0
    finally:
        os.umask(old)  # cli.main sets umask 077 for the whole test process.
    capsys.readouterr()


@pytest.mark.usefixtures("fake_agy")
def test_prompt_file_blocked_by_read_rule(project: Path, tmp_path: Path) -> None:
    secret = project / "secret.md"
    secret.write_text("s")
    settings(project, {"permissions": {"deny": ["Read(./secret.md)"]}})
    code, out = run_json("ask", "--format", "json", "--prompt-file", str(secret))
    assert (code, out["status"]) == (6, "blocked-by-claude")
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy")
def test_malformed_settings_block(project: Path) -> None:
    settings(project, "not json")
    code, out = run_json("ask", "--format", "json", "--", "hi")
    assert (code, out["status"]) == (6, "blocked-by-claude")


@pytest.mark.usefixtures("fake_agy")
def test_self_check_blocks_without_starting_agy(project: Path, tmp_path: Path) -> None:
    settings(project, {"permissions": {"deny": ["Bash(agy:*)"]}})
    code, out = run_json("ask", "--format", "json", "--", "hi")
    assert (code, out["status"]) == (6, "blocked-by-claude")
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy")
def test_schema_snapshot(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "json")
    schema = project / "s.json"
    schema.write_text('{"type": "object"}')
    code, out = run_json("ask", "--sealed", "--format", "json", "--schema", str(schema), "--", "hi")
    assert (code, out["status"]) == (0, "ok")
    argv = recorded(tmp_path)["argv"]
    assert isinstance(argv, list)
    snap = argv[argv.index("--json-schema") + 1]
    assert snap == str(Path(str(out["runDir"])) / "schema.json")
    assert snap != str(schema)


@pytest.mark.parametrize(
    ("mode", "status", "code"),
    [
        ("denied", "denied", 0),
        ("autodeny", "denied", 0),
        ("toolerror", "ok", 0),
        ("noise", "ok", 0),
        ("auth", "not-ready", 3),
        ("empty", "error", 5),
        ("noresult", "error", 5),
    ],
)
@pytest.mark.usefixtures("fake_agy", "project")
def test_outcomes(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    status: str,
    code: int,
) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", mode)
    got_code, out = run_json("ask", "--format", "json", "--", "hi")
    assert (got_code, out["status"]) == (code, status)


@pytest.mark.usefixtures("fake_agy", "project")
def test_auth_failure_reason_names_agys_error_and_log(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "autherr")
    code, out = run_json("ask", "--format", "json", "--", "hi")
    log = Path(str(out["runDir"])) / "agy.log"
    assert (code, out["status"]) == (3, "not-ready")
    assert out["reason"] == (
        "agy reported an authentication or model problem: authentication failed or timed out "
        f"(see {log}); run `agy-hp preflight`"
    )


@pytest.mark.usefixtures("fake_agy", "project")
def test_tools_used_reported(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (project / "note.txt").write_text("x")
    monkeypatch.setenv("FAKE_AGY_MODE", "tools")
    monkeypatch.setenv("FAKE_AGY_READ", str(project / "note.txt"))
    code, out = run_json("ask", "--format", "json", "--", "hi")
    assert (code, out["status"]) == (0, "ok")
    assert out["toolsUsed"] == ["read_file", "search_web"]
    run_dir = Path(str(out["runDir"]))
    assert json.loads((run_dir / "result.json").read_text())["toolsUsed"] == [
        "read_file",
        "search_web",
    ]
    assert (run_dir / "events.jsonl").is_file()
    assert (run_dir / "result.md").read_text() == "fake answer"


@pytest.mark.usefixtures("fake_agy")
@pytest.mark.parametrize(
    ("args", "read", "deny"),
    [
        (("ask",), ".env", ["Read(.env)"]),
        (("ask",), ".ENV", ["Read(.env)"]),
        (("ask",), "/", []),
        (("ask", "--sealed"), "note.txt", []),
    ],
)
def test_post_run_read_check_withholds_the_answer(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    args: tuple[str, ...],
    read: str,
    deny: list[str],
) -> None:
    (project / ".env").write_text("secret")
    (project / "note.txt").write_text("x")
    if deny:
        settings(project, {"permissions": {"deny": deny}})
    asked = read if read == "/" else str(project / read)
    monkeypatch.setenv("FAKE_AGY_MODE", "tools")
    monkeypatch.setenv("FAKE_AGY_READ", asked)
    code, out = run_json(*args, "--format", "json", "--", "hi")
    assert (code, out["status"]) == (6, "blocked-by-claude"), out
    assert out["text"] is None
    assert asked in str(out["reason"])
    restricted = cast("list[dict[str, str]]", out["restricted"])
    assert restricted[-1] == {"category": "read_file", "rule": f"post-run: {asked}"}
    run_dir = Path(str(out["runDir"]))
    assert json.loads((run_dir / "result.json").read_text())["status"] == "blocked-by-claude"
    for name in CONTENT_FILES:
        assert not (run_dir / name).exists()


@pytest.mark.usefixtures("fake_agy")
def test_schema_invalid_answer_is_error(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "badjson")
    schema = project / "s.json"
    schema.write_text('{"type": "object"}')
    code, out = run_json("ask", "--sealed", "--format", "json", "--schema", str(schema), "--", "hi")
    assert (code, out["status"]) == (5, "error")


def _main_json(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, object]]:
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
    assert set(out) == KEYS
    assert out["exitCode"] == code
    return code, out


DENIED_LINES = (
    ev_init(),
    ev_step(
        1,
        "run_command",
        "ERROR",
        {"CommandLine": "cat /w/f"},
        DENY_MESSAGE.format(kind="command", arg="cat /w/f"),
    ),
    ev_result("partial\n"),
)


@pytest.mark.parametrize(
    ("status", "code", "outcome"),
    [
        ("ok", 0, {"rc": 0}),
        ("denied", 0, {"rc": 0, "lines": DENIED_LINES}),
        ("not-ready", 3, {"rc": 1, "stderr": "Error: authentication required"}),
        ("timeout", 4, {"rc": None, "timed_out": True}),
        ("timeout", 4, {"rc": 1, "elapsed": 700.0}),
        ("error", 5, {"rc": 0, "lines": (ev_init(),)}),
        ("error", 5, {"rc": 7, "stderr": "boom"}),
        ("interrupted", 130, {"rc": None, "sig": 2}),
        ("interrupted", 143, {"rc": None, "sig": 15}),
    ],
)
@pytest.mark.usefixtures("fake_agy", "project")
def test_contract_after_run(  # noqa: PLR0913, PLR0917
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    status: str,
    code: int,
    outcome: dict[str, object],
) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir(mode=0o700)

    def fake_run(_req: runner.RunRequest) -> runner.RunResult:
        rc, sig = cast("Optional[int]", outcome["rc"]), cast("Optional[int]", outcome.get("sig"))
        elapsed = cast("float", outcome.get("elapsed", 1.0))
        proc = runner.ProcessOutcome(rc, bool(outcome.get("timed_out")), sig, elapsed)
        lines = outcome.get("lines", (ev_init(), ev_result("answer\n")))
        stream = events.parse_stream("\n".join(lines))  # type: ignore[arg-type]
        # The real runner leaves these behind for the CLI to keep or drop.
        for name in ("events.jsonl", "agy.log", "stderr.txt"):
            (run_dir / name).write_text("content")
        return runner.RunResult(
            run_dir,
            "1.5.8",
            [],
            proc,
            stream,
            stream.result_text or "",
            str(outcome.get("stderr", "")),
            "",
        )

    monkeypatch.setattr(runner, "run_agy", fake_run)
    got, out = _main_json(capsys, "ask", "--format", "json", "--", "hi")
    assert (got, out["status"]) == (code, status)
    assert out["runDir"] == str(run_dir)
    assert json.loads((run_dir / "result.json").read_text())["status"] == status
    if status not in ("ok", "denied"):
        assert out["text"] is None
    if status == "interrupted":
        assert out["resultPath"] is None
        assert [p.name for p in run_dir.iterdir()] == ["result.json"]


@pytest.mark.parametrize(
    ("exc", "status", "code"),
    [
        (locate.LocateError("not-installed", "AGY_BIN is not executable"), "not-installed", 3),
        (locate.LocateError("not-ready", "agy 1.6.0 has not been validated"), "not-ready", 3),
        (runner.RunRefused("usage-error", "prompt is larger than 100 KiB"), "usage-error", 2),
        (fsafe.UnsafePathError("the run root is a symlink"), "error", 5),
    ],
)
@pytest.mark.usefixtures("fake_agy", "project")
def test_contract_before_run_dir(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    exc: Exception,
    status: str,
    code: int,
) -> None:
    def refuse(_req: runner.RunRequest) -> runner.RunResult:
        raise exc

    monkeypatch.setattr(runner, "run_agy", refuse)
    got, out = _main_json(capsys, "ask", "--format", "json", "--", "hi")
    assert (got, out["status"]) == (code, status)
    assert (out["runDir"], out["resultPath"], out["text"]) == (None, None, None)


@pytest.mark.usefixtures("fake_agy", "project")
def test_result_json_write_failure_keeps_contract(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def fail(_run_dir: Path, _payload: dict[str, object]) -> None:
        msg = "disk full"
        raise OSError(msg)

    monkeypatch.setattr(runner, "write_result_json", fail)
    got, out = _main_json(capsys, "ask", "--format", "json", "--", "hi")
    assert (got, out["status"]) == (5, "error")
    assert "result.json" in str(out["reason"])


@pytest.mark.usefixtures("fake_agy", "project")
def test_sigterm_before_launch_keeps_contract(tmp_path: Path) -> None:
    mark = tmp_path / "version-started"
    env = {**os.environ, "FAKE_AGY_MARK": str(mark), "FAKE_AGY_VERSION_SLEEP": "30"}
    proc = subprocess.Popen(
        [str(SHIM), "ask", "--format", "json", "--", "hi"],
        stdout=subprocess.PIPE,
        text=True,
        env=env,
    )
    deadline = time.monotonic() + 20
    while not mark.exists():
        assert time.monotonic() < deadline, "fake agy --version never started"
        assert proc.poll() is None, "the CLI exited before agy --version ran"
        time.sleep(0.05)
    proc.send_signal(signal.SIGTERM)
    stdout, _ = proc.communicate(timeout=20)
    out = json.loads(stdout)
    assert (proc.returncode, out["status"], out["exitCode"]) == (143, "interrupted", 143)
    assert set(out) == KEYS
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy", "project")
def test_sigint_before_persistence_keeps_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir(mode=0o700)
    stream = events.parse_stream("\n".join((ev_init(), ev_result("answer\n"))))
    done = runner.RunResult(
        run_dir, "1.5.8", [], runner.ProcessOutcome(0, False, None, 1.0), stream, "answer\n", "", ""
    )
    monkeypatch.setattr(runner, "run_agy", lambda _req: done)
    real_write = runner.write_result_json
    calls: list[object] = []

    def interrupt_once(path: Path, payload: dict[str, object]) -> None:
        calls.append(payload["status"])
        if len(calls) == 1:
            os.kill(os.getpid(), signal.SIGINT)
            time.sleep(5)  # The handler raises during this sleep.
        real_write(path, payload)

    monkeypatch.setattr(runner, "write_result_json", interrupt_once)
    got, out = _main_json(capsys, "ask", "--format", "json", "--", "hi")
    assert (got, out["status"], out["runDir"]) == (130, "interrupted", str(run_dir))
    assert json.loads((run_dir / "result.json").read_text())["status"] == "interrupted"


@pytest.mark.usefixtures("fake_agy", "project")
def test_sigint_after_run_withholds_run_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir(mode=0o700)
    for name in CONTENT_FILES:
        (run_dir / name).write_text("secret")
    stream = events.parse_stream("\n".join((ev_init(), ev_result("answer\n"))))
    done = runner.RunResult(
        run_dir, "1.5.8", [], runner.ProcessOutcome(0, False, None, 1.0), stream, "answer\n", "", ""
    )
    monkeypatch.setattr(runner, "run_agy", lambda _req: done)

    def interrupt(*_args: object, **_kwargs: object) -> list[str]:
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(5)  # The handler raises during this sleep.
        return []

    monkeypatch.setattr(readcheck, "violations", interrupt)
    got, out = _main_json(capsys, "ask", "--format", "json", "--", "hi")
    assert (got, out["status"], out["text"], out["resultPath"]) == (130, "interrupted", None, None)
    assert [p.name for p in run_dir.iterdir()] == ["result.json"]


@pytest.mark.usefixtures("fake_agy", "project")
def test_sigint_during_run_drops_run_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pidfile = tmp_path / "agy.pid"
    monkeypatch.setenv("FAKE_AGY_MODE", "hang")
    monkeypatch.setenv("FAKE_AGY_PIDFILE", str(pidfile))

    def interrupt_when_agy_runs() -> None:
        deadline = time.monotonic() + 20
        while not pidfile.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGINT)

    sender = threading.Thread(target=interrupt_when_agy_runs, daemon=True)
    sender.start()
    got, out = _main_json(capsys, "ask", "--format", "json", "--", "hi")
    sender.join(timeout=20)
    assert pidfile.exists(), "agy never started"
    assert (got, out["status"], out["text"], out["resultPath"]) == (130, "interrupted", None, None)
    run_dir = Path(str(out["runDir"]))
    assert not any((run_dir / name).exists() for name in CONTENT_FILES)
    assert json.loads((run_dir / "result.json").read_text())["status"] == "interrupted"


@pytest.mark.usefixtures("fake_agy", "project")
def test_sigint_after_run_dir_created_keeps_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    real_check = guards.check_launch

    def interrupt_at_pre_launch(
        rules: object,
        agy: locate.Resolved,
        run_argv: Optional[list[str]] = None,
        _env: object = None,
    ) -> None:
        real_check(rules, agy, run_argv)  # type: ignore[arg-type]
        if run_argv is not None:
            os.kill(os.getpid(), signal.SIGINT)
            time.sleep(5)  # The handler raises during this sleep.

    monkeypatch.setattr(guards, "check_launch", interrupt_at_pre_launch)
    got, out = _main_json(capsys, "ask", "--format", "json", "--", "hi")
    assert (got, out["status"]) == (130, "interrupted")
    run_dir = Path(str(out["runDir"]))
    assert json.loads((run_dir / "result.json").read_text())["status"] == "interrupted"
    assert not (tmp_path / "record.json").exists(), "agy must not have started"


class _SignalAfterLine:
    """A stdout that sends SIGINT to this process right after the first full line."""

    def __init__(self, stream: object) -> None:
        self.stream = stream
        self.fired = False

    def write(self, text: str) -> int:
        written = cast("int", self.stream.write(text))  # type: ignore[attr-defined]
        if text.endswith("\n") and not self.fired:
            self.fired = True
            os.kill(os.getpid(), signal.SIGINT)
            time.sleep(1)  # An installed handler raises during this sleep.
        return written

    def flush(self) -> None:
        self.stream.flush()  # type: ignore[attr-defined]


@pytest.mark.parametrize("args", [["ask", "--format", "json", "--", "hi"], ["preflight"]])
@pytest.mark.usefixtures("fake_agy", "project")
def test_signal_after_final_line_prints_nothing_more(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], args: list[str]
) -> None:
    monkeypatch.setattr(sys, "stdout", _SignalAfterLine(sys.stdout))
    old = os.umask(0o022)
    os.umask(old)
    try:
        code = cli.main(args)
    finally:
        os.umask(old)
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1, lines
    assert json.loads(lines[0])["status"] == "ok"
    assert code == 0


def _init_repo(project: Path) -> None:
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


@pytest.mark.usefixtures("fake_agy")
def test_review(project: Path, tmp_path: Path) -> None:
    _init_repo(project)
    code, out = run_json("review", "--format", "json")
    assert (code, out["status"]) == (2, "usage-error")
    (project / "a.txt").write_text("two\n")
    code, out = run_json("review", "--format", "json", "--focus", "naming")
    assert (code, out["status"], out["profile"]) == (0, "ok", "sealed")
    argv = recorded(tmp_path)["argv"]
    assert isinstance(argv, list)
    assert "Focus: naming" in argv[1]
    assert "+two" in argv[1]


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


@pytest.mark.parametrize("args", [["preflight", "--bogus"], ["validate", "--format", "xml"]])
@pytest.mark.usefixtures("fake_agy", "project")
def test_preflight_validate_usage_errors_are_json(args: list[str]) -> None:
    code, out = run_json(*args)
    assert (code, out["status"], out["exitCode"]) == (2, "usage-error", 2)


@pytest.mark.usefixtures("fake_agy")
def test_validate_refuses_argv_specific_rule(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", "1.6.0")
    settings(project, {"permissions": {"deny": ["Bash(agy -p*)"]}})
    code, out = run_json("validate")
    assert (code, out["status"]) == (5, "failed")
    assert out["probes"][0]["name"] == "self-check"  # type: ignore[index]
    assert not (tmp_path / "record.json").exists()


def test_shim_without_python(tmp_path: Path) -> None:
    bin_dir = tmp_path / "onlydirname"
    bin_dir.mkdir()
    (bin_dir / "dirname").symlink_to("/usr/bin/dirname")
    proc = subprocess.run(
        ["/bin/bash", str(SHIM), "preflight"],
        capture_output=True,
        text=True,
        env={"PATH": str(bin_dir)},
        check=False,
    )
    assert proc.returncode == 3
    assert proc.stderr.strip() == "agy-hp: python3 not found"


@pytest.mark.usefixtures("fake_agy", "project")
def test_shim_ignores_pythonpath(tmp_path: Path) -> None:
    decoy = tmp_path / "decoy" / "agy_hp"
    decoy.mkdir(parents=True)
    (decoy / "__init__.py").write_text("raise SystemExit('decoy imported')\n")
    env = {**os.environ, "PYTHONPATH": str(decoy.parent)}
    proc = subprocess.run(
        [str(SHIM), "preflight"], capture_output=True, text=True, env=env, check=False
    )
    assert json.loads(proc.stdout)["status"] == "ok"


@pytest.mark.usefixtures("fake_agy", "project")
def test_prune_failure_does_not_change_outcome(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def boom() -> int:
        msg = "pruned by a concurrent run"
        raise FileNotFoundError(msg)

    monkeypatch.setattr(runner, "prune_runs", boom)
    got, out = _main_json(capsys, "ask", "--format", "json", "--", "hi")
    assert (got, out["status"], out["text"]) == (0, "ok", "fake answer")


@pytest.mark.usefixtures("fake_agy", "project")
def test_timeout_above_limit_is_usage_error() -> None:
    code, out = run_json("ask", "--format", "json", "--timeout", "86401", "--", "hi")
    assert (code, out["status"]) == (2, "usage-error")


@pytest.mark.usefixtures("fake_agy")
def test_oversized_regular_file_is_usage_error(project: Path, tmp_path: Path) -> None:
    big = project / "big.txt"
    big.write_bytes(b"x" * (runner.PROMPT_CAP_BYTES + 1))
    code, out = run_json("ask", "--format", "json", "--prompt-file", str(big))
    assert (code, out["status"]) == (2, "usage-error")
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy")
def test_inputs_are_capped_cumulatively(project: Path, tmp_path: Path) -> None:
    half = project / "half.txt"
    half.write_bytes(b"x" * (runner.PROMPT_CAP_BYTES // 2 + 1))
    code, out = run_json(
        "ask", "--format", "json", "--input", str(half), "--input", str(half), "--", "hi"
    )
    assert (code, out["status"]) == (2, "usage-error")
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy")
def test_spent_budget_names_the_next_input(project: Path, tmp_path: Path) -> None:
    full = project / "full.md"
    full.write_bytes(b"x" * runner.PROMPT_CAP_BYTES)
    empty = project / "empty.txt"
    empty.write_bytes(b"")
    code, out = run_json(
        "ask", "--format", "json", "--prompt-file", str(full), "--input", str(empty)
    )
    assert (code, out["status"]) == (2, "usage-error")
    assert out["reason"] == f"the 100 KiB prompt budget is used up before {empty}"
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy")
def test_fifo_input_is_usage_error_without_hanging(project: Path, tmp_path: Path) -> None:
    fifo = project / "pipe"
    os.mkfifo(fifo)
    proc = subprocess.run(
        [str(SHIM), "ask", "--format", "json", "--input", str(fifo), "--", "hi"],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert (proc.returncode, json.loads(proc.stdout)["status"]) == (2, "usage-error")
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy")
def test_directory_input_is_usage_error(project: Path) -> None:
    code, out = run_json("ask", "--format", "json", "--input", str(project), "--", "hi")
    assert (code, out["status"]) == (2, "usage-error")


@pytest.mark.usefixtures("fake_agy")
def test_oversized_schema_is_usage_error(project: Path, tmp_path: Path) -> None:
    schema = project / "s.json"
    schema.write_bytes(b" " * (runner.PROMPT_CAP_BYTES + 1))
    code, out = run_json("ask", "--format", "json", "--schema", str(schema), "--", "hi")
    assert (code, out["status"]) == (2, "usage-error")
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy")
def test_sealed_run_reports_translated_restrictions(project: Path) -> None:
    # A glob whose static prefix is "/" covers the whole workspace, so
    # translation fails closed and reports it.
    settings(project, {"permissions": {"deny": ["Read(//*/x)"]}})
    code, out = run_json("ask", "--sealed", "--format", "json", "--", "hi")
    assert (code, out["status"]) == (0, "ok")
    assert out["restricted"] == [{"category": "read_file", "rule": "Read(//*/x)"}]


@pytest.mark.usefixtures("fake_agy", "project")
@pytest.mark.parametrize("version", ["1.0.0", "1.6.0"])
def test_version_gate_refusal_reports_agy_version(
    monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    monkeypatch.setenv("FAKE_AGY_VERSION", version)
    code, out = run_json("ask", "--format", "json", "--", "hi")
    assert (code, out["status"]) == (3, "not-ready")
    assert out["agyPath"]
    assert out["agyVersion"] == version


@pytest.mark.usefixtures("fake_agy")
def test_subdirectory_claude_settings_are_loaded(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Claude started in a package directory: its own settings, and relative
    # specs resolved against it, must add denies on top of the top level's.
    _init_repo(project)
    # Short names keep the case variants well under the entry cap.
    sub = project / "pk" / "fo"
    (sub / "s").mkdir(parents=True)
    (sub / "s" / "k").write_text("KEY")
    (project / "s").mkdir()
    (project / "s" / "t").write_text("TOP")
    settings(sub, {"permissions": {"deny": ["Read(./s/**)"]}})
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(sub))
    code, out = run_json("overlay")
    assert code == 0
    deny = out["overlay"]["permissions"]["deny"]  # type: ignore[index]
    root = project.resolve()
    assert out["restricted"] == []
    # The walk denies the matched directory itself.
    assert f"read_file({root / 'pk' / 'fo' / 's'})" in deny
    # The same spec resolved against the top level is kept too.
    assert f"read_file({root / 's'})" in deny
    code, out = run_json("ask", "--format", "json", "--input", str(sub / "s" / "k"), "--", "hi")
    assert (code, out["status"]) == (6, "blocked-by-claude"), out
    assert not (tmp_path / "record.json").exists()
    # agy's working directory stays the top level.
    run_json("ask", "--format", "json", "--", "hi")
    assert recorded(tmp_path)["cwd"] == str(root)


CONTENT_FILES = ("result.md", "events.jsonl", "agy.log", "stderr.txt")


@pytest.mark.usefixtures("fake_agy", "project")
def test_unparseable_stream_drops_run_files(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "deep")
    code, out = run_json("ask", "--format", "json", "--", "hi")
    assert (code, out["status"], out["text"], out["resultPath"]) == (5, "error", None, None), out
    run_dir = Path(str(out["runDir"]))
    assert not any((run_dir / name).exists() for name in CONTENT_FILES)
    assert json.loads((run_dir / "result.json").read_text())["status"] == "error"


@pytest.mark.usefixtures("fake_agy", "project")
def test_pre_launch_block_writes_result_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real_check = guards.check_launch

    def block_at_pre_launch(
        rules: object,
        agy: locate.Resolved,
        run_argv: Optional[list[str]] = None,
        _env: object = None,
    ) -> None:
        real_check(rules, agy, run_argv)  # type: ignore[arg-type]
        if run_argv is not None:
            msg = "Bash(agy -p*) needs approval"
            raise guards.Blocked(msg)

    monkeypatch.setattr(guards, "check_launch", block_at_pre_launch)
    got, out = _main_json(capsys, "ask", "--format", "json", "--", "hi")
    assert (got, out["status"], out["resultPath"]) == (6, "blocked-by-claude", None)
    run_dir = Path(str(out["runDir"]))
    saved = json.loads((run_dir / "result.json").read_text())
    assert (saved["status"], saved["reason"]) == ("blocked-by-claude", out["reason"])
    assert not (tmp_path / "record.json").exists(), "agy must not have started"


@pytest.mark.usefixtures("fake_agy", "project")
def test_exception_after_run_drops_run_files(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def boom(*_args: object, **_kwargs: object) -> runner.Classified:
        msg = "classify failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(runner, "classify", boom)
    got, out = _main_json(capsys, "ask", "--format", "json", "--", "hi")
    assert (got, out["status"], out["text"], out["resultPath"]) == (5, "error", None, None)
    run_dir = Path(str(out["runDir"]))
    assert not any((run_dir / name).exists() for name in CONTENT_FILES)
    assert json.loads((run_dir / "result.json").read_text())["status"] == "error"


@pytest.mark.usefixtures("fake_agy", "project")
def test_read_check_runs_before_classify(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # A classify failure must not skip the check: it has already withheld.
    order: list[str] = []
    real_violations = readcheck.violations

    def violations(*args: object, **kwargs: object) -> list[str]:
        order.append("readcheck")
        return real_violations(*args, **kwargs)  # type: ignore[arg-type]

    def classify(*_args: object, **_kwargs: object) -> runner.Classified:
        order.append("classify")
        msg = "classify failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(readcheck, "violations", violations)
    monkeypatch.setattr(runner, "classify", classify)
    _main_json(capsys, "ask", "--format", "json", "--", "hi")
    assert order == ["readcheck", "classify"]


@pytest.mark.usefixtures("fake_agy")
def test_result_md_write_failure_drops_run_files(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (project / "note.txt").write_text("x")
    monkeypatch.setenv("FAKE_AGY_MODE", "tools")
    monkeypatch.setenv("FAKE_AGY_READ", str(project / "note.txt"))
    real_write = fsafe.write_new_file

    def write(path: Path, data: bytes) -> None:
        if path.name == "result.md":
            msg = "disk full"
            raise OSError(msg)
        real_write(path, data)

    monkeypatch.setattr(fsafe, "write_new_file", write)
    got, out = _main_json(capsys, "ask", "--format", "json", "--", "hi")
    assert (got, out["status"], out["resultPath"], out["text"]) == (5, "error", None, None)
    assert "result.md" in str(out["reason"])
    # The failure no longer loses what the finished run already reported.
    assert out["agyVersion"] == "1.5.8"
    assert out["toolsUsed"] == ["read_file", "search_web"]
    run_dir = Path(str(out["runDir"]))
    assert not any((run_dir / name).exists() for name in CONTENT_FILES)
    assert json.loads((run_dir / "result.json").read_text())["status"] == "error"


@pytest.mark.usefixtures("fake_agy")
def test_withhold_unlink_failure_stays_blocked(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (project / ".env").write_text("secret")
    settings(project, {"permissions": {"deny": ["Read(.env)"]}})
    monkeypatch.setenv("FAKE_AGY_MODE", "tools")
    monkeypatch.setenv("FAKE_AGY_READ", str(project / ".env"))
    real_unlink = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:  # noqa: FBT002
        if self.name == "events.jsonl":
            msg = "operation not permitted"
            raise PermissionError(msg)
        real_unlink(self, missing_ok)

    monkeypatch.setattr(Path, "unlink", unlink)
    got, out = _main_json(capsys, "ask", "--format", "json", "--", "hi")
    assert (got, out["status"], out["text"]) == (6, "blocked-by-claude", None), out
    reason = str(out["reason"])
    assert reason.startswith("agy read a path that policy forbids: ")
    assert "; run files could not all be removed: operation not permitted" in reason
    run_dir = Path(str(out["runDir"]))
    # One failed unlink must not spare the files after it.
    assert [n for n in CONTENT_FILES if (run_dir / n).exists()] == ["events.jsonl"]
    assert json.loads((run_dir / "result.json").read_text())["reason"] == reason


@pytest.mark.usefixtures("fake_agy")
def test_withheld_answer_never_writes_result_md(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (project / ".env").write_text("secret")
    settings(project, {"permissions": {"deny": ["Read(.env)"]}})
    monkeypatch.setenv("FAKE_AGY_MODE", "tools")
    monkeypatch.setenv("FAKE_AGY_READ", str(project / ".env"))
    written: list[str] = []
    real_write = fsafe.write_new_file

    def write(path: Path, data: bytes) -> None:
        written.append(path.name)
        real_write(path, data)

    monkeypatch.setattr(fsafe, "write_new_file", write)
    got, out = _main_json(capsys, "ask", "--format", "json", "--", "hi")
    assert (got, out["status"]) == (6, "blocked-by-claude")
    assert "prompt.md" in written
    assert "result.md" not in written


@pytest.fixture
def glob_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    proj = tmp_path / "a[b]"
    proj.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(proj))
    return proj


@pytest.mark.usefixtures("fake_agy")
def test_input_under_a_glob_named_root_fails_closed(glob_project: Path, tmp_path: Path) -> None:
    (glob_project / "secrets").mkdir()
    (glob_project / "secrets" / "a").write_text("SECRET-BODY")
    settings(glob_project, {"permissions": {"deny": ["Read(secrets/a)"]}})
    code, out = run_json(
        "ask", "--format", "json", "--input", str(glob_project / "secrets" / "a"), "--", "hi"
    )
    assert code != 0
    assert out["status"] != "ok"
    assert "SECRET-BODY" not in json.dumps(out)
    assert not (tmp_path / "record.json").exists()


@pytest.mark.usefixtures("fake_agy")
def test_review_diff_under_a_glob_named_root_fails_closed(
    glob_project: Path, tmp_path: Path
) -> None:
    _init_repo(glob_project)
    settings(glob_project, {"permissions": {"deny": ["Read(./a.txt)"]}})
    (glob_project / "a.txt").write_text("SECRET-BODY\n")
    code, out = run_json("review", "--format", "json")
    assert out["status"] != "ok"
    assert code != 0
    assert not (tmp_path / "record.json").exists()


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
def test_staged_review_size_hint_omits_base(project: Path, tmp_path: Path) -> None:
    _init_repo(project)
    (project / "a.txt").write_text("two\n")
    subprocess.run(["git", "add", "a.txt"], cwd=project, check=True)
    big = tmp_path / "big.md"
    big.write_text("x" * (100 * 1024))
    code, out = run_json("review", "--format", "json", "--staged", "--input", str(big))
    assert (code, out["status"]) == (2, "usage-error")
    assert "--base" not in str(out["reason"])
    assert "fewer or smaller --input files" in str(out["reason"])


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
def test_schema_answer_comes_from_structured_output(monkeypatch: pytest.MonkeyPatch) -> None:
    # Measured on agy 1.5.10: after a denied read, result.response held prose
    # followed by the JSON, while structured_output held the object alone.
    monkeypatch.setenv("FAKE_AGY_MODE", "custom")
    monkeypatch.setenv("FAKE_AGY_RESPONSE", "Reads were denied.\n" + json.dumps(GOOD_REVIEW))
    monkeypatch.setenv("FAKE_AGY_STRUCTURED", json.dumps(GOOD_REVIEW))
    code, out = run_json(
        "ask", "--sealed", "--format", "json", "--schema", "builtin:review", "--", "hi"
    )
    assert (code, out["status"]) == (0, "ok")
    assert json.loads(str(out["text"])) == GOOD_REVIEW
    assert json.loads(Path(str(out["resultPath"])).read_text()) == GOOD_REVIEW


@pytest.mark.usefixtures("fake_agy", "project")
def test_structured_output_still_gets_the_shape_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_AGY_MODE", "custom")
    monkeypatch.setenv("FAKE_AGY_RESPONSE", json.dumps(GOOD_REVIEW))
    monkeypatch.setenv("FAKE_AGY_STRUCTURED", json.dumps({"verdict": "approve"}))
    code, out = run_json(
        "ask", "--sealed", "--format", "json", "--schema", "builtin:review", "--", "hi"
    )
    assert (code, out["status"]) == (5, "error")
    assert out["reason"] == "answer does not match the review schema: missing key 'findings' at $"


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


@pytest.mark.usefixtures("project")
def test_validate_runs_the_commands_probes(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: dict[str, object] = {}

    def fake(**kwargs: object) -> dict[str, object]:
        seen.update(kwargs)
        return {
            "status": "ok",
            "agyPath": None,
            "agyVersion": None,
            "source": None,
            "commands": False,
            "probes": [],
        }

    monkeypatch.setattr(probes, "validate_binary", fake)
    old = os.umask(0o022)
    os.umask(old)
    try:
        assert cli.main(["validate"]) == 0
    finally:
        os.umask(old)
    capsys.readouterr()
    assert seen["commands"] is commands_probes.run_commands


COMMANDS_NOTE_HEAD = "agy-hp note: you are working in a throwaway copy of the repository at "
# macOS adds this to every process whatever environment it was given (an
# `env -i` Python child shows it); Python's locale coercion adds LC_CTYPE,
# which the LC_ prefix already allows.
PLATFORM_ADDED = frozenset({"__CF_USER_TEXT_ENCODING"})
NOT_VALIDATED = (
    "the commands profile has not been validated on agy 1.5.8; run /agy-hp:setup to validate it"
)
REFUSED = ev_step(
    1,
    "run_command",
    "DONE",
    {"CommandLine": "ls /Volumes"},
    output=(
        "Command exited with code 1.\n\nCommand output:\nls: /Volumes: Operation not permitted\r\n"
    ),
)


@pytest.fixture
def commands_ready(fake_agy: Path, project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A git project and a fake agy validated for the commands profile.

    The fake agy reads its FAKE_AGY_* settings from its environment, which the
    profile's allowlist would otherwise strip.
    """
    _init_repo(project)
    monkeypatch.setattr(sandbox, "ENV_PREFIXES", (*sandbox.ENV_PREFIXES, "FAKE_AGY_"))
    locate.record_validated(locate.fingerprint(str(fake_agy), "1.5.8"), profiles=("commands",))
    return project


def _no_runs() -> bool:
    root = runner.runs_root()
    return not root.exists() or not any(root.iterdir())


def _stub_commands_run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    lines: tuple[str, ...] = (ev_init(), ev_result("answer\n")),
    outcome: Optional[runner.ProcessOutcome] = None,
    raises: Optional[Exception] = None,
    absent: tuple[str, ...] = (),
) -> list[runner.RunRequest]:
    seen: list[runner.RunRequest] = []

    def fake(req: runner.RunRequest) -> runner.RunResult:
        seen.append(req)
        assert req.run_dir is not None
        assert (req.workdir / "a.txt").is_file(), "the copy exists while agy runs"
        for name in absent:
            assert not (req.workdir / name).exists(), name
        if raises is not None:
            raise raises
        stream = events.parse_stream("\n".join(lines))
        done = outcome or runner.ProcessOutcome(0, False, None, 1.0)
        text = stream.result_text or ""
        return runner.RunResult(req.run_dir, "1.5.8", [], done, stream, text, "", "")

    monkeypatch.setattr(runner, "run_agy", fake)
    return seen


@pytest.mark.usefixtures("commands_ready")
@pytest.mark.parametrize("flag", [("--commands",), ("--profile", "commands")])
def test_commands_profile_runs_agy_in_a_removed_copy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flag: tuple[str, ...],
) -> None:
    monkeypatch.setenv("AGY_HP_CANARY", "secret")
    monkeypatch.setenv("ANTIGRAVITY_CANARY", "secret")
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    code, out = _main_json(capsys, "ask", *flag, "--format", "json", "--", "hi")
    assert (code, out["status"], out["profile"]) == (0, "ok", "commands")
    copy_root = Path(str(out["runDir"])) / "workspace"
    rec = cast("dict[str, Any]", recorded(tmp_path))
    assert os.path.realpath(rec["cwd"]) == os.path.realpath(copy_root)
    assert rec["settings"]["toolPermission"] == "proceed-in-sandbox"
    assert (rec["settings"]["permissions"]["allow"], rec["settings"]["permissions"]["ask"]) == (
        [],
        [],
    )
    assert rec["argv"][1].startswith(f"{COMMANDS_NOTE_HEAD}{copy_root}.\n")
    assert rec["argv"][1].endswith("\n\nhi")
    env = rec["env"]
    assert all(
        k in sandbox.ENV_NAMES
        or k in PLATFORM_ADDED
        or k == "TMPDIR"
        or k.startswith(("LC_", "XDG_", "FAKE_AGY_"))
        for k in env
    ), env
    assert {"LC_ALL", "XDG_DATA_HOME", "HOME", "TMPDIR"} <= set(env)
    assert "AGY_HP_CANARY" not in env
    assert "ANTIGRAVITY_CANARY" not in env
    assert rec["tmpdir"] == str(copy_root / ".agy-hp-tmp")
    assert not copy_root.exists()


@pytest.mark.usefixtures("fake_agy", "project")
@pytest.mark.parametrize("flag", [(), ("--sealed",)])
def test_sealed_and_read_only_runs_keep_the_full_environment(
    tmp_path: Path, flag: tuple[str, ...]
) -> None:
    code, out = run_json("ask", *flag, "--format", "json", "--", "hi")
    assert (code, out["status"]) == (0, "ok")
    env = cast("list[str]", recorded(tmp_path)["env"])
    assert {"HOME", "AGY_BIN", "FAKE_AGY_RECORD"} <= set(env)


@pytest.mark.usefixtures("commands_ready")
def test_a_failed_complement_fails_the_run(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    reason = "workspace complement: more than 200000 entries"
    monkeypatch.setattr(expand, "complement", lambda _root, **_kw: expand.Expansion((), reason))
    code, out = _main_json(capsys, "ask", "--commands", "--format", "json", "--", "hi")
    assert (code, out["status"], out["reason"]) == (5, "error", reason)
    assert not (Path(str(out["runDir"])) / "workspace").exists()


@pytest.mark.usefixtures("commands_ready")
def test_a_copy_left_by_a_failed_write_is_removed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    reason = "a file changed while the copy was made: x; try again"

    def fail(root: Path, *_args: object, **_kwargs: object) -> list[str]:
        (root / "partial.txt").write_text("p")
        raise workcopy.CopyError("error", reason)  # noqa: EM101 - a status, not a message

    monkeypatch.setattr(workcopy, "_write", fail)
    code, out = _main_json(capsys, "ask", "--commands", "--format", "json", "--", "hi")
    assert (code, out["status"], out["reason"]) == (5, "error", reason)
    assert not (Path(str(out["runDir"])) / "workspace").exists()


@pytest.mark.usefixtures("project")
def test_review_does_not_accept_the_commands_profile(capsys: pytest.CaptureFixture[str]) -> None:
    code, out = _main_json(capsys, "review", "--profile", "commands", "--format", "json")
    assert (code, out["status"]) == (2, "usage-error")


@pytest.mark.usefixtures("fake_agy", "project")
def test_commands_outside_a_git_repository_is_a_usage_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out = _main_json(capsys, "ask", "--commands", "--format", "json", "--", "hi")
    assert (code, out["status"], out["reason"]) == (2, "usage-error", cli.NO_REPO_REASON)
    assert _no_runs()


@pytest.mark.usefixtures("commands_ready")
def test_a_bare_read_rule_blocks_the_commands_profile(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    settings(project, {"permissions": {"deny": ["Read"]}})
    code, out = _main_json(capsys, "ask", "--commands", "--format", "json", "--", "hi")
    assert (code, out["status"], out["reason"]) == (6, "blocked-by-claude", cli.READ_ALL_REASON)


@pytest.mark.usefixtures("fake_agy")
def test_a_binary_not_validated_for_commands_is_not_ready(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _init_repo(project)
    code, out = _main_json(capsys, "ask", "--commands", "--format", "json", "--", "hi")
    assert (code, out["status"], out["reason"]) == (3, "not-ready", NOT_VALIDATED)
    assert _no_runs()


@pytest.mark.usefixtures("commands_ready")
@pytest.mark.parametrize(
    ("lines", "outcome", "status"),
    [
        ((ev_init(), ev_result("answer\n")), None, "ok"),
        ((ev_init(), REFUSED, ev_result("answer\n")), None, "denied"),
        ((ev_init(), ev_result("")), None, "error"),
        ((ev_init(),), runner.ProcessOutcome(None, True, None, 600.0), "timeout"),
        ((ev_init(),), runner.ProcessOutcome(None, False, signal.SIGINT, 1.0), "interrupted"),
        ((ev_init(),), runner.ProcessOutcome(None, False, signal.SIGTERM, 1.0), "interrupted"),
        (
            (ev_init(),),
            runner.ProcessOutcome(None, False, signal.SIGTERM, 1.0, cancelled=True),
            "interrupted",
        ),
    ],
)
def test_the_copy_is_removed_on_every_outcome(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    lines: tuple[str, ...],
    outcome: Optional[runner.ProcessOutcome],
    status: str,
) -> None:
    seen = _stub_commands_run(monkeypatch, lines=lines, outcome=outcome)
    _code, out = _main_json(capsys, "ask", "--commands", "--format", "json", "--", "hi")
    assert out["status"] == status
    assert not seen[0].workdir.exists()


@pytest.mark.usefixtures("commands_ready")
def test_the_copy_is_removed_when_the_launch_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen = _stub_commands_run(monkeypatch, raises=OSError("exec failed"))
    code, out = _main_json(capsys, "ask", "--commands", "--format", "json", "--", "hi")
    assert (code, out["status"]) == (5, "error")
    assert not seen[0].workdir.exists()


@pytest.mark.usefixtures("commands_ready")
def test_the_copy_is_removed_after_a_signal_in_the_read_check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen = _stub_commands_run(monkeypatch)

    def interrupt(*_args: object, **_kwargs: object) -> list[str]:
        os.kill(os.getpid(), signal.SIGINT)
        time.sleep(5)  # The handler raises during this sleep.
        return []

    monkeypatch.setattr(readcheck, "violations", interrupt)
    code, out = _main_json(capsys, "ask", "--commands", "--format", "json", "--", "hi")
    assert (code, out["status"]) == (130, "interrupted")
    assert not seen[0].workdir.exists()


@pytest.mark.usefixtures("commands_ready")
@pytest.mark.parametrize("inside", [True, False])
def test_the_read_check_uses_the_copy_as_its_root(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    inside: bool,
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("x")

    def fake(req: runner.RunRequest) -> runner.RunResult:
        assert req.run_dir is not None
        path = req.workdir / "a.txt" if inside else outside
        step = ev_step(1, "read_file", "DONE", {"Path": str(path)})
        stream = events.parse_stream("\n".join((ev_init(), step, ev_result("answer\n"))))
        done = runner.ProcessOutcome(0, False, None, 1.0)
        return runner.RunResult(req.run_dir, "1.5.8", [], done, stream, "answer\n", "", "")

    monkeypatch.setattr(runner, "run_agy", fake)
    code, out = _main_json(capsys, "ask", "--commands", "--format", "json", "--", "hi")
    if inside:
        assert (code, out["status"]) == (0, "ok")
    else:
        assert (code, out["status"]) == (6, "blocked-by-claude")
        assert out["reason"] == f"agy read a path that policy forbids: {outside}"


@pytest.mark.usefixtures("commands_ready")
def test_the_note_counts_toward_the_prompt_cap(capsys: pytest.CaptureFixture[str]) -> None:
    prompt = "x" * (runner.PROMPT_CAP_BYTES - 10)
    code, out = _main_json(capsys, "ask", "--format", "json", "--", prompt)
    assert (code, out["status"]) == (0, "ok")
    code, out = _main_json(capsys, "ask", "--commands", "--format", "json", "--", prompt)
    assert (code, out["status"]) == (2, "usage-error")
    assert "100 KiB" in str(out["reason"])
    assert not (Path(str(out["runDir"])) / "workspace").exists()


@pytest.mark.usefixtures("commands_ready")
def test_read_denied_files_stay_out_of_the_copy(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (project / "secret.txt").write_text("s\n")
    settings(project, {"permissions": {"deny": ["Read(secret.txt)"]}})
    _stub_commands_run(monkeypatch, absent=("secret.txt",))
    code, out = _main_json(capsys, "ask", "--commands", "--format", "json", "--", "hi")
    assert (code, out["status"]) == (0, "ok")
    assert {"category": "copy", "rule": "secret.txt"} in cast("list[object]", out["restricted"])


@pytest.mark.usefixtures("project")
def test_overlay_refuses_the_commands_profile(capsys: pytest.CaptureFixture[str]) -> None:
    code, out = _main_json(capsys, "overlay", "--profile", "commands")
    assert (code, out["status"], out["reason"]) == (2, "usage-error", cli.OVERLAY_COMMANDS_REASON)


@pytest.mark.usefixtures("fake_agy", "project")
def test_background_commands_outside_a_git_repository_starts_no_job(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out = _main_json(
        capsys, "ask", "--commands", "--background", "--format", "json", "--", "hi"
    )
    assert (code, out["status"], out["reason"]) == (2, "usage-error", cli.NO_REPO_REASON)
    assert _no_runs()


@pytest.mark.usefixtures("fake_agy")
def test_a_failed_commands_launch_still_reports_translated_restrictions(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _init_repo(project)
    # A deny on an ancestor of the project covers the workspace: it is reported
    # as restricted without becoming the whole-filesystem deny that blocks.
    rule = f"Read(/{project.parent}/**)"
    settings(project, {"permissions": {"deny": [rule]}})
    code, out = _main_json(capsys, "ask", "--commands", "--format", "json", "--", "hi")
    assert (code, out["status"], out["reason"]) == (3, "not-ready", NOT_VALIDATED)
    assert out["restricted"] == [{"category": "read_file", "rule": rule}]


@pytest.mark.usefixtures("fake_agy")
def test_background_commands_on_a_binary_not_validated_for_them_starts_no_job(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _init_repo(project)
    code, out = _main_json(
        capsys, "ask", "--commands", "--background", "--format", "json", "--", "hi"
    )
    assert (code, out["status"], out["reason"]) == (3, "not-ready", NOT_VALIDATED)
    assert _no_runs()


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


SETTINGS_KEYS = {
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


def main_settings(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, dict[str, Any]]:
    old = os.umask(0o022)
    os.umask(old)
    try:
        code = cli.main(["settings", *args])
    finally:
        os.umask(old)  # cli.main sets umask 077 for the whole test process.
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1, lines
    out = json.loads(lines[0])
    assert isinstance(out, dict)
    assert set(out) == SETTINGS_KEYS
    assert out["exitCode"] == code
    return code, out


@pytest.mark.usefixtures("project")
def test_settings_plans_and_applies(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(claude_rules, "MANAGED_ROOTS", {sys.platform: tmp_path / "managed"})
    (Path.home() / ".claude").mkdir()
    code, out = main_settings(capsys)
    assert (code, out["status"], out["shimPath"]) == (0, "ok", str(SHIM.resolve()))
    assert len(out["changes"]) == 1
    assert out["changes"][0]["role"] == "user"
    code, out = main_settings(capsys, "--apply", out["planId"])
    assert (code, out["applied"]) == (0, True)
    data = json.loads((Path.home() / ".claude" / "settings.json").read_text())
    assert data["permissions"]["allow"] == [f"Bash({SHIM.resolve()}:*)"]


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
    calls: list[tuple[Path, Optional[Path]]] = []

    def record(
        project_root: Path, launch_dir: Optional[Path], **kwargs: object
    ) -> dict[str, object]:
        calls.append((project_root, launch_dir))
        return settings_update.result_object("ok", None, str(kwargs["shim"]), None, [], False)

    monkeypatch.setattr(settings_update, "run", record)
    code, _ = main_settings(capsys)
    assert code == 0
    assert calls == [(project.resolve(), sub.resolve() if below else None)]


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
    assert at_root["status"] == "ok"
    assert expected not in [c["path"] for c in at_root["changes"]]
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(sub))
    code, out = main_settings(capsys)
    assert code == 0
    [change] = [c for c in out["changes"] if c["role"] == "local"]
    assert change["path"] == expected
    assert change["remove"] == [{"key": "permissions.allow", "entry": entry}]


@pytest.mark.parametrize("args", [["--apply"], ["--help"], ["-h"], ["--bogus"]])
def test_settings_usage_errors_keep_the_shape(args: list[str]) -> None:
    proc = run("settings", *args)
    [line] = proc.stdout.splitlines()
    out = json.loads(line)
    assert set(out) == SETTINGS_KEYS
    assert (out["status"], out["exitCode"], proc.returncode) == ("usage-error", 2, 2)


def test_settings_interrupted_result_keeps_the_shape(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli._emit_any("settings", contract.Result("interrupted", signal_received=15), True)
    out = json.loads(capsys.readouterr().out)
    assert set(out) == SETTINGS_KEYS
    assert (code, out["status"], out["exitCode"]) == (143, "interrupted", 143)


def test_settings_subprocess_prints_one_line() -> None:
    proc = run("settings", "--format", "text")
    [line] = proc.stdout.splitlines()
    out = json.loads(line)
    assert set(out) == SETTINGS_KEYS
    assert out["exitCode"] == proc.returncode


def test_settings_interrupt_is_held_until_the_line_is_printed(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    project: Path,
) -> None:
    monkeypatch.setattr(claude_rules, "MANAGED_ROOTS", {sys.platform: tmp_path / "managed"})
    stale = {"permissions": {"allow": ["Bash(/old/agy-hp/0.6.1/bin/agy-hp:*)"]}}
    user = Path.home() / ".claude" / "settings.json"
    local = project / ".claude" / "settings.local.json"
    for path in (user, local):
        path.parent.mkdir()
        path.write_text(json.dumps(stale))
    _, out = main_settings(capsys)
    plan_id = out["planId"]
    real_write = settings_update.write_file
    calls: list[Path] = []

    def interrupted_write(target: Path, data: bytes, mode: int) -> None:
        # Delivered while _settings holds the signals, so it can cut neither
        # this write nor the next one short.
        if not calls:
            os.kill(os.getpid(), signal.SIGINT)
        calls.append(target)
        real_write(target, data, mode)

    monkeypatch.setattr(settings_update, "write_file", interrupted_write)
    code, out = main_settings(capsys, "--apply", plan_id)
    assert (code, out["status"], out["applied"]) == (0, "ok", True)
    assert out["written"] == [str(user.resolve()), str(local.resolve())]
