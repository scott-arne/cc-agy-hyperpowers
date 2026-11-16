# Cancel by request file

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md (decision 3)
- Recorded: 2026-11-16; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-16-agy-hp-companion.md removed at finish

## Decision

**Cancel by request file.** Chosen: `cancel` creates `job.cancel` in the
run directory and the worker, which owns agy, acts on it as on SIGTERM;
`cancel` never signals a process, and a job that finishes before the
worker sees the request keeps its own result. Rejected: signalling the worker's PID
after checking its start time, because the check and the signal are not
atomic, so a worker that exits in between can have its PID reused and
`cancel` would terminate an unrelated process (macOS has no process
handle to signal instead); rejected: a cross-process lock between
`cancel` and result publication, which would only turn an accurate
finished result into `interrupted`.

## What implementation changed

Implemented as specified: `jobs.request_cancel` creates `job.cancel` (an existing entry counts as already requested, including a dangling symlink) and never signals a process. The runner takes a `cancel_requested` hook that it checks alongside signals. Two hardening fixes followed gate findings: a signal arriving during the hook no longer turns a cancel into a SIGINT exit, and a hook result is ignored once agy has already exited, so a finished agy keeps its result (race test in test_runner_lifecycle.py).
