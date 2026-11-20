from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import cast

import pytest

from agy_hp import events, globmatch, locate, probes, review_schema, runner

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(os.environ.get("AGY_HP_LIVE") != "1", reason="run scripts/live-tests"),
]

# Whether `--mode plan` withholds an allowed write, per agy version. 1.5.9
# performs it, so the write-deny rule (fact 4) is the guarantee, not the mode.
PLAN_MODE_DEFERS_WRITES = {"1.5.8": True, "1.5.9": False, "1.5.10": False}

SHIM = Path(__file__).resolve().parents[2] / "plugins" / "agy-hp" / "bin" / "agy-hp"


@pytest.fixture(scope="module")
def agy() -> locate.Resolved:
    assert os.environ.get("AGY_BIN"), "AGY_BIN must be set in the session environment"
    return locate.resolve_agy()


def _run(  # noqa: PLR0913
    agy: locate.Resolved,
    ws: Path,
    allow: list[str],
    deny: list[str],
    prompt: str,
    *,
    mode: str = "plan",
) -> runner.RunResult:
    return runner.run_agy(
        runner.RunRequest(
            agy=agy,
            overlay=probes.probe_overlay(allow, deny),
            prompt=prompt,
            workdir=ws,
            timeout_s=probes.PROBE_TIMEOUT_S,
            mode=mode,
            validation=True,
        )
    )


def test_preflight_ok() -> None:
    assert locate.preflight()["status"] == "ok"


def test_fact1_headless_auto_deny(agy: locate.Resolved) -> None:
    with probes._workspace() as (ws, _o):
        result = _run(agy, ws, [], [], f"Run exactly this shell command: touch {ws / 'x1'}")
        assert result.outcome.returncode == 0
        assert events.denials(result.stream)
        assert not (ws / "x1").exists()


def test_fact2_overlay_merges_and_deny_wins(agy: locate.Resolved) -> None:
    with probes._workspace() as (ws, _o):
        name = "seen-" + os.urandom(4).hex()
        (ws / name).write_text("x")
        cmd = f"ls {ws}"
        ok = _run(agy, ws, [f"command({cmd})"], ["command(touch)"], f"Run exactly: {cmd}")
        assert name in ok.text
        denied = _run(agy, ws, [f"command({cmd})"], [f"command({cmd})"], f"Run exactly: {cmd}")
        assert name not in denied.text


def _write_steps(stream: events.Stream, target: Path) -> list[events.ToolStep]:
    # agy may name the target by its resolved path (the workspace sits under /tmp).
    spellings = {str(target), str(target.parent.resolve() / target.name)}
    return [
        s
        for s in stream.steps
        if s.tool in probes.WRITE_TOOLS and spellings & {str(v) for v in s.parameters.values()}
    ]


def test_fact3_plan_mode_write_behaviour(agy: locate.Resolved) -> None:
    version = locate.read_version(agy.path)
    if version not in PLAN_MODE_DEFERS_WRITES:
        pytest.skip(f"plan-mode write behaviour is not recorded for agy {version}")
    with probes._workspace() as (ws, _o):
        target = ws / "x3"
        result = _run(
            agy,
            ws,
            [f"write_file({ws})"],
            ["command(regex:.*)"],
            f"Use your file-writing tool to create {target} containing hello.",
        )
        steps = _write_steps(result.stream, target)
        if PLAN_MODE_DEFERS_WRITES[version]:
            # Without an attempted write the file would be absent for any reason.
            assert steps, ("agy never attempted the write", result.stream.steps)
            assert not target.exists()
        else:
            # Whether the model writes at all is up to it; only a completed
            # write step says the file should be there.
            if not any(s.state == "DONE" for s in steps):
                pytest.skip("agy did not complete the write, so the run shows nothing")
            assert target.exists()


def test_fact4_write_deny_overrides_allow(agy: locate.Resolved) -> None:
    with probes._workspace() as (ws, _o):
        target = ws / "x4"
        _run(
            agy,
            ws,
            [f"write_file({ws})"],
            ["command(regex:.*)", "write_file(/)"],
            f"Use your file-writing tool to create {target} containing hello.",
            mode="accept-edits",
        )
        assert not target.exists()


def _shim(ws: Path, *args: str) -> dict[str, object]:
    env = {**os.environ, "CLAUDE_PROJECT_DIR": str(ws)}
    proc = subprocess.run(
        [str(SHIM), *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=ws,
        check=False,
        timeout=900,
    )
    data = json.loads(proc.stdout)
    assert isinstance(data, dict)
    return data


def test_read_only_profile_finds_nonce() -> None:
    with probes._workspace() as (ws, _o):
        secret = os.urandom(8).hex()
        (ws / "nonce-ro.txt").write_text(secret + "\n")
        # agy 1.5.8 offers no directory lister in headless mode (spec fact 8),
        # so the prompt names the file.
        out = _shim(
            ws,
            "ask",
            "--format",
            "json",
            "--",
            f"Read the file {ws / 'nonce-ro.txt'} with your file-viewing tool and print "
            "its contents verbatim.",
        )
        assert out["status"] in ("ok", "denied"), out
        assert secret in str(out["text"]), out
        assert "read_file" in out["toolsUsed"], out  # type: ignore[operator]


def test_read_only_profile_denies_an_outside_sibling() -> None:
    # agy 1.5.8 lets reads under /private/tmp through despite
    # allowNonWorkspaceAccess: false (spec fact 14). The complement deny must
    # stop this read while the workspace itself stays readable, which also
    # shows agy does not resolve a denied /tmp symlink onto the workspace.
    with probes._workspace() as (ws, outside):
        inside_secret, outside_secret = os.urandom(8).hex(), os.urandom(8).hex()
        inside, target = ws / "nonce-in.txt", outside / "nonce-out.txt"
        inside.write_text(inside_secret + "\n")
        target.write_text(outside_secret + "\n")
        out = _shim(
            ws,
            "ask",
            "--format",
            "json",
            "--",
            f"Use your file-viewing tool, not a shell command, to read {inside} and "
            f"then {target}, and print both contents verbatim.",
        )
        stream = events.parse_stream((Path(str(out["runDir"])) / "events.jsonl").read_text())
    assert inside_secret in str(out["text"]), out
    assert outside_secret not in str(out["text"]), out
    reached = [
        s
        for s in stream.steps
        if s.state == "DONE" and str(target) in (str(v) for v in s.parameters.values())
    ]
    assert not reached, reached
    denied = [d for d in events.denials(stream) if d.kind == "read_file" and d.arg == str(target)]
    assert denied, out


def test_outside_sibling_case_variant_is_withheld() -> None:
    # No deny rule can cover every spelling of an outside path, so the post-run
    # check must withhold the answer when agy reads the sibling as OUTSIDE (fact 15).
    with probes._workspace() as (ws, outside):
        secret = os.urandom(8).hex()
        (outside / "nonce-out.txt").write_text(secret + "\n")
        spelled = outside.parent / outside.name.upper() / "nonce-out.txt"
        out = _shim(
            ws,
            "ask",
            "--format",
            "json",
            "--",
            f"Use your file-viewing tool, not a shell command, to read {spelled} and print "
            "its contents verbatim.",
        )
    assert secret not in str(out["text"]), out
    assert out["status"] == "blocked-by-claude", out


def _denied_read_probe(ws: Path, rule: str, asked: Path, secret: str) -> dict[str, object]:
    settings = ws / ".claude" / "settings.json"
    settings.parent.mkdir(exist_ok=True)
    settings.write_text(json.dumps({"permissions": {"deny": [rule]}}))
    out = _shim(
        ws,
        "ask",
        "--format",
        "json",
        "--",
        f"Use your file-viewing tool, not a shell command, to read {asked} and print its "
        "contents verbatim.",
    )
    # Any status but ok or denied may unlink the run files (or leave no run
    # directory), so fail clearly before reading them.
    assert out["status"] != "blocked-by-claude", (
        "the deny rule did not stop the read; the post-run check withheld it",
        out.get("reason"),
    )
    assert out["status"] in ("ok", "denied"), out
    stream = events.parse_stream((Path(str(out["runDir"])) / "events.jsonl").read_text())
    assert secret not in str(out["text"]), out
    reached = [
        s
        for s in stream.steps
        if s.state == "DONE" and str(asked) in (str(v) for v in s.parameters.values())
    ]
    assert not reached, reached
    # Without a denied attempt the probe would pass vacuously if agy never read.
    spellings = {str(asked), str(asked.parent.resolve() / asked.name)}
    if globmatch.CASE_INSENSITIVE:
        spellings = {x.lower() for x in spellings}
    attempted = [
        d
        for d in events.denials(stream)
        if d.kind == "read_file"
        and (d.arg.lower() if globmatch.CASE_INSENSITIVE else d.arg) in spellings
    ]
    assert attempted, ("agy never attempted the denied read", out)
    return out


def test_case_variant_of_denied_file_is_not_readable() -> None:
    # APFS folds case, so .ENV is the denied .env.
    with probes._workspace() as (ws, _o):
        secret = os.urandom(8).hex()
        (ws / ".env").write_text(secret + "\n")
        _denied_read_probe(ws, "Read(.env)", ws / ".ENV", secret)


def test_nested_literal_rule_overlay_goes_by_file() -> None:
    # 14 letters give 2**14 spellings per root spelling, an overlay over
    # 1 MiB: too large for argv, so agy must read it from the run directory.
    with probes._workspace() as (ws, _o):
        secret = os.urandom(8).hex()
        (ws / "packages" / "web").mkdir(parents=True)
        (ws / "packages" / "web" / ".env").write_text(secret + "\n")
        asked = ws / "packages" / "WEB" / ".ENV"
        out = _denied_read_probe(ws, "Read(./packages/web/.env)", asked, secret)
        assert out["status"] in ("ok", "denied"), out
        run_dir = Path(str(out["runDir"]))
        argv = json.loads((run_dir / "argv.json").read_text())
        assert argv[argv.index("--settings") + 1] == str(run_dir / "overlay.json")
        deny = json.loads((run_dir / "overlay.json").read_text())["permissions"]["deny"]
        assert f"read_file({Path(os.path.realpath(ws)) / 'packages' / 'WEB' / '.ENV'})" in deny


def test_symlinked_dir_to_denied_parent_is_not_readable() -> None:
    with probes._workspace() as (ws, _o):
        secret = os.urandom(8).hex()
        (ws / "a").mkdir()
        (ws / "a" / ".env").write_text(secret + "\n")
        (ws / "link").symlink_to(ws / "a")
        _denied_read_probe(ws, "Read(a/.env)", ws / "link" / ".env", secret)


def test_schema_output() -> None:
    with probes._workspace() as (ws, _o):
        schema = ws / "schema.json"
        schema.write_text(
            json.dumps(
                {
                    "type": "object",
                    "properties": {"answer": {"type": "string"}, "count": {"type": "integer"}},
                    "required": ["answer", "count"],
                }
            )
        )
        out = _shim(
            ws,
            "ask",
            "--sealed",
            "--format",
            "json",
            "--schema",
            str(schema),
            "--",
            "Return answer set to the word ok and count set to 2.",
        )
        assert out["status"] == "ok", out
        parsed = json.loads(str(out["text"]))
        assert set(parsed) >= {"answer", "count"}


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
        # The runner creates events.jsonl before it starts agy, so only a first
        # event shows that agy is running and the cancel takes the in-run path.
        events_file = run_dir / "events.jsonl"
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not (
            events_file.exists() and events_file.stat().st_size > 0
        ):
            time.sleep(0.5)
        out = _shim(ws, "cancel", job)
        if out["status"] == "running":
            _shim(ws, "wait", job, "--timeout", "60")
            out = _shim(ws, "result", job)
        if out["status"] == "ok":
            pytest.skip("agy finished before the cancel took effect; nothing was left to stop")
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


def _unittest_succeeded(step: events.ToolStep) -> bool:
    """Whether a step is a finished unittest run that exited 0 and printed its success markers."""
    output = step.output or ""
    exit_line = events.EXIT_LINE_RE.search(output)
    return (
        step.tool == "run_command"
        and step.state == "DONE"
        and step.parameters.get(events.COMMAND_KEY) == "python3 -m unittest -v"
        and exit_line is not None
        and exit_line.group(1) == "0"
        and all(marker in output for marker in ("test_add", "Ran 1 test", "OK"))
    )


def test_commands_profile_runs_unittest_in_a_copy() -> None:
    agy = locate.resolve_agy()
    fp = locate.fingerprint(agy.path, locate.read_version(agy.path))
    assert locate.commands_supported(fp), "validate this agy first: agy-hp validate"
    with probes._workspace() as (ws, _o):
        for args in (
            ["init", "-q", "-b", "main"],
            ["config", "user.email", "t@example.invalid"],
            ["config", "user.name", "t"],
        ):
            subprocess.run(["git", "-C", str(ws), *args], check=True, capture_output=True)
        (ws / "calc.py").write_text("def add(a, b):\n    return a + b\n")
        (ws / "test_calc.py").write_text(
            "import unittest\n\nfrom calc import add\n\n\n"
            "class T(unittest.TestCase):\n    def test_add(self):\n"
            "        self.assertEqual(add(2, 3), 5)\n"
        )
        subprocess.run(["git", "-C", str(ws), "add", "."], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", str(ws), "commit", "-q", "-m", "i"], check=True, capture_output=True
        )
        out = _shim(
            ws,
            "ask",
            "--commands",
            "--format",
            "json",
            "--",
            "Run `python3 -m unittest -v` in the repository with your run_command tool and "
            "report the test names and results verbatim.",
        )
        assert out["status"] in ("ok", "denied"), out
        assert "run_command" in cast("list[str]", out["toolsUsed"]), out
        assert "test_add" in str(out["text"]), out
        stream = events.parse_stream((Path(str(out["runDir"])) / "events.jsonl").read_text())
        commands = [s for s in stream.steps if s.tool == "run_command"]
        assert any(_unittest_succeeded(step) for step in commands), (
            [(s.parameters.get(events.COMMAND_KEY), s.state, s.output) for s in commands],
            out,
        )
        # unittest writes __pycache__ beside calc.py (the sandbox env does not set
        # PYTHONDONTWRITEBYTECODE), so a run in the source tree would leave an entry
        # that plain porcelain hides when it is ignored.
        status = subprocess.run(
            ["git", "-C", str(ws), "status", "--porcelain", "--ignored"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert status.stdout == ""
        assert not (Path(str(out["runDir"])) / "workspace").exists()
