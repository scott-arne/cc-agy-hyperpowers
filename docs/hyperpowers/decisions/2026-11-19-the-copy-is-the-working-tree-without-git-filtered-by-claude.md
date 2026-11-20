# The copy is the working tree without `.git`, filtered by Claude's Read rules

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md (decision 4)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-19-agy-hp-commands.md removed at finish

## Decision

**The copy is the working tree without `.git`, filtered by Claude's Read
rules.** Chosen: tracked files with their working-tree content plus
untracked files that are not ignored, never a file a Claude `Read` deny,
ask or `denyRead` rule covers, at most 25,000 files and 256 MiB.
Rejected: adding `.git`, because every run would copy the history (13 MiB
in this repository, gigabytes in large ones) for `git log` and `git
blame`, while agy-hp already supplies diffs where they matter; rejected:
tracked files only, because a stuck diagnosis often concerns a new
untracked test.

## What implementation changed

`workcopy.py` lists files with the hardened `git ls-files` invocation, applies Claude Read rules, and enforces the 25,000-file and 256 MiB caps. `guards.open_checked` gained the `within` keyword, and `tests/test_workcopy.py` and `tests/test_guards.py` cover them. The final review wave set `result.restricted` before the profile branch in `cli.py`, so a failed `commands` run reports its restricted files. It also made the reserved `.agy-hp-tmp` name check case-insensitive.
