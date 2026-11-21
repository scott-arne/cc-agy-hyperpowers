# Removal restores owner permissions and retries once

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-20-agy-hp-removal-design.md (decision 1)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-20-agy-hp-removal.md removed at finish

## Decision

**Removal restores owner permissions and retries once.** Chosen: one
helper, `fsafe.remove_tree`, tries `shutil.rmtree`; if that raises and
the tree is still there, it sets owner `rwx` on the tree's root and on
every directory below it with `os.chmod(name, 0o700, dir_fd=<parent>,
follow_symlinks=False)`, walking with `os.fwalk(topdown=True,
follow_symlinks=False)` and changing each level's directories before
the walk descends into them, then retries rmtree once. Rejected: a
chmod inside rmtree's error callback, because the callback receives
paths, and a path through a directory a running process swapped for a
link would redirect the chmod outside the tree; rejected: a custom
descriptor-based deleter, because it duplicates rmtree for no gain
over a permission pass followed by rmtree; rejected: restoring
permissions before every removal, because the common case then walks
each tree twice for nothing; rejected: retrying until the tree is gone,
because a process that keeps resetting modes could then hold removal in
a loop.

## What implementation changed

`fsafe.remove_tree` was implemented as decided: rmtree, then an owner-rwx pass over the root (through the parent descriptor) and every directory found by `os.fwalk(topdown=True, follow_symlinks=False)` using `os.chmod(..., dir_fd=..., follow_symlinks=False)`, then one retry. One deviation from the decision's detail: on glibc before 2.32, and for any symlink on glibc, CPython raises `ValueError` rather than `NotImplementedError` for a nofollow chmod with `dir_fd`. The helper therefore catches `ValueError` as well as `OSError` and `NotImplementedError`, around both each chmod and the walk itself, so it never raises. The spec text and the test (a monkeypatched `os.chmod` raising `ValueError` leaves the tree and returns False) were changed to match. `workcopy.remove_copy` and `commands_probes._workspace` call `remove_tree`; `probes._workspace` keeps plain rmtree.
