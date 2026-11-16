# Drop run output when the post-run check may not have run

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 18)
- Recorded: 2026-11-15; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Drop run output when the post-run check may not have run.** Chosen:
after a late failure, an interrupt or a withheld answer, the wrapper
unlinks `result.md`, `events.jsonl` and `agy.log` and sets `resultPath`
to null. Rejected: keeping those files, which can hold content a deny
rule covers.

## What implementation changed

Nothing recorded.
