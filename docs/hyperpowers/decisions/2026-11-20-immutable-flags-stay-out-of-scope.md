# Immutable flags stay out of scope

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-20-agy-hp-removal-design.md (decision 2)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-20-agy-hp-removal.md removed at finish

## Decision

**Immutable flags stay out of scope.** Chosen: the helper handles mode
bits only; a file or directory a command marks with macOS `chflags
uchg` or `uappnd` still blocks removal, and the run or probe directory
stays. Rejected: clearing the flags with path-based `os.chflags(...,
follow_symlinks=False)`, because a swapped intermediate directory could
redirect it; rejected: `fchflags` through ctypes, because it adds
macOS-only code outside the standard library for a case not seen in
practice, and whether agy's sandbox lets a command set the flags is
unmeasured.

## What implementation changed

No change.
