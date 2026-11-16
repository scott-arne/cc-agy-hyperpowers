# A malformed job id has its own reason

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md (decision 12)
- Recorded: 2026-11-16; plan docs/hyperpowers/plans/2026-11-16-agy-hp-companion.md removed at finish

## Decision

**A malformed job id has its own reason.** Chosen: a job id that does
not match `<UTC timestamp>-<8 hex>` is rejected as `usage-error` with the
reason `not a job id: <id>` before any path is built from it. Rejected:
reporting it as `no such job: <id>`, which hides that the id could never
name a job.

## What implementation changed

Nothing recorded.
