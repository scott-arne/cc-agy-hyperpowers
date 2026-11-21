# The probes root is pruned like the runs root

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-20-agy-hp-removal-design.md (decision 3)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-20-agy-hp-removal.md removed at finish

## Decision

**The probes root is pruned like the runs root.** Chosen: `validate`
prunes `commands-` directories under `~/.cache/agy-hp/probes/` older
than seven days, with the run prune's checks and the same helper; the
run prune's loop becomes a shared `fsafe.prune_dirs`. This extends the
v1 decision "Private run directories pruned after 7 days"
(`docs/hyperpowers/decisions/2026-11-12-private-run-directories-pruned-after-7-days.md`)
to a second root and does not change it. Rejected: removing every
probe directory at the start of `validate` regardless of age, because
a concurrent `validate` would lose its live directory; rejected: a
shorter age for probes, because one age for both roots is one rule to
remember and leftovers are rare; rejected: pruning the probes root on
every agy-hp call, because only `validate` creates probe directories.

## What implementation changed

`fsafe.prune_dirs` now holds the loop that `runner.prune_runs` had, and `commands_probes.prune_probes` uses it with `PROBE_NAME_RE` and `runner.PRUNE_AGE_S`. `cli._dispatch` calls `prune_probes` in the `validate` branch before `probes.validate_binary`, inside the same suppression as the run prune. Both prune entry points share their platform and private-cache check through a new helper, `fsafe.prunable_cache`, rather than each repeating the check inline.
