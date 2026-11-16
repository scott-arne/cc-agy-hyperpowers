# Python standard library implementation

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 4)
- Recorded: 2026-11-15; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Python standard library implementation.** Chosen: Python 3.9+ with no
runtime dependencies behind a bash shim. Rejected: bash plus jq (path and
glob handling in bash is where subtle security bugs hide, and is hard to
test) and Node (not guaranteed on users' machines now that Claude Code
ships as a native binary).

## What implementation changed

No change.
