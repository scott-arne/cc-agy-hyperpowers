# Trigger prompts go in as an argument

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-triggers-design.md (decision 7)
- Recorded: 2026-11-17; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-17-agy-hp-triggers.md removed at finish

## Decision

**Trigger prompts go in as an argument.** Chosen: the `stuck` and
`design` procedures pass the prompt after `--` as one single-quoted
argument, as `/agy-hp:ask` does. Rejected: prompt files under
`$TMPDIR`, because Claude would have to create them privately and
delete them on every path, and a draft or an error message can hold
sensitive project text.

## What implementation changed

No change.
