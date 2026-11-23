# A failed poll keeps the wait going

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-22-agy-hp-sweep-design.md (decision 4)
- Recorded: 2026-11-22; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-22-agy-hp-sweep.md removed at finish

## Decision

**A failed poll keeps the wait going.** Chosen: a poll whose `ps`
fails (an exit other than 0 or 1, exit 1 with output, stderr output, a
signal death, or an `OSError`) leaves the set unchanged, as the
companion decision "A failed `ps` means running"
(`docs/hyperpowers/decisions/2026-11-16-a-failed-ps-means-running.md`)
does for jobs. The wait then runs to its deadline, and the re-read
before SIGKILL decides each PID as today. Rejected: treating a failed
poll as every PID gone, as `_alive` does today, because one failed
launch would end the wait early and skip SIGKILL for processes that are
still alive.

## What implementation changed

`_alive_among` returns every PID when `ps` raises `OSError`, writes to stderr, exits other than 0 or 1, or exits 1 with output, and returns the empty set only for exit 1 with no output. A signal death shows as a non-zero exit and is treated the same way. `_wait_for_exit` then keeps waiting to its deadline, and the `_signal_pid` re-read decides each PID before SIGKILL. Tests cover a failing poll waiting out the deadline, a `ps` that cannot start, and the exit-1 cases.
