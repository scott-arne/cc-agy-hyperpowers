# Exit 7 means still running

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md (decision 6)
- Recorded: 2026-11-16; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-16-agy-hp-companion.md removed at finish

## Decision

**Exit 7 means still running.** Chosen: a new status `running` with
exit code 7, used by `result` for an unfinished job and by `wait` when
its budget runs out. Rejected: reusing exit 4 (`timeout`), which already
means agy itself timed out and was terminated.

## What implementation changed

No change.
