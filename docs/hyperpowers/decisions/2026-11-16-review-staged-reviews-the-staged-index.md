# `review --staged` reviews the staged index

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-16-agy-hp-triggers-design.md (decision 5)
- Recorded: 2026-11-17; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-17-agy-hp-triggers.md removed at finish

## Decision

**`review --staged` reviews the staged index.** Chosen: a new `review`
option that diffs the index only (`git diff --cached`, no untracked
files) through the same hardened git invocation and exclusions as
today's review diff, and a commit procedure that stages first, reviews,
and then commits that unchanged index with a plain `git commit`.
Rejected: reviewing `git diff HEAD` before a commit, because it
includes unstaged and untracked changes the commit will not contain;
rejected: recording and rechecking the reviewed tree's identity before
committing, because a hook can still change the index during the commit
and the procedure already reruns the review after any index change
Claude makes.

## What implementation changed

The commit procedure and the `--staged` option are as decided, but `gitdiff` does not run `git diff --cached` against the live index. It copies the index to a private temporary file (`_index_snapshot`) and points `GIT_INDEX_FILE` at the copy, so the Read-rule scans and the content diff see one frozen index. A first attempt with `git write-tree` was dropped because it rewrote `.git/index` and took `index.lock`. The copy opens the index with `O_NOFOLLOW | O_NONBLOCK`, accepts only a regular file, caps it at `INDEX_CAP_BYTES` (1 GiB) and reads through one descriptor, so a symlink or FIFO cannot hang or fill the disk. A final fix makes `O_NOFOLLOW` effective by using `git rev-parse --git-path index` without `--path-format=absolute`, which resolved symlinks, and the staged size-limit hint no longer suggests `--base`.
