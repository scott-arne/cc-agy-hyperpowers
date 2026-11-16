# `job-result.json` is the job's result

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md (decision 5)
- Recorded: 2026-11-16; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-16-agy-hp-companion.md removed at finish

## Decision

**`job-result.json` is the job's result.** Chosen: in job mode the
worker writes the exact object `--format json` would print to
`job-result.json` atomically, and that file's presence is what makes a
job done. Rejected: capturing the worker's stdout, which a reader can
see half-written; rejected: reusing `result.json`, whose v1 meaning
(written once the run directory exists, with run-specific rules on
interrupt) differs from "the worker finished and reported".

## What implementation changed

No change.
