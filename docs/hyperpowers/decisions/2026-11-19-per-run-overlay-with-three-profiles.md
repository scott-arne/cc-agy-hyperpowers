# Per-run overlay with three profiles

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md (decision 2)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-19-agy-hp-commands.md removed at finish
- Supersedes: docs/hyperpowers/decisions/2026-11-12-per-run-settings-overlay-with-two-profiles.md

## Decision

**Per-run overlay with three profiles.** Chosen: the wrapper still builds
one `--settings` overlay per run; `sealed` and `read-only` are unchanged
(a fixed ceiling plus Claude's deny and ask rules translated to agy
denies, `toolPermission: "request-review"`, no `allow` or `ask` key);
`commands` sets `toolPermission: "proceed-in-sandbox"`, empty `allow` and
`ask` lists, and the deny list in "Launch" below. Rejected: an ACP broker
that approves each tool call live, for the v1 reasons (a JSON-RPC client,
recovery logic and unverified ACP permission semantics); rejected:
leaving the user's `ask` list in place for `commands`, because an overlay
list replaces the user's list and without one the user's ask rules make
headless agy deny `python3`, `pytest`, `find`, `make` and `uv`; rejected:
leaving the user's `allow` list in place, because with it a
`BypassSandbox` request was soft-denied with no trace in stream-json,
while with an empty list it is an ERROR step agy-hp reports.
Supersedes: docs/hyperpowers/decisions/2026-11-12-per-run-settings-overlay-with-two-profiles.md

## What implementation changed

`overlay.py` builds the `commands` overlay with `proceed-in-sandbox`, empty `allow` and `ask` lists and the specified deny list, while `sealed` and `read-only` keep their overlay. `tests/test_overlay.py` pins the exact keys and lists. No change from the spec.
