# The `commands` profile is validated per binary, separately

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md (decision 10)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-19-agy-hp-commands.md removed at finish

## Decision

**The `commands` profile is validated per binary, separately.** Chosen:
`validate` runs sandbox probes after the existing ones and, when they
pass, records the binary with `"profiles": ["commands"]`; a binary
without it runs every other profile and refuses `commands` as
`not-ready`; the built-in support for agy 1.5.8 to 1.5.10 never covers
`commands`. Rejected: making the sandbox probes block the whole binary,
because a machine without agy's sandbox would then lose sealed reviews
too; rejected: running them only under a `validate --commands` flag,
because the `stuck` trigger would meet an unvalidated profile until the
user remembered the flag.

## What implementation changed

`probes.validate_binary` runs the `commands` probes after the existing ones, and `locate.record_validated` records `"profiles": ["commands"]` only when every probe passes. `locate.commands_supported` ignores `SUPPORTED_VERSIONS`, and `tests/test_validated_records.py` and `tests/test_preflight.py` cover the refusal and the reporting. No change from the spec.
