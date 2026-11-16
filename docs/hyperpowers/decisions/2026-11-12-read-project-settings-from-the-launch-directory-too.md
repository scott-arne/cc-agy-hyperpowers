# Read project settings from the launch directory too

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 17)
- Recorded: 2026-11-15; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Read project settings from the launch directory too.** Chosen: the
project settings layers are read from `CLAUDE_PROJECT_DIR` (or the
current directory) as well as the git top level, and relative `Read`
specs are anchored to both; the union only adds denies. Rejected:
reading only the git top level, which misses a `.claude/settings.json`
in the subdirectory Claude was started from.

## What implementation changed

Nothing recorded.
