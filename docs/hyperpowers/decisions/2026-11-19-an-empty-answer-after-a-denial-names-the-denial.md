# An empty answer after a denial names the denial

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md (decision 9)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-19-agy-hp-commands.md removed at finish

## Decision

**An empty answer after a denial names the denial.** Chosen: when agy
returns no answer and the run had denials, the status stays `error`, the
reason names the first denial, and `denials` lists them all, in every
profile. Rejected: status `denied`, because callers read a `denied`
result as an answer.

## What implementation changed

`runner.classify` keeps status `error` for an empty answer after denials in every profile, names the first denial in the reason and lists all of them in `denials`. `tests/test_runner_outcomes.py` covers the cases with and without denials. No change from the spec.
