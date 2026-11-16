# Drop run output when the post-run check may not have run

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 18)
- Recorded: 2026-11-15; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Drop run output when the post-run check may not have run.** Chosen:
after a late failure, an interrupt or a withheld answer, the wrapper
removes `result.md` (never written for a withheld answer),
`events.jsonl`, `agy.log` and `stderr.txt` and sets `resultPath` to
null; `stderr.txt` is included because it cannot be checked offline and
may echo tool output. Rejected: keeping those files, which can hold
content a deny rule covers; for diagnostics, `reason` already carries
the first line of `stderr.txt` for an `error` run.

## What implementation changed

Nothing recorded.
