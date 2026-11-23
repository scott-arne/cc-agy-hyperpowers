# The sweep compares lsof's escaped form of the copy path

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-22-agy-hp-sweep-design.md (decision 1)
- Recorded: 2026-11-22; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-22-agy-hp-sweep.md removed at finish

## Decision

**The sweep compares lsof's escaped form of the copy path.** Chosen:
run lsof with `LC_ALL=C`, encode the copy's path byte by byte the way
lsof prints names under that locale (measured on macOS lsof 4.91 and
Linux lsof 4.99.4), and compare that encoding with each `n` field as
the sweep does today. Rejected: matching by directory identity (walk
the copy collecting each directory's device and inode, and ask lsof for
the device and inode of each working directory), because it walks every
directory of a copy that can hold a whole dependency tree, and replaces
the 0.5.0 matching and its tests for a case that needs an unusual home
path; rejected: reading each process's working directory natively
(`/proc/<pid>/cwd` on Linux, `proc_pidinfo` through `ctypes` on macOS),
because the macOS structure layout would need version-specific code and
tests; rejected: `lsof +D <copy>`, because lsof then walks the whole
copy, a large copy would exceed the 10 s bound, and the sweep would be
skipped for every path; rejected: leaving it, because a missed match
leaves a process running after an unattended `stuck` run.

## What implementation changed

`runner._cwds` now runs lsof with `LC_ALL=C` added to the environment, and the new `runner._lsof_name` encodes the copy's path byte by byte in lsof's printed form (backslash doubled, backspace, tab, newline, form feed and carriage return as `\b \t \n \f \r`, other bytes from 0x7f up as `\xNN`). `runner.terminate_processes_in` compares each `n` field with that encoding, exactly as it compared the raw path before. Tests cover the escape table, the property that no two distinct paths print alike and that a child prints under its parent, the C-locale launch, and a sweep of a copy under an escaped name, including one that runs against real lsof. The deferred real-lsof test from the Task 1 review was added in the final fix wave.
