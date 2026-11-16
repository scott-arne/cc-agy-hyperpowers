from __future__ import annotations

from pathlib import Path

import pytest

COMMANDS = Path(__file__).resolve().parents[1] / "plugins" / "agy-hp" / "commands"


@pytest.mark.parametrize("name", ["setup", "ask", "review"])
def test_command_file_shape(name: str) -> None:
    text = (COMMANDS / f"{name}.md").read_text()
    head, _, body = text.partition("\n---\n")
    assert head.startswith("---\n")
    assert "description:" in head
    assert "allowed-tools" not in head, "Claude's own permission gate must decide each call"
    assert '"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp"' in body
    assert "dangerouslyDisableSandbox" in body
    assert "no `cd`" in body


def test_setup_prints_both_entries() -> None:
    body = (COMMANDS / "setup.md").read_text()
    assert "Bash(<shimPath>:*)" in body
    assert "sandbox.excludedCommands" in body
    assert '"<shimPath> *"' in body
    assert "plugin update" in body


@pytest.mark.parametrize("name", ["ask", "review"])
def test_relay_keeps_the_footer(name: str) -> None:
    # The relay once dropped the footer when the command file did not name it.
    body = (COMMANDS / f"{name}.md").read_text()
    assert "[agy-hp]" in body
