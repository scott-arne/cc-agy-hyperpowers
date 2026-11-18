# The plugin manifest names its author

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-18-agy-hp-followups-design.md (decision 4)
- Recorded: 2026-11-18; plan docs/hyperpowers/plans/2026-11-18-agy-hp-followups.md removed at finish

## Decision

**The plugin manifest names its author.** Chosen: `plugin.json`
carries `"author": { "name": "Scott Arne Johnson" }`. Rejected: no
author field, because `claude plugin validate` warns about it.

## What implementation changed

Nothing recorded.
