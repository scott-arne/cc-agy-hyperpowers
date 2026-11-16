# Blocking version gate

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 8)
- Recorded: 2026-11-15; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Blocking version gate.** Chosen: runs are allowed only on agy versions
whose deny rules passed the validation probes. Rejected: warning and
running anyway, because a silent change in agy's rule syntax would turn
a deny into a no-op without any visible failure.

## What implementation changed

No change. `SUPPORTED_VERSIONS` in `locate` is the gate. During execution, agy 1.5.9 was validated and added next to 1.5.8, and its headless soft-deny wording is now parsed. This was a user decision made within this decision's mechanism.
