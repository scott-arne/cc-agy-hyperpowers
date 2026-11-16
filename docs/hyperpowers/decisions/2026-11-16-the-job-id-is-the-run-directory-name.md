# The job id is the run-directory name

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md (decision 4)
- Recorded: 2026-11-16; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-16-agy-hp-companion.md removed at finish

## Decision

**The job id is the run-directory name.** Chosen: a job is its run
directory, `<UTC timestamp>-<8 hex>`, so jobs reuse the existing private
directories, ownership checks and 7-day pruning. Rejected: a separate
job store, which would need its own safety checks and pruning.

## What implementation changed

No change.
