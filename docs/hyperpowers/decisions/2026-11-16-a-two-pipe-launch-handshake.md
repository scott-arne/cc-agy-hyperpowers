# A two-pipe launch handshake

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md (decision 2)
- Recorded: 2026-11-16; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-16-agy-hp-companion.md removed at finish

## Decision

**A two-pipe launch handshake.** Chosen: the worker installs its signal
handlers and claims the run directory with an exclusive `job.lock`,
reports `ready`, and waits for `go`, which the launcher sends only after
`job.json` is written; without `go` the worker exits without running
agy. Rejected: recording the worker after an unsynchronised start,
where a fast worker can finish before its start time is read and an
early SIGTERM can reach a worker that still ignores it.

## What implementation changed

Implemented as specified in the new background module and the worker path in cli.py, with one user-chosen correction recorded in the plan: if the launch line cannot be written after `go`, the launcher creates `job.cancel` so the worker stops agy and records the job as cancelled, names the job id on stderr and exits 5. Covered by test_unprintable_launch_line_cancels_the_job in test_background.py.
