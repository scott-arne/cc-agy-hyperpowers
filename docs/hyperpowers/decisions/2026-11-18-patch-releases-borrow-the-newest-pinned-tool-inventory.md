# Patch releases borrow the newest pinned tool inventory

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-18-agy-hp-followups-design.md (decision 1)
- Recorded: 2026-11-18; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-18-agy-hp-followups.md removed at finish

## Decision

**Patch releases borrow the newest pinned tool inventory.** Chosen: when
`agy-hp validate` runs on a version with no pinned tool table, the
inventory check compares the probe runs against the table of the newest
pinned version, provided the version under validation is newer than it
and has the same major and minor numbers; the comparison is the existing
exact one, and the blocking deny probes still run on the binary.
Rejected: agy-hp starting validation by itself on the first preflight or
run that meets an unknown version, because the first trigger call after
an update would stall for minutes and spend agy quota inside a session
the user did not ask for, and it needs locking and a cached failure
state; rejected: borrowing across minor and major versions, because a
release that keeps every tool name but starts offering a tool marked
`not-offered`, or changes the syntax of an unprobed deny (`read_url`,
`mcp`, `execute_url`), would pass validation silently, and minor and
major releases are where that is most likely; rejected: keeping the
rule that a version with no pinned table cannot be validated, because
every agy patch release then needs an agy-hp release. The v1 decision
"Blocking version gate" stands: a run still needs a binary whose deny
rules passed the probes.

## What implementation changed

`probes.inventory_outcome` now picks the newest pinned version with `max(locate.TOOL_INVENTORY, key=locate.parse_version)` when the version under validation has no table of its own. It borrows that table only when the version is newer than it and has the same major and minor numbers. Otherwise the outcome is a failure whose note names the series and the newest pinned version. The borrowed comparison is the existing exact one (added, removed and unknown tool names still fail), and the pass note reads "matches the pinned inventory of agy <newest>". The deny probes are unchanged. Tests in `tests/test_probes_oracle.py` cover the borrow, exact-match failures, a new minor or major version, and an older unpinned version. `tests/test_validated_records.py` covers the borrow through `validate_binary`.

Amended 2026-12-18, when agy 1.6.0 was pinned: the borrowed table is the newest pinned version in the version's own major.minor series rather than the newest pinned version overall, so pinning a new series does not strand later patch releases of an older one. Cross-series borrowing stays rejected. One table is pinned per minor series; patch releases are not added to `SUPPORTED_VERSIONS`, because they are validated through borrowing, which `/agy-hp:setup` now runs itself.

Amended 2026-12-31, when agy 1.6.6 renamed three registry entries: the borrowed table is the newest pinned version older than the version under validation, still within its series. A series may therefore pin more than one table, one for each release that changes the registry, and a new pin does not strand the unpinned releases before it (1.6.1 to 1.6.5 keep borrowing 1.6.0).
