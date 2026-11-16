# Private run directories pruned after 7 days

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 15)
- Recorded: 2026-11-15; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Private run directories pruned after 7 days.** Chosen: run
directories are created `0700` with `0600` files, and pruning at startup
removes run directories older than 7 days as housekeeping that never
aborts a run. Rejected: keeping run directories indefinitely, since they
hold repository content; and deleting them after each run, since callers
read `result.md` and the event log afterwards.

## What implementation changed

Nothing recorded.
