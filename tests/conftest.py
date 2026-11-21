"""Shared fixtures: a fake agy binary, stream-json builders and an isolated HOME."""

from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import tempfile
from typing import TYPE_CHECKING, Optional

import pytest

if TYPE_CHECKING:
    from pathlib import Path

# fsafe.remove_tree returns False without touching anything on such platforms,
# so a test that expects a removal skips there.
needs_safe_rmtree = pytest.mark.skipif(
    not shutil.rmtree.avoids_symlink_attacks,
    reason="remove_tree removes nothing where rmtree is open to symlink attacks",
)


def _nofollow_chmod_works() -> bool:
    # Where fchmodat cannot honour AT_SYMLINK_NOFOLLOW (glibc before 2.32),
    # CPython raises ValueError for every chmod with dir_fd and
    # follow_symlinks=False, so remove_tree cannot unlock a locked tree.
    with tempfile.TemporaryDirectory() as d:
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.mkdir("x", dir_fd=fd)
            os.chmod("x", 0o700, dir_fd=fd, follow_symlinks=False)
        except (OSError, ValueError, NotImplementedError):
            return False
        finally:
            os.close(fd)
    return True


# For tests that expect remove_tree to unlock a directory a command locked.
needs_nofollow_chmod = pytest.mark.skipif(
    not _nofollow_chmod_works(),
    reason="nofollow chmod with dir_fd is unsupported here (glibc before 2.32)",
)

DENY_MESSAGE = (
    'permission check failed for {kind} "{arg}": Permission denied for '
    "{kind}({arg}). Matches user-configured deny rule."
)
AUTO_DENY_MESSAGE = (
    'a tool required the "{kind}" permission that headless mode cannot '
    "prompt for, so it was auto-denied"
)


def ev_init(tools: tuple[str, ...] = ("run_command", "search_web")) -> str:
    """Return an agy ``init`` event line."""
    return json.dumps(
        {
            "event": "init",
            "conversation_id": "c1",
            "init": {"cwd": "/w", "tools": list(tools), "permission_mode": "request-review"},
        }
    )


def ev_step(  # noqa: PLR0913, PLR0917 - mirrors agy's step fields
    index: int,
    tool: str,
    state: str,
    parameters: Optional[dict[str, object]] = None,
    error: Optional[str] = None,
    output: Optional[str] = None,
) -> str:
    """Return an agy ``step_update`` event line for a tool step."""
    info: dict[str, object] = {"name": tool, "parameters": parameters or {}}
    if error is not None:
        info["error"] = {"type": "TOOL_ERROR", "message": error}
    if output is not None:
        info["output"] = output
    return json.dumps(
        {
            "event": "step_update",
            "step_update": {
                "conversation_id": "c1",
                "step_index": index,
                "state": state,
                "step_type": "tool",
                "tool_name": tool,
                "tool_info": info,
            },
        }
    )


def ev_result(
    response: str, status: str = "SUCCESS", structured: object = None, error: object = None
) -> str:
    """Return an agy ``result`` event line, with ``structured_output`` and ``error`` when given."""
    body: dict[str, object] = {"conversation_id": "c1", "status": status, "response": response}
    if structured is not None:
        body["structured_output"] = structured
    if error is not None:
        body["error"] = error
    return json.dumps({"event": "result", "result": body})


FAKE_AGY = '''#!{python}
"""Fake agy for unit tests. FAKE_AGY_MODE picks the behaviour.

Prompt runs print stream-json events, as agy does with
--output-format stream-json.
"""
import json, os, subprocess, sys, time

DENY = ('permission check failed for command "cat /w/f": Permission denied for '
        'command(cat /w/f). Matches user-configured deny rule.')
AUTO_DENY = ('a tool required the "command" permission that headless mode cannot prompt '
             'for, so it was auto-denied')


def emit(event, body):
    print(json.dumps({{"event": event, event: body}}), flush=True)


def step(index, tool, state, parameters, error=None):
    info = {{"name": tool, "parameters": parameters}}
    if error is not None:
        info["error"] = {{"type": "TOOL_ERROR", "message": error}}
    emit("step_update", {{"conversation_id": "c1", "step_index": index, "state": state,
                          "step_type": "tool", "tool_name": tool, "tool_info": info}})


def result(response):
    body = {{"conversation_id": "c1", "status": "SUCCESS", "response": response}}
    if os.environ.get("FAKE_AGY_STRUCTURED"):
        body["structured_output"] = json.loads(os.environ["FAKE_AGY_STRUCTURED"])
    emit("result", body)


args = sys.argv[1:]
if args[:1] == ["--version"]:
    if os.environ.get("FAKE_AGY_MARK"):
        open(os.environ["FAKE_AGY_MARK"], "w").close()
    time.sleep(float(os.environ.get("FAKE_AGY_VERSION_SLEEP", "0")))
    print(os.environ.get("FAKE_AGY_VERSION", "1.5.8"))
    sys.exit(int(os.environ.get("FAKE_AGY_VERSION_RC", "0")))
if args[:1] == ["models"]:
    if os.environ.get("FAKE_AGY_MODELS") == "fail":
        print("Error: timed out waiting for available models", file=sys.stderr)
        sys.exit(1)
    print("Fetching available models...")
    print("gemini-x\\tGemini X (High)")
    sys.exit(0)
record = os.environ.get("FAKE_AGY_RECORD")
if record:
    # Like agy, --settings takes inline JSON or a file path; the file is read
    # now, at launch, as agy reads it.
    settings = None
    if "--settings" in args:
        value = args[args.index("--settings") + 1]
        if value.lstrip().startswith("{{"):
            settings = json.loads(value)
        else:
            with open(value) as fh:
                settings = json.load(fh)
    with open(record, "w") as fh:
        json.dump({{"argv": args, "cwd": os.getcwd(), "settings": settings,
                    "env": sorted(os.environ), "tmpdir": os.environ.get("TMPDIR")}}, fh)
mode = os.environ.get("FAKE_AGY_MODE", "ok")
pidfile = os.environ.get("FAKE_AGY_PIDFILE")
if mode in ("ok", "denied", "autodeny", "toolerror", "tools", "noise", "noresult",
            "json", "badjson", "deep", "custom", "slow"):
    tools = os.environ.get("FAKE_AGY_TOOLS", "run_command,search_web").split(",")
    emit("init", {{"cwd": os.getcwd(), "tools": tools, "permission_mode": "request-review"}})
if mode == "ok":
    result("fake answer")
elif mode == "denied":
    step(1, "run_command", "ERROR", {{"CommandLine": "cat /w/f"}}, DENY)
    result("fake answer")
elif mode == "autodeny":
    step(1, "run_command", "ERROR", {{"CommandLine": "cat /w/f"}}, AUTO_DENY)
    result("fake answer")
elif mode == "toolerror":
    step(1, "manage_task", "ERROR", {{"Action": "status", "TaskId": "none"}},
         'invalid task ID format: "none"')
    result("fake answer")
elif mode == "tools":
    step(1, "search_web", "ACTIVE", {{"query": "q"}})
    step(1, "search_web", "DONE", {{"query": "q"}})
    step(2, "read_file", "DONE", {{"Path": os.environ.get("FAKE_AGY_READ", "/w/f")}})
    result("fake answer")
elif mode == "noise":
    print("Loaded cached credentials.")
    result("fake answer")
    print("[]")
elif mode == "noresult":
    pass
elif mode == "auth":
    print("Error: authentication required. Run 'agy' to log in.", file=sys.stderr)
    sys.exit(1)
elif mode == "autherr":
    # agy 1.5.12 when its token refresh cannot reach Google: no init event,
    # an ERROR result carrying the cause, and two stderr lines.
    print("Error: authentication required. Run 'agy' to log in.", file=sys.stderr)
    print("error: authentication failed or timed out", file=sys.stderr)
    emit("result", {{"conversation_id": "", "status": "ERROR", "response": "",
                     "error": "authentication failed or timed out"}})
    sys.exit(1)
elif mode == "empty":
    pass
elif mode == "json":
    result(json.dumps({{"answer": "ok", "count": 2}}))
elif mode == "badjson":
    result("not json")
elif mode == "custom":
    result(os.environ["FAKE_AGY_RESPONSE"])
elif mode == "slow":
    time.sleep(float(os.environ.get("FAKE_AGY_SLEEP", "2")))
    result("fake answer")
elif mode == "deep":
    # Written by hand: json.dumps itself would recurse too deeply.
    depth = 10000000
    print('{{"event": "step_update", "step_update": {{"step_index": 1, "state": "DONE", '
          '"tool_name": "read_file", "tool_info": {{"parameters": {{"Path": "/w/f", "n": '
          + "[" * depth + "]" * depth + "}}}}}}}}", flush=True)
    result("fake answer")
elif mode == "fail":
    print("boom", file=sys.stderr)
    sys.exit(7)
elif mode in ("hang", "child-group", "child-setsid"):
    pids = [os.getpid()]
    if mode == "child-group":
        pids.append(subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1000)"]).pid)
    if mode == "child-setsid":
        pids.append(subprocess.Popen(
            [sys.executable, "-c", "import os, time; os.setsid(); time.sleep(1000)"]).pid)
    if pidfile:
        with open(pidfile + ".tmp", "w") as fh:
            fh.write(" ".join(str(p) for p in pids))
        os.replace(pidfile + ".tmp", pidfile)
    time.sleep(1000)
'''


def write_fake_agy(path: Path) -> Path:
    """Write the fake agy script to ``path`` and make it executable."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(FAKE_AGY.format(python=sys.executable))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.fixture(autouse=True)
def isolated_home(
    request: pytest.FixtureRequest,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Point HOME at an empty directory and drop XDG_CONFIG_HOME for every non-live test.

    Live tests keep the real HOME because agy finds its credentials there.
    """
    if request.node.get_closest_marker("live"):
        return
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    # A developer's own XDG_CONFIG_HOME would point config writes at their real file.
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)


@pytest.fixture
def fake_agy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Install the fake agy and point AGY_BIN at it."""
    path = write_fake_agy(tmp_path / "bin" / "agy")
    monkeypatch.setenv("AGY_BIN", str(path))
    monkeypatch.setenv("FAKE_AGY_RECORD", str(tmp_path / "record.json"))
    return path
