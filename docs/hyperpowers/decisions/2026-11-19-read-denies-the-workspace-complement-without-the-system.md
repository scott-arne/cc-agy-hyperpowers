# Read denies: the workspace complement without the system roots tools need, the temp roots, and `TMPDIR` inside the copy

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md (decision 5)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-19-agy-hp-commands.md removed at finish

## Decision

**Read denies: the workspace complement without the system roots tools
need, the temp roots, and `TMPDIR` inside the copy.** Chosen: the
`commands` overlay denies `read_file` for every workspace-complement
entry of the copy except the top-level system roots on a fixed
per-platform list ("Launch", item 4), and for the temp roots `/tmp`,
`/private/tmp`, `/var/tmp`, `/private/var/tmp`, `/var/folders` and
`/private/var/folders`; agy-hp sets agy's `TMPDIR` to a directory
inside the copy. The temp denies also stop sandboxed writes there
(facts 15 and 20), so commands write only inside the copy. Rejected:
the full complement, because a `read_file` deny reaches agy's sandbox
and the top-level entries (`/bin`, `/usr`) then stop `ls` and `cat`
from running; rejected: exempting every top-level entry, because that
also exempts `/Volumes`, `/cores` and mount points, which hold no tools;
rejected: no complement and no temp denies, because sandboxed commands
could then list `/private/tmp` (which holds Claude Code's task output
files), read the user's per-user temporary directory, and write to
both.

## What implementation changed

`sandbox.py` and `overlay.py` deny `read_file` for the workspace complement minus the per-platform system roots and for the six temp roots, and agy's `TMPDIR` is the copy's `.agy-hp-tmp`. `tests/test_overlay.py` and `tests/test_sandbox.py` cover it with a fake root listing. The `commands-read` probe now matches the probe's `<R>` root as a whole path, where it had been a substring test.
