# The stuck diagnosis uses the `commands` profile

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md (decision 3)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-19-agy-hp-commands.md removed at finish

## Decision

**The stuck diagnosis uses the `commands` profile.** Chosen: the `stuck`
procedure starts `ask --profile commands --background --timeout 990`, and
`/agy-hp:ask` gains `--commands`. Rejected: offering the profile only to
explicit callers, because the trigger is where the acceptance run hit the
limit; rejected: `review --profile commands` in this slice, because
`review` is sealed by default and gets its context from the diff.

## What implementation changed

`session_context.py` now starts the stuck diagnosis with `ask --profile commands --background --timeout 990`, `/agy-hp:ask` gained `--commands`, and `review` refuses the profile. `tests/test_session_context.py` and `tests/test_commands.py` cover this. No change from the spec.
