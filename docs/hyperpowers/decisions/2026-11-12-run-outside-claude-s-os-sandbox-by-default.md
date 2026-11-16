# Run outside Claude's OS sandbox by default

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 5)
- Recorded: 2026-11-15; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Run outside Claude's OS sandbox by default.** Chosen: the wrapper runs
unsandboxed; Claude's permission gate still governs every launch, and
`/agy-hp:setup` prints the allow rule and `excludedCommands` entry.
Rejected: requiring the Claude sandbox, because measured runs inside it
could not reach Google auth endpoints or write agy state under
`~/.gemini/antigravity-cli`. An opt-in sandboxed mode may follow.

## What implementation changed

The `/agy-hp:setup` command prints `"<shimPath> *"` as the `sandbox.excludedCommands` entry rather than the bare shim path. Manual acceptance showed that an entry without a wildcard matches only the command run with no arguments. The allow rule `Bash(<shimPath>:*)` is unchanged; each command still makes its one Bash call with `dangerouslyDisableSandbox: true`, and the matching allow rule approves that call without a prompt. Setup now says the entries must be re-added whenever the shim path changes, not after every plugin update, because a directory-marketplace install has no version in the path. `tests/test_commands.py` asserts the new entry.
