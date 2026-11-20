# agy runs with an allowlisted environment in the `commands` profile

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md (decision 7)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-19-agy-hp-commands.md removed at finish

## Decision

**agy runs with an allowlisted environment in the `commands` profile.**
Chosen: agy-hp passes agy only the variables listed under "Launch", so
a command such as `env` cannot show the model Claude Code's or the
shell's other variables, tokens included. Rejected: the full
environment, which every other profile keeps because its model cannot
run commands; rejected: removing variables whose names look secret,
because a name does not reliably mark a secret.

## What implementation changed

`sandbox.py` passes agy only the allowlisted variables plus `TMPDIR` in the `commands` profile, and `sealed` and `read-only` keep the full environment. The probes run agy with the same environment. `tests/test_sandbox.py` and `tests/test_overlay.py` check that canary variables and `ANTIGRAVITY_*` variables are dropped. No change from the spec.
