# The descriptions say read-only by default

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-20-agy-hp-removal-design.md (decision 4)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-20-agy-hp-removal.md removed at finish

## Decision

**The descriptions say read-only by default.** Chosen: `plugin.json`,
both descriptions in `.claude-plugin/marketplace.json` and the
`pyproject.toml` description say "read-only by default", and the
manifests name `/agy-hp:ask --commands`. Rejected: dropping
"read-only" entirely, because every mode except `--commands` still
gives agy no command tools and no writes.

## What implementation changed

No change.
