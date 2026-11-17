# Triggers reach Claude through a SessionStart hook

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-triggers-design.md (decision 1)
- Recorded: 2026-11-17; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-17-agy-hp-triggers.md removed at finish

## Decision

**Triggers reach Claude through a SessionStart hook.** Chosen: the
plugin ships a SessionStart hook that runs `agy-hp session-context`,
which adds instruction text naming only the enabled triggers to the
session, and prints nothing when every trigger is off. Rejected: one
always-listed plugin skill that checks the config at each moment,
because with the default settings every session would pay its listing
line and every checkpoint a skill load and a shim call that answers
"off"; rejected: setup writing one skill per enabled trigger into
`~/.claude/skills`, because agy-hp would be editing the user's Claude
configuration, which it avoids everywhere else, and would have to manage
stale files across upgrades. The v1 decision "No subagent, no skill, no
model aliases in v1" stands: this design adds no skill, and its reason
(a permanent listing cost) is the cost the hook avoids.

## What implementation changed

No change.
