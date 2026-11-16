# A failed `ps` means running

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md (decision 11)
- Recorded: 2026-11-16; plan docs/hyperpowers/plans/2026-11-16-agy-hp-companion.md removed at finish

## Decision

**A failed `ps` means running.** Chosen: only a `ps` exit of 1 with
empty output means the process is gone; any other failure (another exit
code, a signal death, or an OSError) leaves the job reading as running.
Rejected: treating every failed query as an absent process, which marks
a live job lost when `ps` itself fails.

## What implementation changed

Nothing recorded.
