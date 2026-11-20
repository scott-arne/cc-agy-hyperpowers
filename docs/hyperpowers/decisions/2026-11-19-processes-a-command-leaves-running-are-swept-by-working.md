# Processes a command leaves running are swept by working directory

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md (decision 11)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-19-agy-hp-commands.md removed at finish

## Decision

**Processes a command leaves running are swept by working directory.**
Chosen: before the copy is removed, on every run exit path,
agy-hp terminates this user's processes whose working directory is the
copy or inside it ("The copy", "Leftover processes"). Rejected: leaving
them as a residual risk, because the `stuck` trigger runs agy unattended
and nothing would notice processes piling up; rejected: signalling agy's
process group before reaping agy, because agy 1.5.13 runs each command's
shell in a process group of its own, so a process the shell backgrounds
is outside agy's group and, once the shell exits, outside agy's process
tree; rejected: marking the run in the environment, because `ps` cannot
read a sandboxed process's environment.

## What implementation changed

`workcopy.remove_copy` sweeps leftover processes before it removes the copy: a `ps` start-time snapshot, an `lsof` listing of working directories, then SIGTERM, up to 5 s of waiting and SIGKILL with a start-time re-check before each signal. A failed `ps` or `lsof` skips the sweep and never the removal. The final review found that `_cwds` split `lsof` output with `str.splitlines()`, which also breaks at U+2028 and similar characters. A directory name could then forge a record and make the sweep signal an unrelated process. The fix splits on newlines only, accepts a PID field only as ASCII digits, and keeps the sweep from failing the run on a malformed record. `tests/test_workcopy.py` pins the Unicode line-separator case, the sibling-prefix case, the changed start time case and the failed `ps` or `lsof` case.
