# No subagent, no skill, no model aliases in v1

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 6)
- Recorded: 2026-11-15; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**No subagent, no skill, no model aliases in v1.** Chosen: slash commands
make one Bash call to `bin/agy-hp`; `--model` passes through verbatim.
Rejected: the old plugin's Sonnet runner subagent (an extra model hop per
call), a skill (permanent listing cost in every session), and alias
resolution (ran `agy models` on every call).

## What implementation changed

No change.
