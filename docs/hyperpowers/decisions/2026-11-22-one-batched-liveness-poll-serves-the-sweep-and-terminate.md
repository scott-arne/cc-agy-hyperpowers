# One batched liveness poll serves the sweep and `terminate_tree`

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-22-agy-hp-sweep-design.md (decision 3)
- Recorded: 2026-11-22; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-22-agy-hp-sweep.md removed at finish

## Decision

**One batched liveness poll serves the sweep and `terminate_tree`.**
Chosen: both waits poll with one `ps -o pid=,stat=,lstart= -p <list>`
launch per 0.1 s slice, drop the PIDs found gone, and send SIGKILL only
to the survivors; the per-PID start-time re-read right before each
SIGTERM and SIGKILL stays. Rejected: batching only the sweep, because
`terminate_tree` has the same pattern and the helper is shared;
rejected: batching the re-reads before each signal too, because that
widens the window between checking a PID and signalling it; rejected:
keeping per-PID polls, because each launch can take seconds on a loaded
machine.

## What implementation changed

`runner._alive_among` replaces `_alive` and answers a whole PID set with one `ps -o pid=,stat=,lstart= -p <list>` launch. The new `runner._wait_for_exit` polls it once per 0.1 s slice, drops the PIDs found gone, and returns the survivors. Both `terminate_tree` and `terminate_processes_in` use it and send SIGKILL only to the survivors. The per-PID start-time re-read inside `_signal_pid` before each signal is unchanged. Tests count `ps` launches for the sweep and `terminate_tree`, and check that a process ignoring SIGTERM is still killed in both paths.
