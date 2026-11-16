# Cap `--timeout` at one day

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 14)
- Recorded: 2026-11-15; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Cap `--timeout` at one day.** Chosen: `--timeout` accepts 1 to 86400
seconds, and any other value is a usage error before agy starts.
Rejected: accepting any positive value, which lets one call hold a hung
agy for an unbounded time.

## What implementation changed

Nothing recorded.
