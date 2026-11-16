# Blocking validation covers the canonical denies only

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 9)
- Recorded: 2026-11-15; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Blocking validation covers the canonical denies only.** Chosen: `agy-hp
validate` runs one control/test pair per canonical deny that an offered
tool can exercise (commands, `write_file`, `read_file`), about 6 live
runs per agy update, and checks the tool inventory; the path-prefix and
exact-path rule forms run in the opt-in live suite, MCP is a manual opt-in
check, and `read_url`, `mcp` and `execute_url` denies stay in the ceiling
unvalidated because no tool offered in headless mode exercises them. Rejected: making
all of those blocking (about 30 live runs per agy update), because the
cost lands on every update while the extra forms only refine the
`read-only` profile, whose canonical ceiling is already validated.

## What implementation changed

No change.
