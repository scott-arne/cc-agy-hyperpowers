# No shell commands in v1

- Status: superseded by docs/hyperpowers/decisions/2026-11-19-a-commands-profile-that-runs-agy-in-a-sandboxed-copy.md
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 3)
- Recorded: 2026-11-15; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**No shell commands in v1.** Chosen: the ceiling denies all commands in
both profiles; agy keeps its native file-read, directory-list and
content-search tools in the `read-only` profile, and the wrapper supplies
git context (diffs) in the prompt. Rejected: allowlisted commands behind a
shell-metacharacter filter, because options such as `sort -o FILE` and
`git diff --output=FILE` still write files and the wrapper runs outside
any OS sandbox; rejected: allowlisted commands inside Claude's sandbox,
because agy cannot authenticate there without persistent sandbox
configuration.

## What implementation changed

No change.
