# A `commands` profile that runs agy in a sandboxed copy

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md (decision 1)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-19-agy-hp-commands.md removed at finish
- Supersedes: docs/hyperpowers/decisions/2026-11-12-no-shell-commands-in-v1.md

## Decision

**A `commands` profile that runs agy in a sandboxed copy.** Chosen: a
third profile copies the working tree into the run directory, makes the
copy agy's working directory and only workspace, and lets agy run shell
commands there under agy's terminal sandbox with `toolPermission:
"proceed-in-sandbox"`; agy's own file tools stay unable to write.
Rejected: allowlisted commands against the real repository, for v1's
reason (an option can still write a file, and the wrapper has no OS
sandbox); rejected: wrapping agy in agy-hp's own OS sandbox, because agy
must write its state directory and reach Google's endpoints (v1 fact 5)
and macOS's `sandbox-exec` is deprecated; rejected: building the copy as
a tar image first or rebuilding it from git objects, because both cost
more code and disk for an unchanged baseline that no caller reads.
Supersedes: docs/hyperpowers/decisions/2026-11-12-no-shell-commands-in-v1.md

## What implementation changed

The `commands` profile shipped as specified: `workcopy.py` builds the copy in the run directory's `workspace`, `cli.py` and `runner.py` run agy there with the `proceed-in-sandbox` overlay, and the copy is removed on every exit path through `remove_copy`. `tests/test_workcopy.py` and `tests/test_worker.py` cover the copy and its lifetime. Execution added the process sweep that decision 11 records, and it changed the tail of the copy's lifetime, so the copy is removed only after that sweep.
