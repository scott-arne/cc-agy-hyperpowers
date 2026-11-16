# A shipped review schema with its own shape check

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md (decision 8)
- Recorded: 2026-11-16; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-16-agy-hp-companion.md removed at finish

## Decision

**A shipped review schema with its own shape check.** Chosen:
`--schema builtin:review` selects a schema agy-hp ships, and agy-hp
checks the answer against that one shape with hand-written standard
library code; a finding's `file` and `line` are optional keys. Rejected:
leaving every caller to write a schema, which produces a different
review shape per caller; rejected: general JSON Schema validation, which
stays out of scope as in v1; rejected: nullable `file` and `line`, which
agy 1.5.9's model backend refuses (measured, see the review schema
section).

## What implementation changed

No change.
