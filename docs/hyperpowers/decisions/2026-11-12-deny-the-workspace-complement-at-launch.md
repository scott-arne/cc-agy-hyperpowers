# Deny the workspace complement at launch

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 12)
- Recorded: 2026-11-15; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Deny the workspace complement at launch.** Chosen: for every
`read-only` run the wrapper lists each ancestor of the workspace root and
emits an exact-path `read_file(<path>)` deny for every sibling entry off
the path to the workspace, using only the validated path-prefix form.
Rejected: relying on `allowNonWorkspaceAccess: false`, which agy 1.5.8
does not enforce for temp directories (fact 14); and documenting the gap,
which leaves every file outside the workspace that no Claude rule denies
within reach of agy's reads.

## What implementation changed

No change. `expand.complement` emits exact-path denies for the siblings along the workspace's ancestor chain. The plan retired the earlier workspace-boundary probe (L3). A live test in Task 8 checks an outside directory under the temp area.
