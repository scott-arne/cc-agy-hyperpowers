"""Instruction text the SessionStart hook adds for the enabled triggers.

Only enabled triggers appear, and nothing is produced when every trigger is
off, so a default install adds nothing to a session.
"""

from __future__ import annotations

import json
import shlex
from typing import TYPE_CHECKING, Optional

from agy_hp.config import TRIGGERS

if TYPE_CHECKING:
    from collections.abc import Mapping

# The stuck diagnosis runs as a background job. Its agy phase ends within
# STUCK_TIMEOUT_S plus the wrapper's 30 s watchdog grace, leaving 60 s of two
# waits for the worker's preparation and result publication; each wait stays
# within the 600 s Bash cap (spec 2026-11-18 "The stuck diagnosis runs as a
# background job").
STUCK_TIMEOUT_S = 990
WAIT_TIMEOUT_S = 540

# The ui trigger passes this as one single-quoted --focus argument, so it must
# hold no single quote.
UI_FOCUS = (
    "user interface: accessibility (labels, keyboard use, focus order, contrast), loading, "
    "empty and error states, layout and responsiveness, consistency with nearby components, "
    "and interaction edge cases"
)

# "{shim}" is replaced with the quoted shim path. str.replace is used rather
# than str.format so a literal brace added to the text later cannot break it.
_COMMON_LINES: tuple[str, ...] = (
    (
        "agy-hp triggers: the user turned the agy-hp triggers below on in the agy-hp config, "
        "usually through /agy-hp:setup. agy (Antigravity) runs read-only, except with the "
        "commands profile, where it runs commands in a sandboxed copy of the repository."
    ),
    "",
    "Rules for every trigger below:",
    (
        "- Make each shim call as one Bash call to {shim}, with dangerouslyDisableSandbox: true, "
        "no cd, no environment prefix, no chaining, and a Bash tool timeout of 600000 ms."
    ),
    (
        "- agy's findings are advice. Check each one against the code or the draft before acting "
        "on it. Afterwards, tell the user in a line or two which findings you acted on and which "
        "you rejected, and why."
    ),
    (
        "- When a call fails (any status other than ok, denied or started), mention it to the "
        "user once, do not retry, and leave that trigger off for the rest of the session. Two "
        "exceptions: a review with status usage-error because the change is too large (its "
        "reason mentions the prompt cap or the 100 KiB limit) skips only that moment; tell the "
        "user the change was too large for an agy review and keep the trigger on. And the first "
        "wait of a stuck diagnosis that reports running is not a failure; the stuck procedure "
        "says what follows."
    ),
    (
        "- When the user says to skip agy, skip it for that moment; when they say to stop using "
        "agy, stop for the rest of the session."
    ),
    "- Never run a trigger twice on unchanged code or an unchanged draft.",
    (
        "- The three rules above depend on what happened earlier in the session, which a "
        "compaction summary can drop. When it is unclear whether the user stopped agy, a trigger "
        "failed, or a review already covered the current code, skip the run."
    ),
    (
        "- When a result's text is null, read the answer from the file named by resultPath with "
        "the Read tool."
    ),
)
COMMON = "\n".join(_COMMON_LINES)

_QUOTING = (
    "The prompt is one single-quoted shell argument, with each ' inside it written as '\\''. "
    "Do not write a prompt file."
)

PROCEDURES: dict[str, str] = {
    "change-done": (
        "Trigger change-done: when you have written a non-trivial code change, before reporting "
        "it as done. A change is non-trivial when it changes behaviour; documentation-only, "
        "comment-only, formatting-only and mechanical edits of a few lines do not count. As soon "
        "as the code is written, start `{shim} review --background --schema builtin:review`, "
        "adding `--base <commit before the work started>` when the work is already committed. "
        "Run the final checks and tests while it runs, then "
        f"`{{shim}} wait --timeout {WAIT_TIMEOUT_S} <jobId>` "
        "and `{shim} result <jobId>`. If wait reports the job still running, run "
        "`{shim} cancel <jobId>` and treat the review as a failed call. Check the findings, fix "
        "the ones that hold, rerun the affected checks, and include agy's outcome in your report."
    ),
    "commit": (
        "Trigger commit: before each commit you make, stage the final content first (git add), "
        "then run `{shim} review --staged --schema builtin:review` in the foreground, then "
        "commit that index with a plain git commit (no -a, no pathspec). Any change to the index "
        "after the review, including a fix for one of its findings, means staging again and "
        "reviewing again before committing. For git commit --amend, the review covers only the "
        "newly staged changes. Skip the review when a change-done or ui review already covered "
        "exactly the staged changes and nothing changed since. If a high-severity finding holds "
        "up, fix it or ask the user before committing; mention the others."
    ),
    "stuck": (
        "Trigger stuck: after two failed attempts to fix the same bug (a fix was applied and the "
        "failure remains), compose a prompt holding the symptom, the exact error, each attempt "
        "and why it failed, and the relevant file paths, and asking for a diagnosis rather than "
        f"a patch. Start `{{shim}} ask --profile commands --background --timeout "
        f"{STUCK_TIMEOUT_S} -- '<prompt>'` (the commands profile: agy works in a sandboxed "
        "copy of the repository and can run its tests there). Keep investigating while it "
        f"runs, then run `{{shim}} wait --timeout {WAIT_TIMEOUT_S} <jobId>`. The first wait "
        "reporting status running is not a failed call: wait once more the same way. If the "
        "second wait also reports running, run `{shim} cancel <jobId>` and treat it as a failed "
        "call. Otherwise run `{shim} result <jobId>` and treat the answer as a hypothesis to "
        "test. " + _QUOTING
    ),
    "design": (
        "Trigger design: before presenting a design, plan or comparison of approaches that has "
        "real alternatives, compose a prompt holding the draft and asking for its weaknesses, "
        "missed alternatives and risks. Run `{shim} ask --sealed -- '<prompt>'` in the "
        "foreground. Fold in the points that hold up and tell the user which came from agy. "
        + _QUOTING
    ),
    # Overlap with design and change-done is resolved in this paragraph, so a
    # UI plan or UI change gets one agy run whichever triggers are on.
    "ui": (
        "Trigger ui: at two moments. Before presenting a plan for a user interface (a layout, "
        "screen flow or mockup) that has real alternatives, compose a prompt holding the draft "
        "and asking for usability problems, missing loading, empty and error states, "
        "accessibility gaps, missed layout alternatives and risks. Run "
        "`{shim} ask --sealed -- '<prompt>'` in the foreground. Fold in the points that hold up "
        "and tell the user which came from agy. When the design trigger is also on, make this "
        "one call cover the design trigger's questions too, rather than making two calls. "
        "After you write a UI code change, one that changes how a web page or app, desktop "
        "window, notebook widget or terminal UI looks or behaves, including style and layout "
        "edits but not edits to wording alone, review it before reporting it as done. As soon "
        "as the code is written, start "
        f"`{{shim}} review --background --schema builtin:review --focus '{UI_FOCUS}'`, adding "
        "`--base <commit before the work started>` when the work is already committed. Run the "
        "final checks and tests while it runs, then "
        f"`{{shim}} wait --timeout {WAIT_TIMEOUT_S} <jobId>` "
        "and `{shim} result <jobId>`. If wait reports the job still running, run "
        "`{shim} cancel <jobId>` and treat the review as a failed call. Check the findings, fix "
        "the ones that hold, rerun the affected checks, and include agy's outcome in your report. "
        "When the change-done trigger is also on, this review replaces its review for that "
        "change, so the change gets one review, not two. " + _QUOTING
    ),
}


def build_context(triggers: Mapping[str, bool], shim: str) -> Optional[str]:
    """Build the session text for the enabled triggers.

    :param triggers: Trigger settings from :func:`agy_hp.config.read_triggers`.
    :param shim: Absolute path of the shim; it is written literally so each
        call matches the user's ``Bash(<shimPath>:*)`` permission entry.
    :returns: The common rules followed by one paragraph per enabled trigger
        in :data:`agy_hp.config.TRIGGERS` order, or ``None`` when none is on.
    """
    enabled = [name for name in TRIGGERS if triggers.get(name)]
    if not enabled:
        return None
    # shlex.quote leaves an ordinary path unchanged and quotes one with a space.
    quoted = shlex.quote(shim)
    parts = [COMMON, *(PROCEDURES[name] for name in enabled)]
    return "\n\n".join(part.replace("{shim}", quoted) for part in parts)


def hook_output(text: str) -> str:
    """Wrap ``text`` in the SessionStart hook output object.

    :param text: Instruction text from :func:`build_context`.
    :returns: One JSON object, without a trailing newline.
    """
    return json.dumps(
        {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}
    )
