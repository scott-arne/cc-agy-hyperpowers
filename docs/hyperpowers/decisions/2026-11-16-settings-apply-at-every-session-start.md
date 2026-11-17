# Settings apply at every session start

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-triggers-design.md (decision 6)
- Recorded: 2026-11-17; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-17-agy-hp-triggers.md removed at finish

## Decision

**Settings apply at every session start.** Chosen: the hook rereads the
config on startup, resume, clear and compact, so a change made in setup
reaches a session at its next session-start event of any kind.
Rejected: freezing the settings for the life of a session, because it
needs per-session state that agy-hp would have to store and clean up.

## What implementation changed

No change.
