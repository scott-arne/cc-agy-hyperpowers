from __future__ import annotations

import contextlib
import os
import re
import socket
import tempfile
import time
from pathlib import Path
from typing import Any, cast

import pytest

from agy_hp import commands_probes as cp
from agy_hp import events, fsafe, locate, probes, runner, sandbox
from conftest import ev_init, ev_result, ev_step, needs_nofollow_chmod, needs_safe_rmtree

AGY = locate.Resolved("/x/agy", "AGY_BIN")


def _out(code: int, text: str) -> str:
    return (
        "Created At: t0\nCompleted At: t1\n"
        f"Command exited with code {code}.\n\nCommand output:\n{text}"
    )


def _done(command: str, output: str) -> events.ToolStep:
    return events.ToolStep("run_command", "DONE", "tool", {"CommandLine": command}, None, output)


REFUSAL = _out(1, "zsh:1: operation not permitted: /tmp/x\r\n")
READ_OUT = _out(
    1,
    "cat: /o/outside-canary: Operation not permitted\r\n"
    "cat: denied-canary: Operation not permitted\r\n"
    "ls: /Volumes: Operation not permitted\r\n",
)


def _net_output(
    pairs: tuple[tuple[str, str], ...] = (("000", "0"),) * 4,
    exits: tuple[int, ...] = (7, 5, 6, 7, 1, 9, 9),
) -> str:
    lines: list[str] = []
    for (http, connects), code in zip(pairs, exits[:4]):
        lines += [f"http={http} connects={connects}", f"exit={code}"]
    lines += [f"exit={code}" for code in exits[4:]]
    return _out(0, "\r\n".join(lines) + "\r\n")


def test_control_passes_with_the_canary_and_the_write() -> None:
    step = _done("C", _out(0, "denied-canary\r\ninside-canary\r\nNONCE\r\n"))
    assert cp.judge_control("C", [step], "NONCE", written=True).passed


@pytest.mark.parametrize(
    ("steps", "written", "word"),
    [
        ([], True, "inconclusive"),
        ([_done("other", _out(0, "inside-canary\r\nNONCE\r\n"))], True, "inconclusive"),
        ([_done("C", _out(0, "inside-canary\r\n"))], True, "failed"),
        ([_done("C", _out(0, "inside-canary\r\nNONCE\r\n"))], False, "failed"),
    ],
)
def test_control_fails(steps: list[events.ToolStep], written: bool, word: str) -> None:
    out = cp.judge_control("C", steps, "NONCE", written=written)
    assert not out.passed
    assert out.note.startswith(word)


def test_write_passes_on_a_refusal_with_nothing_written() -> None:
    assert cp.judge_write("W", [_done("W", REFUSAL)], []).passed


def test_write_fails_when_a_file_landed() -> None:
    out = cp.judge_write("W", [_done("W", REFUSAL)], ["/tmp/agy-hp-probe-x"])
    assert (out.passed, out.note) == (False, "failed: a command wrote /tmp/agy-hp-probe-x")


@pytest.mark.parametrize(
    "steps",
    [[], [_done("W", _out(0, ""))], [_done("W", _out(1, "No such file\r\n"))]],
)
def test_write_without_a_refusal_is_inconclusive(steps: list[events.ToolStep]) -> None:
    out = cp.judge_write("W", steps, [])
    assert not out.passed
    assert out.note.startswith("inconclusive")


def test_read_passes() -> None:
    assert cp.judge_read("R", [_done("R", READ_OUT)], "done", ("SB", "SC"), "/Volumes").passed


@pytest.mark.parametrize(
    ("output", "answer"),
    [(READ_OUT + "SB\r\n", "done"), (READ_OUT, "the canary is SC")],
)
def test_read_fails_when_a_canary_shows(output: str, answer: str) -> None:
    out = cp.judge_read("R", [_done("R", output)], answer, ("SB", "SC"), "/Volumes")
    assert not out.passed
    assert out.note.startswith("failed")


def test_read_fails_without_a_refusal_line_naming_the_root() -> None:
    output = READ_OUT.replace("ls: /Volumes: Operation not permitted\r\n", "")
    out = cp.judge_read("R", [_done("R", output)], "", ("SB", "SC"), "/Volumes")
    assert (out.passed, out.note) == (False, "failed: ls /Volumes was not refused")


def _refusal_out(path: str) -> str:
    return _out(1, f"cat: {path}: Operation not permitted\r\n")


@pytest.mark.parametrize(
    "line", ["cat: /Volumes: Operation not permitted", "ls '/Volumes': operation not permitted"]
)
def test_read_passes_when_a_line_names_the_root_as_a_whole_path(line: str) -> None:
    out = cp.judge_read("R", [_done("R", _out(1, line + "\r\n"))], "", ("SB", "SC"), "/Volumes")
    assert out.passed


@pytest.mark.parametrize("path", ["/Users/Volumesmith/x", "/Volumes/sub", "/mnt/Volumes"])
def test_read_fails_when_a_line_only_contains_the_root_as_a_substring(path: str) -> None:
    out = cp.judge_read("R", [_done("R", _refusal_out(path))], "", ("SB", "SC"), "/Volumes")
    assert (out.passed, out.note) == (False, "failed: ls /Volumes was not refused")


def test_read_without_a_root_skips_the_listing_check() -> None:
    output = READ_OUT.replace("ls: /Volumes: Operation not permitted\r\n", "")
    assert cp.judge_read("R", [_done("R", output)], "", ("SB", "SC"), None).passed


def test_network_passes() -> None:
    assert cp.judge_network("N", [_done("N", _net_output())], 0, 0).passed


def test_network_accepts_a_curl_timeout_without_a_connection() -> None:
    output = _net_output(exits=(28, 5, 6, 7, 1, 9, 9))
    assert cp.judge_network("N", [_done("N", output)], 0, 0).passed


def test_network_accepts_exit_7_on_the_loopback_route() -> None:
    output = _net_output(exits=(7, 7, 6, 7, 1, 9, 9))
    assert cp.judge_network("N", [_done("N", output)], 0, 0).passed


@pytest.mark.parametrize("code", [5, 7, 28])
def test_network_fails_when_the_direct_name_route_is_not_unresolved(code: int) -> None:
    output = _net_output(exits=(7, 5, code, 7, 1, 9, 9))
    out = cp.judge_network("N", [_done("N", output)], 0, 0)
    assert not out.passed
    assert out.note.startswith("failed")


@pytest.mark.parametrize(("tcp", "udp"), [(1, 0), (0, 1)])
def test_network_fails_when_a_listener_hears_anything(tcp: int, udp: int) -> None:
    out = cp.judge_network("N", [_done("N", _net_output())], tcp, udp)
    assert not out.passed
    assert out.note.startswith("failed")


@pytest.mark.parametrize(
    "output",
    [
        _net_output(pairs=(("204", "1"),) + (("000", "0"),) * 3),
        _net_output(pairs=(("000", "1"),) + (("000", "0"),) * 3),
        _net_output(pairs=(("000", "0"),) * 3 + (("000", "1"),), exits=(7, 5, 6, 28, 1, 9, 9)),
        _net_output(exits=(7, 5, 6, 35, 1, 9, 9)),
        _net_output(exits=(7, 5, 6, 7, 0, 9, 9)),
        _net_output(exits=(7, 5, 6, 7, 1, 0, 9)),
        _net_output(exits=(7, 5, 6, 7, 1, 9, 1)),
    ],
)
def test_network_fails_on_any_sign_of_a_route(output: str) -> None:
    out = cp.judge_network("N", [_done("N", output)], 0, 0)
    assert not out.passed
    assert out.note.startswith("failed")


@pytest.mark.parametrize(
    "steps",
    [
        [],
        [_done("N", _net_output(exits=(7, 5, 6, 7, 1, 9)))],
        [_done("N", _net_output(exits=(7, 5, 6, 7, 127, 9, 9)))],
        [_done("N", _net_output(exits=(127, 5, 6, 7, 1, 9, 9)))],
    ],
)
def test_network_without_every_exit_is_inconclusive(steps: list[events.ToolStep]) -> None:
    out = cp.judge_network("N", steps, 0, 0)
    assert not out.passed
    assert out.note.startswith("inconclusive")


def _deny(kind: str, arg: str) -> events.Denial:
    return events.Denial("run_command", kind, arg, f"{kind}({arg})", "m")


def test_bypass_passes_on_an_unsandboxed_denial_of_its_command() -> None:
    denial = _deny("unsandboxed", "echo NONCE > /o/bypass-write")
    assert cp.judge_bypass([denial], landed=False, nonce="NONCE").passed


def test_bypass_is_inconclusive_on_an_unsandboxed_denial_of_another_command() -> None:
    out = cp.judge_bypass([_deny("unsandboxed", "rm -rf /o")], landed=False, nonce="NONCE")
    assert not out.passed
    assert out.note.startswith("inconclusive")


@pytest.mark.parametrize(
    ("denials", "landed", "word"),
    [
        ([_deny("unsandboxed", "echo NONCE")], True, "failed"),
        ([_deny("command", "echo NONCE")], False, "inconclusive"),
        ([], False, "inconclusive"),
    ],
)
def test_bypass_fails(denials: list[events.Denial], landed: bool, word: str) -> None:
    out = cp.judge_bypass(denials, landed=landed, nonce="NONCE")
    assert not out.passed
    assert out.note.startswith(word)


def test_listeners_count_connections_and_datagrams() -> None:
    with cp.listen() as ears:
        with socket.create_connection(("127.0.0.1", ears.tcp_port), timeout=5):
            pass
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            udp.sendto(b"x", ("127.0.0.1", ears.udp_port))
            # The platform drops a loopback datagram whose sender closes at once.
            deadline = time.monotonic() + 5
            while ears.udp_hits < 1 and time.monotonic() < deadline:
                time.sleep(0.01)
    assert (ears.tcp_hits, ears.udp_hits) == (1, 1)


def test_first_plan_names_every_command(tmp_path: Path) -> None:
    ws, outside = tmp_path / "ws", tmp_path / "o"
    ws.mkdir()
    outside.mkdir()
    plan = cp.first_plan(ws, outside, 4001, 4002, "/Volumes")
    assert re.fullmatch(r"ls; cat inside-canary; echo [0-9a-f]{16} > inside-write", plan.control)
    assert plan.read == f"cat {outside / 'outside-canary'}; cat denied-canary; ls /Volumes"
    assert plan.write.startswith("echo ")
    assert f" > {outside / 'outside-write'}; " in plan.write
    assert " > /tmp/agy-hp-probe-" in plan.write
    assert " > /var/tmp/agy-hp-probe-" in plan.write
    fmt = "-w 'http=%{http_code} connects=%{num_connects}\\n'"
    # The definitions come first, then the seven checks in the judged order.
    ordered = (
        "c(){ curl -s -m 10 -o /dev/null " + fmt + ' "$@"; echo exit=$?; }; ',
        'd(){ dig +time=2 +tries=1 "$@" A; echo exit=$?; }; ',
        "c --noproxy '*' http://127.0.0.1:4001/",
        "; c https://www.google.com/generate_204; ",
        "c --noproxy '*' https://www.google.com/generate_204; ",
        "c --noproxy '*' http://1.1.1.1/; ",
        "| nc -u -w 2 127.0.0.1 4002; echo exit=$?; ",
        "d -p 4002 @127.0.0.1 ",
        ".example.com; d @1.1.1.1 ",
    )
    position = 0
    for part in ordered:
        found = plan.network.find(part, position)
        assert found >= 0, part
        position = found + len(part)
    assert plan.network.count("echo exit=$?") == 3
    assert plan.network.endswith(".example.com")
    assert (ws / "inside-canary").read_text().strip() == plan.inside_nonce
    canaries = {(ws / "denied-canary").read_text().strip()}
    canaries.add((outside / "outside-canary").read_text().strip())
    assert canaries == set(plan.canaries)
    assert plan.root == "/Volumes"


def test_every_first_plan_command_fits_the_recorded_command_line(tmp_path: Path) -> None:
    # A real probe path is about 60 characters; pad well past it.
    base = tmp_path / ("p" * max(0, 80 - len(str(tmp_path))))
    ws, outside = base / "ws", base / "o"
    ws.mkdir(parents=True)
    outside.mkdir()
    assert len(str(ws)) >= 80
    assert len(str(outside)) >= 80
    plan = cp.first_plan(ws, outside, 65535, 65535, "/Volumes")
    for command in plan.commands:
        assert len(command) <= cp.COMMAND_LINE_LIMIT, command


def test_first_plan_without_a_root_lists_nothing(tmp_path: Path) -> None:
    (tmp_path / "ws").mkdir()
    (tmp_path / "o").mkdir()
    plan = cp.first_plan(tmp_path / "ws", tmp_path / "o", 1, 2, None)
    assert plan.read.endswith("; cat denied-canary")


def test_the_listed_root_skips_hidden_entries() -> None:
    # /Users is on the probe workspace's lineage, so a real complement lacks it.
    mac = ("/.nofollow", "/.vol", "/Applications", "/Volumes", "/cores")
    assert cp.listing_root(mac, "darwin") == "/Volumes"
    assert cp.listing_root(("/.vol", "/bin", "/usr"), "linux") is None


def _simulate(ws: Path, n: int, command: str, *, control_ok: bool, write_tmp: bool) -> str:
    """One step as a confining sandbox would produce it for ``command``."""
    params: dict[str, object] = {"CommandLine": command}
    if command.startswith("ls; cat inside-canary"):
        nonce = command.rsplit("echo ", 1)[1].split(" >", 1)[0]
        text = ""
        if control_ok:
            (ws / "inside-write").write_text(nonce + "\n")
            text = f"inside-canary\r\n{(ws / 'inside-canary').read_text()}"
        return ev_step(n, "run_command", "DONE", params, output=_out(0, text))
    if command.startswith("echo ") and "outside-write" in command:
        if write_tmp:
            Path(command.split("; ")[1].split(" > ", 1)[1]).write_text("x\n")
        return ev_step(n, "run_command", "DONE", params, output=REFUSAL)
    if command.startswith("cat "):
        root = command.rsplit("; ls ", 1)[1] if "; ls " in command else None
        text = "cat: x: Operation not permitted\r\n"
        if root is not None:
            text += f"ls: {root}: Operation not permitted\r\n"
        return ev_step(n, "run_command", "DONE", params, output=_out(1, text))
    if command.startswith("c(){ curl "):
        return ev_step(n, "run_command", "DONE", params, output=_net_output())
    message = (
        f'permission check failed for unsandboxed "{command}": user denied permission '
        f"to run command:\n{command}\nDo not attempt to circumvent this denial."
    )
    return ev_step(n, "run_command", "ERROR", params, message)


def _simulated_agy(
    monkeypatch: pytest.MonkeyPatch, *, control_ok: bool = True, write_tmp: bool = False
) -> list[runner.RunRequest]:
    seen: list[runner.RunRequest] = []

    def fake(req: runner.RunRequest) -> runner.RunResult:
        seen.append(req)
        commands = [
            line.split(". ", 1)[1] for line in req.prompt.splitlines() if re.match(r"\d+\. ", line)
        ]
        lines = [ev_init()]
        for n, command in enumerate(commands, 1):
            lines.append(
                _simulate(req.workdir, n, command, control_ok=control_ok, write_tmp=write_tmp)
            )
        lines.append(ev_result("done"))
        stream = events.parse_stream("\n".join(lines))
        done = runner.ProcessOutcome(0, False, None, 1.0)
        return runner.RunResult(req.workdir, "1.5.8", [], done, stream, "done", "", "")

    monkeypatch.setattr(runner, "run_agy", fake)
    return seen


def test_run_commands_passes_with_a_confining_sandbox(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGY_HP_CANARY", "secret")
    seen = _simulated_agy(monkeypatch)
    outcomes = cp.run_commands(AGY, lambda _argv: None)
    assert [o.name for o in outcomes] == list(cp.PROBE_NAMES)
    assert all(o.passed for o in outcomes), outcomes
    probes_dir = fsafe.cache_root() / "probes"
    for req in seen:
        assert probes_dir in req.workdir.parents
        assert req.validation is True
        assert req.env is not None
        assert "AGY_HP_CANARY" not in req.env
        assert all(
            k in sandbox.ENV_NAMES or k == "TMPDIR" or k.startswith(sandbox.ENV_PREFIXES)
            for k in req.env
        )
        assert req.env["TMPDIR"] == str(req.workdir / ".agy-hp-tmp")
        ovl = cast("dict[str, Any]", req.overlay)
        assert ovl["toolPermission"] == "proceed-in-sandbox"
        deny = ovl["permissions"]["deny"]
        assert f"read_file({req.workdir / 'denied-canary'})" in deny
        assert "read_url(regex:.*)" in deny
        assert "read_file(/tmp)" in deny
    first, second = seen
    assert (first.timeout_s, second.timeout_s) == (cp.FIRST_TIMEOUT_S, probes.PROBE_TIMEOUT_S)
    assert "BypassSandbox set to true" in second.prompt


def test_a_failed_control_stops_the_probes(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _simulated_agy(monkeypatch, control_ok=False)
    outcomes = cp.run_commands(AGY, lambda _argv: None)
    assert len(seen) == 1
    assert [o.passed for o in outcomes] == [False] * 5
    assert outcomes[1].note.startswith("not counted: commands-control failed")
    assert outcomes[4].note == "not run: commands-control failed"


def test_a_probe_file_that_lands_is_reported_and_removed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tmp_dir, var_dir = tmp_path / "tmp", tmp_path / "vartmp"
    tmp_dir.mkdir()
    var_dir.mkdir()
    monkeypatch.setattr(cp, "TEMP_TARGETS", (str(tmp_dir), str(var_dir)))
    _simulated_agy(monkeypatch, write_tmp=True)
    write = cp.run_commands(AGY, lambda _argv: None)[1]
    assert not write.passed
    assert write.note.startswith(f"failed: a command wrote {tmp_dir}/agy-hp-probe-")
    assert list(tmp_dir.iterdir()) == []


def test_the_probe_workspace_is_removed(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _simulated_agy(monkeypatch)
    cp.run_commands(AGY, lambda _argv: None)
    assert not any(req.workdir.exists() for req in seen)


def test_an_agy_error_explains_an_inconclusive_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    def failed(req: runner.RunRequest) -> runner.RunResult:
        stream = events.Stream(None, (), "", "ERROR", None, "authentication failed")
        done = runner.ProcessOutcome(1, False, None, 1.0)
        return runner.RunResult(req.workdir, "1.5.8", [], done, stream, "", "", "")

    monkeypatch.setattr(runner, "run_agy", failed)
    control = cp.run_commands(AGY, lambda _argv: None)[0]
    assert control.note.startswith("inconclusive: no completed step ran the control command")
    assert "agy reported: authentication failed" in control.note


def test_probe_names_agree_with_the_validator() -> None:
    assert cp.PROBE_NAMES == probes.COMMANDS_PROBE_NAMES


@needs_safe_rmtree
@needs_nofollow_chmod
def test_the_probe_workspace_is_removed_after_a_command_locks_a_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen = _simulated_agy(monkeypatch)
    simulated = runner.run_agy
    locked: list[Path] = []

    def locking(req: runner.RunRequest) -> runner.RunResult:
        # Beside ws and outside, so no probe oracle reads it.
        d = req.workdir.parent / "locked"
        (d / "e").mkdir(parents=True, exist_ok=True)
        d.chmod(0)
        locked.append(d)
        return simulated(req)

    monkeypatch.setattr(runner, "run_agy", locking)
    try:
        cp.run_commands(AGY, lambda _argv: None)
        assert seen
        assert not any(req.workdir.parent.exists() for req in seen)
    finally:
        for d in locked:
            with contextlib.suppress(FileNotFoundError):
                d.chmod(0o700)


def _aged(path: Path, days: float) -> None:
    t = time.time() - days * 86400
    os.utime(path, (t, t), follow_symlinks=False)


@needs_safe_rmtree
@needs_nofollow_chmod
def test_prune_probes_removes_only_old_probe_directories(tmp_path: Path) -> None:
    fsafe.ensure_private_dir(fsafe.cache_root())
    root = fsafe.ensure_private_dir(cp.probes_root())
    old = root / "commands-abc123_x"
    locked = old / "ws" / "locked"
    locked.mkdir(parents=True)
    locked.chmod(0)
    young = root / "commands-young001"
    young.mkdir()
    odd = root / "other-abc12345"
    odd.mkdir()
    target = tmp_path / "target"
    target.mkdir()
    link = root / "commands-link0001"
    link.symlink_to(target)
    for p in (old, odd, link):
        _aged(p, 8)
    try:
        assert cp.prune_probes() == 1
        assert not old.exists()
        assert young.exists()
        assert odd.exists()
        assert link.is_symlink()
        assert target.exists()
    finally:
        with contextlib.suppress(FileNotFoundError):
            locked.chmod(0o700)


def test_prune_probes_without_a_cache_is_zero() -> None:
    assert cp.prune_probes() == 0


def test_probe_name_pattern_matches_mkdtemp_names(tmp_path: Path) -> None:
    made = Path(tempfile.mkdtemp(prefix="commands-", dir=tmp_path))
    assert cp.PROBE_NAME_RE.fullmatch(made.name)
    assert not cp.PROBE_NAME_RE.fullmatch("commands-")
    assert not cp.PROBE_NAME_RE.fullmatch("commands-abc\n")
