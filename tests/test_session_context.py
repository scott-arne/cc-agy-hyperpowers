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


def test_an_oversized_review_skips_only_that_moment() -> None:
    text = session_context.build_context({**ALL_OFF, "change-done": True}, "/x/agy-hp")
    assert text is not None
    assert "leave that trigger off for the rest of the session" in text
    assert (
        "a review with status usage-error because the change is too large (its reason mentions "
        "the prompt cap or the 100 KiB limit) skips only that moment"
    ) in text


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
