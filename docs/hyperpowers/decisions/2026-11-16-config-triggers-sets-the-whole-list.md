# `config --triggers` sets the whole list

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-triggers-design.md (decision 3)
- Recorded: 2026-11-17; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-17-agy-hp-triggers.md removed at finish

## Decision

**`config --triggers` sets the whole list.** Chosen: one call names
exactly the triggers to turn on and turns the rest off, with `none` for
all off, matching how setup asks with one multi-select question.
Rejected: per-trigger `--enable` and `--disable` flags, which need a
read-modify-write and give setup two ways to express one answer.

## What implementation changed

No change.
