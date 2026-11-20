# Per-run `--settings` overlay with two profiles

- Status: superseded by docs/hyperpowers/decisions/2026-11-19-per-run-overlay-with-three-profiles.md
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 2)
- Recorded: 2026-11-15; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Per-run `--settings` overlay with two profiles.** Chosen: the wrapper
builds one overlay per run from a fixed read-only ceiling plus Claude's
deny and ask rules translated to agy denies, with `sealed` and `read-only`
profiles. Rejected: an ACP broker that approves each tool call live
(strongest enforcement, but a JSON-RPC client, recovery logic and
unverified ACP permission semantics are too much for read-only v1; it
remains the likely base for a future write profile) and a sealed-only
design (agy could not inspect the repo, weakening consultation and making
it a weaker reviewer than Codex is today).

## What implementation changed

The overlay is passed to agy as a private file, `<runDir>/overlay.json`, through `--settings` instead of inline JSON. The final review found that the inline overlay with case variants could exceed ARG_MAX, and the fix wave in `runner` changed this. `overlay.build_overlay` otherwise implements the decision. It combines the fixed `CEILING_DENY` with translated Claude rules and the `sealed` and `read-only` profiles in `PROFILES`.
