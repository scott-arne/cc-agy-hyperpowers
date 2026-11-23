# A copy path that lsof would print ambiguously skips the sweep

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-22-agy-hp-sweep-design.md (decision 2)
- Recorded: 2026-11-22; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-22-agy-hp-sweep.md removed at finish

## Decision

**A copy path that lsof would print ambiguously skips the sweep.**
Chosen: when the copy's path contains a byte that lsof prints in caret
form (a control byte other than backspace, tab, newline, form feed and
carriage return, or byte 0xff), or a `^`, no query runs and the copy
is removed as usual. Rejected: matching the caret form anyway, because
lsof prints a literal `^A` and byte 0x01 the same way, so either one
in the copy's path could match a directory whose name holds the other,
and its processes be signalled.

## What implementation changed

`_lsof_name` returns `None` for a path holding a control byte lsof prints in caret form, byte 0xff, or a literal `^`, and `terminate_processes_in` then returns before any query while `remove_copy` still removes the copy. The literal `^` was not in the first implementation. The final review found, and reproduced with real lsof, that a path with a literal `^X` prints like a name holding the control byte. With the user's approval the final fix wave widened the skip to `^` and corrected the spec text in the same commit. A test covers a caret-form name being unswept but removed.
