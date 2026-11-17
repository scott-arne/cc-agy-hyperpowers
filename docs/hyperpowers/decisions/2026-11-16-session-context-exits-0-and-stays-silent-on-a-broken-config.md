# `session-context` exits 0 and stays silent on a broken config

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-triggers-design.md (decision 4)
- Recorded: 2026-11-17; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-17-agy-hp-triggers.md removed at finish

## Decision

**`session-context` exits 0 and stays silent on a broken config.**
Chosen: the hook prints nothing and exits 0 whenever every trigger is
off or the config cannot be read, so a damaged file never disturbs
session start; `config` and `/agy-hp:setup` report the problem instead.
Rejected: printing the config error into the session, because a session
hook is the wrong place to surface it and the text would repeat in
every session until fixed.

## What implementation changed

No change.
