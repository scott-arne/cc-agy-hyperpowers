from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from agy_hp import locate

if sys.version_info >= (3, 11):
    import tomllib

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "agy-hp"
COMMANDS = PLUGIN / "commands"
ALL_COMMANDS = ["setup", "ask", "review", "status", "result", "cancel"]
RUN_COMMANDS = ["ask", "review"]
JOB_COMMANDS = ["status", "result", "cancel"]


def _body(name: str) -> str:
    return (COMMANDS / f"{name}.md").read_text()


@pytest.mark.parametrize("name", ALL_COMMANDS)
def test_command_file_shape(name: str) -> None:
    text = _body(name)
    head, _, body = text.partition("\n---\n")
    assert head.startswith("---\n")
    assert "description:" in head
    assert "argument-hint:" in head or name == "setup"
    assert "allowed-tools" not in head, "Claude's own permission gate must decide each call"
    assert '"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp"' in body
    assert "dangerouslyDisableSandbox" in body
    assert "no `cd`" in body


def test_command_files_are_all_tested() -> None:
    assert sorted(p.stem for p in COMMANDS.glob("*.md")) == sorted(ALL_COMMANDS)


def test_setup_prints_both_entries() -> None:
    body = _body("setup")
    assert "Bash(<shimPath>:*)" in body
    assert "sandbox.excludedCommands" in body
    assert '"<shimPath> *"' in body
    assert "plugin update" in body


def test_setup_validates_the_binary_preflight_found() -> None:
    # Claude runs validate itself; inheriting its environment keeps AGY_BIN,
    # and comparing agyPath and source catches a different binary.
    body = _body("setup")
    assert '"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" validate' in body
    assert "run_in_background: true" in body
    assert "Do not set `AGY_BIN`" in body
    assert "`agyPath` or `source` differs from preflight's" in body
    assert "own terminal" not in body


def test_setup_recognises_the_not_validated_reason() -> None:
    # Step 1 keys on preflight's reason text, which points users at setup.
    body = _body("setup")
    assert f"the reason says `{locate.NOT_VALIDATED_MARKER}`" in body


def test_setup_retries_validate_once_after_a_self_update() -> None:
    # agy updates itself; an update during validation fails only fingerprint.
    body = _body("setup")
    assert "only probe whose `passed` is false is `fingerprint`" in body
    assert "at most two validate calls" in body


@pytest.mark.parametrize("name", [*RUN_COMMANDS, "result"])
def test_relay_keeps_the_footer(name: str) -> None:
    # The relay once dropped the footer when the command file did not name it.
    assert "[agy-hp]" in _body(name)


@pytest.mark.parametrize("name", RUN_COMMANDS)
@pytest.mark.parametrize(
    "flag", ["--background", "--input FILE", "--schema S", "--model M", "--effort E", "--timeout N"]
)
def test_run_commands_pass_companion_flags(name: str, flag: str) -> None:
    head, _, body = _body(name).partition("\n---\n")
    option = flag.split(maxsplit=1)[0]
    assert option in head, "argument-hint names every flag"
    assert flag in body


@pytest.mark.parametrize("name", RUN_COMMANDS)
def test_background_launch_points_at_the_job_commands(name: str) -> None:
    body = _body(name)
    assert "jobId" in body
    for command in JOB_COMMANDS:
        assert f"/agy-hp:{command}" in body


@pytest.mark.parametrize("name", JOB_COMMANDS)
def test_job_commands_call_their_subcommand(name: str) -> None:
    body = _body(name)
    assert f'"${{CLAUDE_PLUGIN_ROOT}}/bin/agy-hp" {name} ' in body
    # Job ids from earlier launches stand in when none is given.
    assert "earlier in this conversation" in body


def test_result_handles_running_and_long_answers() -> None:
    body = _body("result")
    assert "exits 7" in body
    assert "resultPath" in body
    assert "`text` is null" in body


def test_cancel_explains_a_job_still_terminating() -> None:
    body = _body("cancel")
    assert "exits 7" in body
    assert "the job was cancelled" in body


MANIFESTS = [
    PLUGIN / ".claude-plugin" / "plugin.json",
    ROOT / ".claude-plugin" / "marketplace.json",
]


@pytest.mark.parametrize("manifest", MANIFESTS)
def test_manifest_descriptions_list_every_command(manifest: Path) -> None:
    data = json.loads(manifest.read_text())
    entry = data if "plugins" not in data else data["plugins"][0]
    for name in ALL_COMMANDS:
        assert f"/agy-hp:{name}" in entry["description"]


@pytest.mark.parametrize("name", RUN_COMMANDS)
def test_run_commands_quote_values_and_read_leading_options_only(name: str) -> None:
    body = _body(name)
    # Values reach an unsandboxed shell, and a prompt that mentions a flag
    # must keep it as text.
    assert "Write each option value" in body
    assert "single-quoted shell argument" in body
    assert "Read options only from the start of the arguments" in body
    assert "even if it mentions an option" in body


@pytest.mark.parametrize("name", JOB_COMMANDS)
def test_job_commands_quote_the_job_id(name: str) -> None:
    assert f"{name} '<job-id>'" in _body(name)


def test_result_reads_long_answers_with_the_read_tool() -> None:
    body = _body("result")
    assert "with the Read tool, not another Bash call" in body
    assert "without the line numbers" in body


def test_review_lists_staged() -> None:
    head, _, body = _body("review").partition("\n---\n")
    assert "--staged]" in head
    assert "`--staged`" in body
    assert "no staged changes to review" in body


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


TRIGGERS = ["change-done", "commit", "stuck", "design", "ui"]


def test_setup_reads_asks_and_writes_triggers_in_order() -> None:
    body = _body("setup")
    preflight = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" preflight')
    plan = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" settings\n')
    apply = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" settings --apply <planId>')
    validate = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" validate')
    read = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" config\n')
    mode = body.index("single-select", read)
    ask = body.index("multi-select")
    write = body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" config --triggers')
    assert preflight < plan < apply < validate < read < mode < ask < write
    assert "--triggers none" in body
    assert "Make only the Bash calls below" in body
    for name in TRIGGERS:
        assert f"`{name}`" in body
    assert "remove it" in body
    assert "a new session, `/clear`, a resume or a compaction" in body
    assert "Do not edit any settings file yourself" in body


def test_setup_asks_for_triggers_in_two_questions_of_at_most_four_options() -> None:
    body = _body("setup")
    step7 = body[body.index("\n7. ") : body.index("\n8. ")]
    assert "two multi-select questions" in step7
    code = step7.index("Code changes")
    design = step7.index("Designs and UI")
    names = [step7.index(f"- `{name}`:") for name in TRIGGERS]
    # change-done, commit and stuck under the first question; design and ui under the second.
    assert code < names[0] < names[1] < names[2] < design < names[3] < names[4]
    assert "dismisses" in step7


def test_setup_offers_the_settings_update() -> None:
    body = _body("setup")
    for word in (
        "`Update settings`",
        "`Leave settings`",
        "`changes`",
        "`unchanged`",
        "`reformats`",
        "`written`",
        "`planId`",
    ):
        assert word in body
    assert "the settings changed since the plan was shown" in body
    assert "once more" in body
    assert "restart Claude Code" in body
    closing = body.rstrip().rsplit("\n\n", 1)[-1]
    assert "Do not edit any settings file yourself" in closing
    assert "agy-hp settings --apply" in closing


def _settings_step() -> str:
    body = _body("setup")
    return body[
        body.index('"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" settings\n') : body.index(
            '"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" validate'
        )
    ]


def _bullet(step: str, prefix: str) -> str:
    matches = [line.strip() for line in step.splitlines() if line.strip().startswith(prefix)]
    assert len(matches) == 1, f"expected one line starting with {prefix!r}, found {len(matches)}"
    return matches[0]


def test_setup_guards_the_settings_apply() -> None:
    step2 = _settings_step()
    # No question when nothing changes; the question comes before any apply. The
    # empty-changes case applies only to an ok plan, since an error plan also has
    # empty `changes`.
    assert step2.index("If `status` is `ok` and `changes` is empty") < step2.index("single-select")
    assert step2.index("single-select") < step2.index("On `Update settings`, run")
    assert step2.index("On `Update settings`, run") < step2.index("settings --apply <planId>")
    assert "A dismissed question counts as `Leave settings`" in step2
    # One retry, only with a new plan id; every other failure ends the settings step.
    assert "and `planId` is not null" in step2
    assert "ask once more" in step2
    # A failed apply can leave some files written; report them before re-planning.
    retry = step2[
        step2.index("the settings changed since the plan was shown") : step2.index("ask once more")
    ]
    assert "Report the files in `written`" in retry
    assert retry.index("Report the files in `written`") < retry.index("show the new plan")
    assert "asks nothing more about settings and runs no further `--apply`" in step2


def test_setup_settings_step_bounds_questions_and_retries() -> None:
    step2 = _settings_step()
    assert "ask no question" in _bullet(step2, "- If `status` is `error`")
    assert "ask no question" in _bullet(step2, "- If `status` is `ok` and `changes` is empty")
    retry = _bullet(step2, "- If this was the first `--apply` call")
    assert "and `planId` is not null" in retry
    assert (
        "If the new `changes` is empty, tell the user the entries are current and ask no question"
        in retry
    )
    assert step2.count("ask once more") == 1
    stop = _bullet(step2, "- On a null `planId`")
    assert "a second settings-changed failure" in stop
    assert "runs no further `--apply`" in stop


@pytest.mark.parametrize("manifest", MANIFESTS)
def test_manifest_descriptions_mention_the_triggers(manifest: Path) -> None:
    data = json.loads(manifest.read_text())
    entry = data if "plugins" not in data else data["plugins"][0]
    assert "triggers" in entry["description"]
    assert "off until chosen in /agy-hp:setup" in entry["description"]


def test_ask_passes_commands_as_the_commands_profile() -> None:
    head, _, body = _body("ask").partition("\n---\n")
    description = next(line for line in head.splitlines() if line.startswith("description:"))
    hint = next(line for line in head.splitlines() if line.startswith("argument-hint:"))
    assert "--commands" in description
    assert "--commands" in hint
    assert "`--commands`" in body
    assert "`--profile commands`" in body


def test_setup_offers_ad_hoc_use_only() -> None:
    body = _body("setup")
    assert "`Ad hoc only`" in body
    assert "`Automatic triggers`" in body
    assert "If they choose `Ad hoc only`, skip step 7 and write `--triggers none`" in body


def test_setup_offers_to_keep_the_previous_triggers_first() -> None:
    body = _body("setup")
    step6 = body[body.index("\n6. ") : body.index("\n7. ")]
    keep = step6.index("- `Keep previous trigger settings (Recommended)`:")
    assert keep < step6.index("- `Ad hoc only`:") < step6.index("- `Automatic triggers`:")
    # An unreadable config reports every trigger off, so it has nothing to keep.
    condition = "Only when step 5's `status` was `ok` and at least one trigger is on"
    assert condition in step6
    assert step6.index(condition) < keep
    # Keeping must not rewrite the file.
    assert "If they choose `Keep previous trigger settings`, skip steps 7 and 8" in step6


def test_setup_names_the_renumbered_steps() -> None:
    assert "Steps 3 and 4 run only when step 1 calls for them" in _body("setup")


def test_setup_reports_the_commands_key() -> None:
    body = _body("setup")
    assert "`commands`" in body
    assert "commands profile" in body


def _pyproject_description() -> str:
    text = (ROOT / "pyproject.toml").read_text()
    if sys.version_info >= (3, 11):
        return str(tomllib.loads(text)["project"]["description"])
    # tomllib arrived in 3.11. A TOML basic string without escapes is
    # also a JSON string, which holds for this one-line description.
    line = next(line for line in text.splitlines() if line.startswith("description = "))
    return str(json.loads(line.split(" = ", 1)[1]))


def _descriptions() -> dict[str, str]:
    plugin = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text())
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    return {
        "plugin.json": plugin["description"],
        "marketplace plugin entry": market["plugins"][0]["description"],
        "marketplace metadata": market["metadata"]["description"],
        "pyproject.toml": _pyproject_description(),
    }


def test_descriptions_say_read_only_by_default() -> None:
    found = _descriptions()
    for name in ("plugin.json", "marketplace plugin entry"):
        assert "/agy-hp:ask --commands" in found[name], name
    for name, text in found.items():
        assert "read-only by default" in text, name
        assert not text.startswith("Read-only"), name


def test_ask_description_says_read_only_by_default() -> None:
    head, _, _ = _body("ask").partition("\n---\n")
    description = next(line for line in head.splitlines() if line.startswith("description:"))
    assert "read-only by default" in description
    assert "read-only question" not in description
