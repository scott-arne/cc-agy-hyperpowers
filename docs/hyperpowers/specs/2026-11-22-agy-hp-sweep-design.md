# agy-hp sweep: copy paths lsof escapes, fewer `ps` launches, tidying

**Outcome:** implemented 2026-11-22 (2026-11-22-agy-hp-sweep.md); 4 decisions under docs/hyperpowers/decisions/.

## Goal

These follow-ups remained after the 0.5.1 removal slice:

1. The leftover-process sweep (commands spec, "Leftover processes")
   compares each `n` field of `lsof -Fpn` with the copy's path as plain
   text. lsof escapes some characters in the names it prints, so when the
   copy's path contains one of them, no record matches and a process left
   in the copy keeps running after the run. In practice only the part
   above `runs/<run id>/workspace` can contain such a character: the home
   directory, or wherever `~/.cache/agy-hp/runs` resolves. lsof also
   inherits the caller's locale, which changes how it prints non-ASCII
   characters.
2. The sweep and v1's `terminate_tree` poll liveness with one `ps` launch
   per PID: a re-read before SIGTERM, one per PID on every 0.1 s poll, a
   final liveness check, and a re-read before SIGKILL. A process that dies
   at once costs at least three launches. On a loaded machine a launch has
   been measured at about 6 s.
3. No test pins the sweep's ASCII-digit PID check on its own: the existing
   forgery test passes with or without it.
4. The test that keeps every probe command within `COMMAND_LINE_LIMIT`
   asserts only the length of the workspace path, while the read and write
   commands name the outside path; and `COMMAND_LINE_LIMIT` sits between
   two network constants.
5. The v1 spec still says "every profile", "either profile", "both
   profiles" and "neither profile" outside its decisions, where it now has
   three profiles; and in `commands/ask.md` the `--commands` bullet comes
   after the prompt bullet instead of with the other option bullets.

The follow-up about agy's `--mode plan` warning in `stderr.txt` needs no
change: the v1 spec already keeps the flag on purpose ("Launch", fact 12),
and `runner._stderr_error` skips `warning:` lines.

This spec extends the commands spec
(`docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md`) and the v1
spec (`docs/hyperpowers/specs/2026-11-12-agy-hp-design.md`) and changes
nothing in them except where "Changes to existing specs" says so.

## Global Constraints

Every v1, companion, triggers, follow-ups, commands and removal global
constraint applies unchanged: Python 3.9+ standard library only at runtime
behind the `bin/agy-hp` shim, the dev tooling (pytest, Hypothesis, ruff
with `ruff format`, `mypy --strict` over `lib/` and `tests/`, shellcheck),
reST docstrings, no secrets in the repository, the leak scan before every
commit, and never `--dangerously-skip-permissions` or caller-supplied agy
flags. agy-hp never edits Claude Code settings files. Supported platforms
stay macOS and Linux.

## Decisions

- **The sweep compares lsof's escaped form of the copy path.** Chosen:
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
- **A copy path that lsof would print ambiguously skips the sweep.**
  Chosen: when the copy's path contains a byte that lsof prints in caret
  form (a control byte other than backspace, tab, newline, form feed and
  carriage return, or byte 0xff), or a `^`, no query runs and the copy
  is removed as usual. Rejected: matching the caret form anyway, because
  lsof prints a literal `^A` and byte 0x01 the same way, so either one
  in the copy's path could match a directory whose name holds the other,
  and its processes be signalled.
- **One batched liveness poll serves the sweep and `terminate_tree`.**
  Chosen: both waits poll with one `ps -o pid=,stat=,lstart= -p <list>`
  launch per 0.1 s slice, drop the PIDs found gone, and send SIGKILL only
  to the survivors; the per-PID start-time re-read right before each
  SIGTERM and SIGKILL stays. Rejected: batching only the sweep, because
  `terminate_tree` has the same pattern and the helper is shared;
  rejected: batching the re-reads before each signal too, because that
  widens the window between checking a PID and signalling it; rejected:
  keeping per-PID polls, because each launch can take seconds on a loaded
  machine.
- **A failed poll keeps the wait going.** Chosen: a poll whose `ps`
  fails (an exit other than 0 or 1, exit 1 with output, stderr output, a
  signal death, or an `OSError`) leaves the set unchanged, as the
  companion decision "A failed `ps` means running"
  (`docs/hyperpowers/decisions/2026-11-16-a-failed-ps-means-running.md`)
  does for jobs. The wait then runs to its deadline, and the re-read
  before SIGKILL decides each PID as today. Rejected: treating a failed
  poll as every PID gone, as `_alive` does today, because one failed
  launch would end the wait early and skip SIGKILL for processes that are
  still alive.

## The sweep matches lsof's escaped form of the copy path

Measured under `LC_ALL=C` on macOS lsof 4.91 and Linux lsof 4.99.4, the
`n` field of a working directory prints each byte of its path as follows:

| Byte | Printed as |
|---|---|
| `\` (0x5c) | `\\` |
| 0x08, 0x09, 0x0a, 0x0c, 0x0d | `\b`, `\t`, `\n`, `\f`, `\r` |
| any other byte below 0x20 | `^` followed by the byte plus 0x40 (`^A`, `^[`, `^_`) |
| 0x20 to 0x7e, other than `\` | itself (a space prints as a space) |
| 0x7f | `\x7f` |
| 0x80 to 0xfe | `\xNN`, two lowercase hex digits |
| 0xff | `^?` on Linux; it cannot occur on macOS, whose APFS accepts only valid UTF-8 names |

Under a UTF-8 locale macOS prints valid UTF-8 as itself instead, which is
why the locale is fixed.

- `runner._lsof_name(path: str) -> Optional[str]` encodes
  `os.fsencode(path)` by the table and returns the result as a string, or
  `None` when the path holds a byte printed in caret form (any byte below
  0x20 other than the five escaped ones, or 0xff) or a `^`.
- `runner._cwds()` runs lsof with `{**os.environ, "LC_ALL": "C"}`. Under
  that locale its output is ASCII; it keeps decoding with
  `errors="surrogateescape"`.
- `runner.terminate_processes_in(root)` computes `real` as today (the
  parent resolved, the last component as spelled), then
  `name = _lsof_name(real)`. When `name` is `None`, it returns before any
  query. Otherwise it selects the PIDs whose `n` field equals `name` or
  starts with `name + "/"`, with every other condition unchanged: recorded
  by the `ps` snapshot, and not agy-hp's own PID.

A `/` in the path prints as itself, so the `name + "/"` rule still
separates the copy from a sibling such as `workspace-x`. Every backslash
is doubled and a path holding `^` gets no name, so the only way two
names print alike (a caret form and the literal `^X` text) is excluded.
If some lsof build prints a byte
differently from the table, the result is a missed match, as in 0.5.2,
not a wrong one.

## One liveness poll per wait

`runner._alive_among(procs: Mapping[int, str]) -> set[int]` returns the
PIDs of `procs` (PID to normalised start time) that are alive. It runs
`ps -o pid=,stat=,lstart= -p <PIDs joined by ",">` once, with `_ps_env()`
and no timeout, like the v1 re-reads. Measured on macOS and on Linux
procps-ng 4.0.4: `ps` exits 0 and lists the PIDs that exist, or exits 1
with no output when none of them does.

- Exit 0 with no stderr: a PID is alive when a line lists it with a
  start time equal to its entry in `procs` and a state that does not start
  with `Z`. A PID that is missing, listed with another start time, or a
  zombie is gone. A line whose PID field is not ASCII digits, or that
  names a PID not in `procs`, is ignored.
- Exit 1 with empty stdout and stderr: every PID is gone.
- Anything else (another exit code, exit 1 with output, stderr output, a
  signal death, an `OSError`): the query failed and the result is
  `set(procs)`.
- An empty `procs` returns an empty set without running `ps`.

The waits use it like this:

- `terminate_processes_in`: after the SIGTERM loop, `remaining =
  dict(selected)`; while `remaining` is non-empty and the 5 s deadline
  has not passed, `remaining = {pid: remaining[pid] for pid in
  _alive_among(remaining)}`, and the loop sleeps 0.1 s whenever something
  is left. Then `_signal_pid(pid, remaining[pid], SIGKILL)` for each PID
  in `remaining`. `_signal_pid` still re-reads that PID's start time
  first.
- `terminate_tree`: the same over the snapshotted tree, after the
  group SIGTERM and the per-PID SIGTERMs. Then the group SIGKILL, then
  `_signal_pid(pid, remaining[pid], SIGKILL)` for each PID left, then
  `proc.wait()`.
  The group signals and the order of the steps do not change.

The two waits are `_alive`'s only callers, so `_alive` is removed. A
process that dies at once now costs its SIGTERM re-read and a
share of one poll, and a wait over N processes costs one launch per slice
instead of up to N.

## Tidying

- Tests:
  - `_cwds` given a listing with a record whose PID field is `²` alone
    (with an `n` field naming the copy), followed by a valid record,
    returns only the valid record. This pins the ASCII check: without it
    `str.isdigit()` accepts `²`, `int()` raises, and the sweep's
    catch-all ends the whole sweep, so the existing tests, which expect
    nothing to be signalled, pass either way.
  - The probe-command cap test also asserts that the outside path is at
    least 80 characters.
- `commands_probes.COMMAND_LINE_LIMIT` and its comment move out from
  between `NETWORK_EXITS` and `TCP_ROUTES` to the block after
  `PROBE_NAME_RE`, ahead of the network constants.
- `plugins/agy-hp/commands/ask.md`: the bullet "Pass `--commands` as
  `--profile commands`: ..." moves to directly after "Pass the options
  before `--` in their original order. ...", with its text unchanged.

## Changes to existing specs

- Commands spec, "Leftover processes", step 2: lsof runs with
  `LC_ALL=C`, and the copy's path is compared in lsof's escaped form
  ("The sweep matches lsof's escaped form of the copy path" in this
  spec); when the path holds a byte lsof prints in caret form or a `^`,
  no query runs. Step 3: the 5 s wait polls with one batched `ps` per slice ("One
  liveness poll per wait").
- Commands spec, "Residual risk": a new item says that when the copy's
  path holds a byte lsof prints in caret form or a `^` (in practice a
  control character or a caret in the home directory or in the path the
  cache resolves to),
  the sweep does not run and a leftover process keeps running.
- V1 spec, "Process lifecycle", step 2: the wait polls the snapshotted
  PIDs with one batched `ps` per 0.1 s slice; the per-PID start-time
  re-read before each signal stays.
- V1 spec, outside its decisions, every phrase that counts two profiles
  names them:
  - The heading "Fixed ceiling (every profile, not caller-adjustable)"
    becomes "Fixed ceiling (`sealed` and `read-only`, not
    caller-adjustable)", and the commands spec's "Changes to existing
    specs" item that cites it is updated to the new heading.
  - "Residual risk": "No command execution, workspace file writing or
    MCP remains in either profile. Two capabilities remain in both
    profiles" becomes "... in the `sealed` or `read-only` profile. Two
    capabilities remain in both".
  - The link paragraph: "Neither profile lets agy create links" becomes
    "Neither `sealed` nor `read-only` lets agy create links".
  - "Why this is sound": "In both profiles agy cannot create, rename or
    write files" becomes "In `sealed` and `read-only` agy cannot create,
    rename or write files".
  - "Testing", overlay invariants item: "(Hypothesis over generated rule
    sets, every profile)" becomes "(Hypothesis over generated rule sets,
    `sealed` and `read-only`)". The `commands` overlay has its own deny
    list, empty `allow` and `ask` lists and `proceed-in-sandbox`, as the
    decision "Per-run overlay with three profiles" records, so the item's
    invariants hold only for the other two.
  - "Testing", CLI item: "in both profiles" becomes "in `sealed` and
    `read-only`".
  - The decisions "No shell commands in v1" and "Expand Read globs at
    launch" keep their wording: they record what was decided for v1.

## Testing

lsof and ps are stubbed with executables on `PATH`, as in
`tests/test_jobs.py` (`_fake_ps`) and `tests/test_workcopy.py`.

- `_lsof_name`:
  - a plain path is returned unchanged;
  - `\`, tab, newline, backspace, form feed, carriage return, DEL and
    `é` encode as `\\`, `\t`, `\n`, `\b`, `\f`, `\r`, `\x7f`, `\xc3\xa9`;
  - a path holding 0x01, 0x1b, 0x1f, 0xff or `^` returns `None`;
  - a Hypothesis property: for paths drawn from bytes outside the
    caret set and `^`, the encoding is injective (two different paths never
    encode alike) and the encoding of a path joined with `/` and a child
    starts with the parent's encoding plus `/`.
- The sweep:
  - with the copy under a directory whose name holds a backslash, a tab
    and `é`, a stubbed lsof printing the escaped name selects the PID;
  - a stubbed lsof printing the unescaped name selects nothing;
  - a directory literally named with the escaped text (for example the
    four characters `a\tb`) next to a copy whose path holds `a<TAB>b`
    is not selected;
  - with the copy under a directory whose name holds 0x01, or the
    literal text `^A`, neither ps nor lsof runs, and the copy is still
    removed;
  - against real lsof, a process left in a copy under a directory whose
    name holds a backslash, a tab and `é` is terminated and the copy is
    removed;
  - lsof sees `LC_ALL=C`;
  - the `²` listing above.
- `_alive_among`:
  - one launch answers several PIDs;
  - a PID that is missing, listed with another start time, or listed as
    a zombie is gone;
  - exit 1 with empty output returns an empty set;
  - exit 2, exit 1 with output, stderr output, a signal death and an
    `OSError` from launching `ps` each return every PID;
  - an empty mapping runs no `ps`;
  - a non-digit PID field and an unknown PID are ignored.
- The waits:
  - in the sweep and in `terminate_tree`, a process that exits on
    SIGTERM costs two `ps` launches after the snapshot (the SIGTERM
    re-read and one poll), counted on a stubbed `ps`; the snapshot query
    (`_snapshot_tree` or `_started_at`) and lsof are not counted;
  - a process that ignores SIGTERM still receives SIGKILL after the 5 s
    wait, in both;
  - a poll that fails keeps the wait going to the deadline, and SIGKILL
    is then sent only after a successful re-read.
- The existing sweep and lifecycle tests keep their assertions about
  which PIDs receive which signals; only their `ps` stubs and call counts
  change where the batched poll replaces `_alive`.

## Release

The slice ships as 0.5.3, a patch release: it fixes behaviour and adds no
interface. The version moves only through `vrzn -y bump patch`, which
updates the four locations configured in `[tool.vrzn]`; `vrzn get` then
shows 0.5.3 in all four. The bump comes after the full suite, mypy and
ruff pass outside the sandbox and a live `validate` from the repository
reports `"commands": true`; the plugin update and a Claude Code restart
follow it, then the manual acceptance below.

## Manual acceptance

1. With the installed shim and `AGY_BIN` set to the validated binary,
   `ask --commands` with a prompt that has agy run
   `nohup sleep 3017 > /dev/null 2>&1 &` in its copy returns an answer.
   The duration 3017 only marks the process. Afterwards the run
   directory has no `workspace`, and no `sleep 3017` process of this
   user is left (`ps -A -o pid=,command=`, outside the sandbox). This
   shows the sweep still finds the process with lsof under
   `LC_ALL=C`.

## Measurements and assumptions

- lsof's output in the table above was measured on 2026-11-21 and
  2026-11-22: macOS 26 with its bundled lsof 4.91, and an Ubuntu 26.04
  container with lsof 4.99.4, both under `LC_ALL=C`, with one process
  left in a directory per byte (every byte 0x80 to 0xff on Linux, a
  sample of multibyte UTF-8 characters on macOS).
- `ps -o pid=,stat=,lstart= -p <list>` was measured on the same macOS and
  on procps-ng 4.0.4: exit 0 listing the PIDs that exist, exit 1 with no
  output when none exists.
- Assumption: other lsof releases on supported platforms print names by
  the same rules; a release that differs only loses matches. Validate via
  the manual acceptance on each platform where agy-hp's `commands`
  profile is validated.
