"""The result contract shared by slash commands and hyperpowers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from collections.abc import Sequence

STATUS_EXIT: dict[str, int] = {
    "ok": 0,
    "denied": 0,
    "usage-error": 2,
    "not-installed": 3,
    "not-ready": 3,
    "timeout": 4,
    "error": 5,
    "blocked-by-claude": 6,
    "running": 7,
}
SIGNAL_EXIT: dict[int, int] = {2: 130, 15: 143}
TEXT_INLINE_MAX = 8 * 1024
# Every key of the --format json object (spec "Output").
CONTRACT_KEYS: frozenset[str] = frozenset(
    {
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
)


@dataclass
class Result:
    """One command's outcome; every field maps to a contract key."""

    status: str
    reason: Optional[str] = None
    profile: Optional[str] = None
    model: Optional[str] = None
    agy_path: Optional[str] = None
    agy_version: Optional[str] = None
    denials: list[dict[str, str]] = field(default_factory=list)
    tools_used: list[str] = field(default_factory=list)
    restricted: list[dict[str, str]] = field(default_factory=list)
    run_dir: Optional[str] = None
    result_path: Optional[str] = None
    text: Optional[str] = None
    signal_received: Optional[int] = None

    @property
    def exit_code(self) -> int:
        """Process exit code for this status.

        :returns: The exit code.
        """
        if self.status == "interrupted":
            return SIGNAL_EXIT.get(self.signal_received or 2, 130)
        return STATUS_EXIT[self.status]


def to_json(result: Result) -> dict[str, object]:
    """Render ``result`` with every contract key present.

    :param result: The result.
    :returns: The JSON object.
    """
    return {
        "status": result.status,
        "exitCode": result.exit_code,
        "reason": result.reason,
        "profile": result.profile,
        "model": result.model,
        "agyPath": result.agy_path,
        "agyVersion": result.agy_version,
        "denials": result.denials,
        "toolsUsed": result.tools_used,
        "restricted": result.restricted,
        "runDir": result.run_dir,
        "resultPath": result.result_path,
        "text": result.text,
    }


def inline_text(text: Optional[str]) -> Optional[str]:
    """Return ``text`` when it is at most 8 KiB of UTF-8, else ``None``.

    :param text: The final answer.
    :returns: Text to inline, or ``None`` (read ``resultPath`` instead).
    """
    if text is None or len(text.encode("utf-8")) > TEXT_INLINE_MAX:
        return None
    return text


def wants_json(argv: Sequence[str]) -> bool:
    """Detect ``--format json`` before full parsing, ignoring prompt text after ``--``.

    :param argv: Arguments after the program name.
    :returns: ``True`` when JSON output was requested.
    """
    for i, arg in enumerate(argv):
        if arg == "--":
            return False
        if arg == "--format=json":
            return True
        if arg == "--format" and i + 1 < len(argv) and argv[i + 1] == "json":
            return True
    return False


def option_given(argv: Sequence[str], option: str) -> bool:
    """Report whether ``option`` appears as a whole argument before any ``--``.

    :param argv: Arguments after the program name.
    :param option: The option, for example ``--background``.
    :returns: ``True`` when it is present.
    """
    for arg in argv:
        if arg == "--":
            return False
        if arg == option:
            return True
    return False
