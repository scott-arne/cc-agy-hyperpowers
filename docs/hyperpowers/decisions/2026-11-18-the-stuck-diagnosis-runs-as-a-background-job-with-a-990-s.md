# The stuck diagnosis runs as a background job with a 990 s budget

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-18-agy-hp-followups-design.md (decision 2)
- Recorded: 2026-11-18; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-18-agy-hp-followups.md removed at finish

## Decision

**The stuck diagnosis runs as a background job with a 990 s budget.**
Chosen: the `stuck` procedure starts `ask --background --timeout 990`,
waits for it with at most two `wait --timeout 540` calls, treats a first
wait that reports the job still running as no failure, and cancels it as
a failed call if it is still running after the second. Rejected:
keeping the foreground `ask`, because the Bash tool caps a foreground
call at 600 s and check 4 timed out at 540 s; rejected: a background job
with the default 540 s budget, because it lets Claude work in parallel
but gives agy no more time.

## What implementation changed

`session_context` defines `STUCK_TIMEOUT_S = 990`. The stuck trigger text now tells Claude to start `ask --background --timeout 990`, wait with at most two `wait --timeout 540` calls, treat a first wait that reports running as no failure, and cancel the job as a failed call if it is still running after the second wait. The shipped docs state that a first running wait is not a failure. `tests/test_session_context.py` checks the step order and checks that the budget (`STUCK_TIMEOUT_S` plus `runner.WATCHDOG_GRACE_S` plus 60 s) fits two waits within the 600 s Bash cap.
