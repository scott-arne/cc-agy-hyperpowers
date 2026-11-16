# A fixed environment for `ps`

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md (decision 10)
- Recorded: 2026-11-16; plan docs/hyperpowers/plans/2026-11-16-agy-hp-companion.md removed at finish

## Decision

**A fixed environment for `ps`.** Chosen: every `ps` call runs with
`LC_ALL=C` and `TZ=UTC0`, so the launcher, the worker and later job
subcommands read the same `pidStart` string for one process. Rejected:
the caller's environment, where two processes with different locale or
time zone settings print different start times for the same process
and a live job reads as lost.

## What implementation changed

Nothing recorded.
