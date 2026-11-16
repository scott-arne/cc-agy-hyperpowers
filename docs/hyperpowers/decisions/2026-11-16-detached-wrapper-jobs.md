# Detached wrapper jobs

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md (decision 1)
- Recorded: 2026-11-16; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-16-agy-hp-companion.md removed at finish

## Decision

**Detached wrapper jobs.** Chosen: `--background` starts a second
agy-hp process in its own session that runs the unchanged synchronous
path, and the launcher exits after recording the job. Rejected: starting
agy itself detached and classifying the run later from `events.jsonl`,
because nothing would be alive to enforce the watchdog, terminate agy's
process tree, or run the post-run read check before the answer is on
disk; rejected: a long-lived broker daemon owning all jobs over a
socket, because nothing here needs queueing and a broker adds stale
sockets, sandbox reachability failures and a dead daemon holding job
state.

## What implementation changed

No change.
