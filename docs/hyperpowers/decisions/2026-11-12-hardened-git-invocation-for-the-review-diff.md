# Hardened git invocation for the review diff

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 16)
- Recorded: 2026-11-15; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Hardened git invocation for the review diff.** Chosen: the review diff
passes its git configuration through `GIT_CONFIG_COUNT` with the
inherited `GIT_CONFIG_*` removed, uses `--ignore-submodules=all`, and
disables external diff drivers, textconv and filters. Rejected: relying
on the user's git configuration, where a configured driver or filter
runs arbitrary commands and can put excluded content into the prompt.

## What implementation changed

Nothing recorded.
