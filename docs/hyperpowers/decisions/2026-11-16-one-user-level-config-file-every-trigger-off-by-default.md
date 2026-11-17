# One user-level config file, every trigger off by default

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-triggers-design.md (decision 2)
- Recorded: 2026-11-17; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-17-agy-hp-triggers.md removed at finish

## Decision

**One user-level config file, every trigger off by default.** Chosen:
`config.json` under `$XDG_CONFIG_HOME/agy-hp/` (`~/.config/agy-hp/`
when the variable is unset, empty or relative), holding four booleans that apply
to every project, with a missing file meaning all off. Rejected: a
per-project override, because it needs a precedence rule now and can be
added later without changing the file's format; rejected: per-project
settings only, because each repository would need its own setup run.

## What implementation changed

No change.
