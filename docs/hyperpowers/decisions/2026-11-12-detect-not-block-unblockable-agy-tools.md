# Detect, not block, unblockable agy tools

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 10)
- Recorded: 2026-11-15; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Detect, not block, unblockable agy tools.** Chosen: accept `search_web`
(model-chosen queries to Google search) and image generation through an
`image-generator` subagent (writes into agy's state directory under
`~/.gemini`) as residual risks, and report any use of them through the
result's `toolsUsed` key so callers can reject such a result. Rejected:
failing runs that used them, because the run's answer is still produced
under the deny rules and the caller is better placed to judge; and
pausing until agy offers a switch, because no settings key disables them
in agy 1.5.8 (eleven candidate keys were rejected as unknown settings).

## What implementation changed

No change. The `locate` tool classification marks `search_web` and image generation as `residual`, and `contract` reports their use in `toolsUsed`. The inventory check runs in `probes.inventory_outcome`.

Amended 2026-12-31 for agy 1.6.7: `swarm` is also `residual`. It and `invoke_subagent` can create a git worktree for an agent, which adds a branch and a `.git/worktrees` entry to the user's repository despite the write deny (v1 spec fact 17). No settings key disables either, so they stay detected through `toolsUsed`, not blocked.
