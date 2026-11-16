# `review --input` embeds context files

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md (decision 7)
- Recorded: 2026-11-16; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-16-agy-hp-companion.md removed at finish

## Decision

**`review --input` embeds context files.** Chosen: `review` gains the
repeatable `--input FILE` that `ask` has, with the same wrapper read and
Claude Read check. Rejected: callers building the diff themselves and
passing it to `ask --sealed --input`, because that loses the hardened git
invocation and the per-path Read check on diff paths; rejected: diff
only, which leaves agy reviewing code without its requirements.

## What implementation changed

No change.
