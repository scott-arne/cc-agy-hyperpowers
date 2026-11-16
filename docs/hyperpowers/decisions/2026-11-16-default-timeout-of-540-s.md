# Default `--timeout` of 540 s

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md (decision 9)
- Recorded: 2026-11-16; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-16-agy-hp-companion.md removed at finish

## Decision

**Default `--timeout` of 540 s.** Chosen: 540 s, so the agy phase
(timeout plus the 30 s watchdog) ends within 570 s and a default
foreground run normally fits a 600 s caller limit such as Claude Code's
foreground Bash cap; callers that need a hard bound use `--background`.
Rejected: keeping 600 s, where the agy phase alone can outlast the
caller; rejected: one end-to-end deadline threaded through version
detection, git and post-run work, which would change every phase's v1
bounds when `--background` already gives callers a hard bound.

## What implementation changed

No change.
