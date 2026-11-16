# Expand Read globs at launch

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 11)
- Recorded: 2026-11-15; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Expand Read globs at launch.** Chosen: for the `read-only` profile, the
wrapper walks the workspace once at launch and emits an exact-path
`read_file(<path>)` deny for every file or directory a Claude `Read`
glob covers (including filename-only patterns such as `.env` and
`.env.*`); this is sound because agy can neither create, rename nor write
files in either profile, so the readable set is fixed at launch.
Rejected: regex `read_file` rules, because agy 1.5.8 ignores them (fact
13); and failing closed for filename-only patterns, because common `.env`
sandbox denies would then deny every agy file read and make `read-only`
unusable.

## What implementation changed

No change. `expand.expand` and `expand.launch_denies` expand `Read` globs at launch into exact-path `read_file` denies. The plan changed after the agy 1.5.8 live probes showed that agy ignores regex `read_file` rules, and the shipped code follows the decision text.
