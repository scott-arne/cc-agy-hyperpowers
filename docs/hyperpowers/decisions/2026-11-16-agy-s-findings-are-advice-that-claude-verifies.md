# agy's findings are advice that Claude verifies

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-triggers-design.md (decision 8)
- Recorded: 2026-11-17; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-17-agy-hp-triggers.md removed at finish

## Decision

**agy's findings are advice that Claude verifies.** Chosen: every
trigger procedure has Claude check each finding against the code before
acting, then tell the user briefly which findings it acted on and which
it rejected, and why. Rejected: applying agy's findings as given,
because agy reviews from a diff or a draft without Claude's context and
its findings can be wrong.

## What implementation changed

No change.
