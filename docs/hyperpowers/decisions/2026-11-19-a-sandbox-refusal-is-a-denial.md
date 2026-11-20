# A sandbox refusal is a denial

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md (decision 8)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-19-agy-hp-commands.md removed at finish

## Decision

**A sandbox refusal is a denial.** Chosen: a completed `run_command` step
whose output reports a non-zero exit and contains "operation not
permitted" is reported as the denial `sandbox(<command line>)`, so the
run's status is `denied`. Rejected: ignoring refusals, because the caller
could not tell that the answer rests on commands that failed; rejected:
reading refusals from `agy.log`, which has no stable line for them.

## What implementation changed

`events.py` fills `ToolStep.output` and reports a DONE `run_command` step with a non-zero exit and "operation not permitted" as the denial `sandbox(<command line>)`. `SOFT_DENY_COMMAND_RE` accepts `unsandboxed`. `tests/test_events.py` covers both. Execution added a rule to the `commands-bypass` probe: it passes only on an unsandboxed denial whose text contains nonce F, and `judge_bypass` takes the nonce as a keyword argument.
