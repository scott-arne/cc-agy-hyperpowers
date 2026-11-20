# agy-hp follow-ups: patch releases of agy without a release, a longer stuck diagnosis

**Outcome:** implemented 2026-11-18 (2026-11-18-agy-hp-followups.md); 4 decisions under docs/hyperpowers/decisions/.

## Goal

Two problems surfaced during the 0.3.x acceptance run:

1. agy updates itself (1.5.8, 1.5.9 and 1.5.10 within a week), and each
   new version leaves agy-hp `not-ready` until an agy-hp release pins the
   version's tool inventory. `agy-hp validate` cannot help, because a
   version with no pinned table cannot be validated.
2. The `stuck` trigger runs its diagnosis `ask` in the foreground, where
   Claude Code's Bash tool caps a call at 600 s. In acceptance check 4 the
   read-only diagnosis spent its whole 540 s budget reading the repository
   and returned nothing.

This spec lets a patch release of agy be validated by the user with
`agy-hp validate`, without an agy-hp release, and moves the `stuck`
diagnosis to a background job with a longer budget. It extends the v1 spec
(`docs/hyperpowers/specs/2026-11-12-agy-hp-design.md`) and the triggers
spec (`docs/hyperpowers/specs/2026-11-16-agy-hp-triggers-design.md`) and
changes nothing in them except where a section below says so.

## Global Constraints

Every v1, companion and triggers global constraint applies unchanged:
read-only with no commands, Python 3.9+ standard library only at runtime
behind the `bin/agy-hp` shim, the dev tooling (pytest, Hypothesis, ruff
with `ruff format`, `mypy --strict` over `lib/` and `tests/`, shellcheck),
reST docstrings, no secrets in the repository, the leak scan before every
commit, and never `--dangerously-skip-permissions` or caller-supplied agy
flags. agy-hp never edits Claude Code settings files.

## Decisions

- **Patch releases borrow the newest pinned tool inventory.** Chosen: when
  `agy-hp validate` runs on a version with no pinned tool table, the
  inventory check compares the probe runs against the table of the newest
  pinned version, provided the version under validation is newer than it
  and has the same major and minor numbers; the comparison is the existing
  exact one, and the blocking deny probes still run on the binary.
  Rejected: agy-hp starting validation by itself on the first preflight or
  run that meets an unknown version, because the first trigger call after
  an update would stall for minutes and spend agy quota inside a session
  the user did not ask for, and it needs locking and a cached failure
  state; rejected: borrowing across minor and major versions, because a
  release that keeps every tool name but starts offering a tool marked
  `not-offered`, or changes the syntax of an unprobed deny (`read_url`,
  `mcp`, `execute_url`), would pass validation silently, and minor and
  major releases are where that is most likely; rejected: keeping the
  rule that a version with no pinned table cannot be validated, because
  every agy patch release then needs an agy-hp release. The v1 decision
  "Blocking version gate" stands: a run still needs a binary whose deny
  rules passed the probes.
- **The stuck diagnosis runs as a background job with a 990 s budget.**
  Chosen: the `stuck` procedure starts `ask --background --timeout 990`,
  waits for it with at most two `wait --timeout 540` calls, treats a first
  wait that reports the job still running as no failure, and cancels it as
  a failed call if it is still running after the second. Rejected:
  keeping the foreground `ask`, because the Bash tool caps a foreground
  call at 600 s and check 4 timed out at 540 s; rejected: a background job
  with the default 540 s budget, because it lets Claude work in parallel
  but gives agy no more time.
- **Every review mode reads one private copy of the index.** Chosen:
  `agy-hp review` reads the index through one private copy in every
  mode, not only with `--staged`; the copy is streamed in chunks and
  keeps the index's modification time. Rejected: reading the live index
  outside staged mode, because a file staged after the scans that would
  exclude it then joins `git diff HEAD`; rejected: a copy with a fresh
  modification time, because git's racy-clean check compares each
  entry's time with the index file's, so a same-size edit made in the
  second of the last index write would vanish from the diff; rejected:
  reading the whole index into memory before writing the copy, because
  an index near the 1 GiB cap is then held whole.
- **The plugin manifest names its author.** Chosen: `plugin.json`
  carries `"author": { "name": "Scott Arne Johnson" }`. Rejected: no
  author field, because `claude plugin validate` warns about it.

## Patch releases borrow the newest pinned tool inventory

This section replaces the last sentence of the v1 spec's "Tool inventory"
paragraph ("A version with no pinned table cannot be validated.") and the
clause "a version without a pinned table cannot be validated" in the v1
spec's "Caches and version gating" testing item, which becomes the
borrowing cases listed under Testing below.

`probes.inventory_outcome(version, census)` chooses the table to compare
against:

- If `locate.TOOL_INVENTORY` has a table for `version`, that table, as
  today.
- Otherwise, let `newest` be the pinned version that sorts highest under
  `locate.parse_version`. The table of `newest` is used when
  `parse_version(version) > parse_version(newest)` and the first two
  components of both are equal.
- Otherwise the check fails. A version older than or equal to `newest`
  keeps today's reason, `no pinned tool inventory for agy <version>`. A
  newer version outside the series fails with `agy <version> has no
  pinned tool inventory and is outside the <major>.<minor> series of agy
  <newest>, the newest pinned version`.

The comparison itself is unchanged: every probe run reports an `init`
event, the runs agree, the agreed set equals the chosen table's names, and
every `tool_name` seen is in the table or model-facing. A pass against a
borrowed table reports the detail `matches the pinned inventory of agy
<newest>` in place of `passed`; a mismatch reports the existing `tool
inventory changed; ...` reason.

Nothing else changes. `validate` records the binary in
`validated-versions.json` with the existing record format.
`SUPPORTED_VERSIONS` still lists only versions pinned in code after a
census. The preflight `not-ready` reason for an unvalidated version still
names `agy-hp validate`. The post-run read check already classifies tools
through every pinned table together, so a borrowed table needs no runtime
lookup.

Residual risk: a patch release that keeps every tool name but changes what
a tool does passes validation when the change is outside the probed read,
write and command denies. A pinned version had a census and the full live
suite behind it; a borrowed one has only the blocking probes and the
inventory comparison. The user accepted this for patch releases.

## The stuck diagnosis runs as a background job

This section replaces the `stuck` paragraph of the triggers spec's
"Trigger procedures" section and the matching text in
`plugins/agy-hp/lib/agy_hp/session_context.py`, and adds an exception to
the common failure rule there.

- **stuck.** After two failed attempts to fix the same bug (a fix was
  applied and the failure remains), compose a prompt holding the symptom,
  the exact error, each attempt and why it failed, and the relevant file
  paths, and asking for a diagnosis rather than a patch. Start
  `<shim> ask --profile commands --background --timeout 990 -- '<prompt>'`
  (the `commands` profile: agy works in a sandboxed copy of the repository
  and can run its tests there). Keep investigating while it runs, then
  run `<shim> wait --timeout 540 <jobId>`. The first wait
  reporting status `running` is not a failed call: wait once more the
  same way. If the second wait also reports `running`, run
  `<shim> cancel <jobId>` and treat it as a failed call. Otherwise run
  `<shim> result <jobId>` and treat the answer as a hypothesis to test.

The common failure rule ("When a call fails (any status other than `ok`,
`denied` or `started`) ...") gains a second exception, written into the
same rule so the two cannot be read apart: the first `wait` of a stuck
diagnosis that reports `running` is not a failure; the stuck procedure
says what follows. The rule already treats `started`, the launch result,
as success.

The quoting rule shared with `design` is unchanged. The budget leaves
room in the waits rather than promising a whole-job bound. The agy phase
ends within the timeout plus `WATCHDOG_GRACE_S` (30 s), at 1020 s, leaving
60 s of the 1080 s of two waits for the worker's preparation (Claude rule
loading, prompt building, the read-glob expansion) and its result
publication. Those normally take a second or two but share no deadline:
the companion spec's "Timeouts" section bounds only the agy phase, and its
cancel contract says a `cancel` during a pre-run phase can still report
`running`. Neither changes here. Whatever the second wait or the `cancel`
reports, a stuck diagnosis that has not finished after the second wait is
a failed call, so Claude never waits a third time. Each call stays under
the 600 s Bash cap that the common rules set.

## Testing

- `inventory_outcome`: an unpinned 1.5.11 whose runs match the 1.5.10
  table passes with the borrowed-table detail; 1.5.11 with an added tool,
  a removed tool, or an unknown `tool_name` fails with the changed-inventory
  reason; matching 1.6.0 and 2.0.0 fail with the outside-the-series reason;
  1.5.7 fails with the no-table reason; a pinned version behaves as before.
- `validate_binary` through the fake agy reporting version 1.5.11 records
  the binary, and a following preflight is `ok`.
- `session_context`: the stuck paragraph names
  `ask --background --timeout 990 -- '<prompt>'`,
  `wait --timeout 540 <jobId>`, `cancel <jobId>` and `result <jobId>`, in
  that order, and says the first wait reporting `running` is not a failed
  call; the common failure rule carries the matching exception.
- `session_context` defines the stuck timeout and the wait timeout as
  constants used to build the text, and a test ties them to the code: the
  stuck timeout plus `runner.WATCHDOG_GRACE_S` leaves at least 60 s of two
  waits, and the wait timeout is at most `runner.DEFAULT_TIMEOUT_S`
  (540 s, sized for the 600 s Bash cap), so changing either constant fails
  a test rather than a session.

## Manual acceptance

1. With a throwaway `AGY_BIN` wrapper that reports version 1.5.99 and
   otherwise runs the installed agy, `agy-hp validate` passes and reports
   `matches the pinned inventory of agy 1.5.10`, and preflight is then
   `ok`. Before it, `~/.cache/agy-hp/validated-versions.json` is copied
   aside (or noted as absent); afterwards, with no other `validate`
   running, the copy is restored (or the file removed) and the wrapper
   deleted, so only the wrapper's record goes away.
2. In a session with only the `stuck` trigger on, a stuck diagnosis
   starts in the background, is waited for, and its result is fetched and
   treated as a hypothesis.
