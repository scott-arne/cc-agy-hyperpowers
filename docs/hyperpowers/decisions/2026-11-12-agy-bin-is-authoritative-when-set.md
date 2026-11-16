# `AGY_BIN` is authoritative when set

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 7)
- Recorded: 2026-11-15; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**`AGY_BIN` is authoritative when set.** Chosen: a set but non-executable
`AGY_BIN` fails with `not-installed` and never falls back. Rejected:
falling back to `agy` on `PATH`, which would silently run a binary
without the environment the user's shim provides (measured: plain `agy`
fails auth where the user's shim succeeds).

## What implementation changed

No change.
