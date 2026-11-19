# agy-hp companion: detached jobs, review context and a review schema

**Outcome:** implemented 2026-11-16 (2026-11-16-agy-hp-companion.md); 12 decisions under docs/hyperpowers/decisions/.

## Goal

Make agy-hp usable as a review companion by any caller: a skill, a script,
or a person at a terminal. A caller can start a review that outlives its
own command timeout, hand agy the context files a review needs, and get
the verdict back in one documented shape.

This spec extends the v1 spec
(`docs/hyperpowers/specs/2026-11-12-agy-hp-design.md`) and changes nothing
in it except where a section below says so. agy-hp stays agnostic about
its callers: it does not know about Codex, hyperpowers or any other
reviewer, and how a caller combines agy's verdict with anything else is
the caller's business.

## Global Constraints

Every v1 global constraint applies unchanged: read-only with no commands,
Python 3.9+ standard library only at runtime behind the `bin/agy-hp` shim,
the dev tooling (pytest, Hypothesis, ruff with `ruff format`,
`mypy --strict` over `lib/` and `tests/`, shellcheck), reST docstrings, no
secrets in the repository, the leak scan before every commit, and never
`--dangerously-skip-permissions` or caller-supplied agy flags.

Every v1 safety guarantee holds for background runs, because a background
run executes the same code path as a foreground one: the overlay and
launch self-check, the process lifecycle and watchdog, run-directory
safety, and the post-run read check.

## Decisions

- **Detached wrapper jobs.** Chosen: `--background` starts a second
  agy-hp process in its own session that runs the unchanged synchronous
  path, and the launcher exits after recording the job. Rejected: starting
  agy itself detached and classifying the run later from `events.jsonl`,
  because nothing would be alive to enforce the watchdog, terminate agy's
  process tree, or run the post-run read check before the answer is on
  disk; rejected: a long-lived broker daemon owning all jobs over a
  socket, because nothing here needs queueing and a broker adds stale
  sockets, sandbox reachability failures and a dead daemon holding job
  state.
- **A two-pipe launch handshake.** Chosen: the worker installs its signal
  handlers and claims the run directory with an exclusive `job.lock`,
  reports `ready`, and waits for `go`, which the launcher sends only after
  `job.json` is written; without `go` the worker exits without running
  agy. Rejected: recording the worker after an unsynchronised start,
  where a fast worker can finish before its start time is read and an
  early SIGTERM can reach a worker that still ignores it.
- **Cancel by request file.** Chosen: `cancel` creates `job.cancel` in the
  run directory and the worker, which owns agy, acts on it as on SIGTERM;
  `cancel` never signals a process, and a job that finishes before the
  worker sees the request keeps its own result. Rejected: signalling the worker's PID
  after checking its start time, because the check and the signal are not
  atomic, so a worker that exits in between can have its PID reused and
  `cancel` would terminate an unrelated process (macOS has no process
  handle to signal instead); rejected: a cross-process lock between
  `cancel` and result publication, which would only turn an accurate
  finished result into `interrupted`.
- **The job id is the run-directory name.** Chosen: a job is its run
  directory, `<UTC timestamp>-<8 hex>`, so jobs reuse the existing private
  directories, ownership checks and 7-day pruning. Rejected: a separate
  job store, which would need its own safety checks and pruning.
- **`job-result.json` is the job's result.** Chosen: in job mode the
  worker writes the exact object `--format json` would print to
  `job-result.json` atomically, and that file's presence is what makes a
  job done. Rejected: capturing the worker's stdout, which a reader can
  see half-written; rejected: reusing `result.json`, whose v1 meaning
  (written once the run directory exists, with run-specific rules on
  interrupt) differs from "the worker finished and reported".
- **Exit 7 means still running.** Chosen: a new status `running` with
  exit code 7, used by `result` for an unfinished job and by `wait` when
  its budget runs out. Rejected: reusing exit 4 (`timeout`), which already
  means agy itself timed out and was terminated.
- **`review --input` embeds context files.** Chosen: `review` gains the
  repeatable `--input FILE` that `ask` has, with the same wrapper read and
  Claude Read check. Rejected: callers building the diff themselves and
  passing it to `ask --sealed --input`, because that loses the hardened git
  invocation and the per-path Read check on diff paths; rejected: diff
  only, which leaves agy reviewing code without its requirements.
- **A shipped review schema with its own shape check.** Chosen:
  `--schema builtin:review` selects a schema agy-hp ships, and agy-hp
  checks the answer against that one shape with hand-written standard
  library code; a finding's `file` and `line` are optional keys. Rejected:
  leaving every caller to write a schema, which produces a different
  review shape per caller; rejected: general JSON Schema validation, which
  stays out of scope as in v1; rejected: nullable `file` and `line`, which
  agy 1.5.9's model backend refuses (measured, see the review schema
  section).
- **Default `--timeout` of 540 s.** Chosen: 540 s, so the agy phase
  (timeout plus the 30 s watchdog) ends within 570 s and a default
  foreground run normally fits a 600 s caller limit such as Claude Code's
  foreground Bash cap; callers that need a hard bound use `--background`.
  Rejected: keeping 600 s, where the agy phase alone can outlast the
  caller; rejected: one end-to-end deadline threaded through version
  detection, git and post-run work, which would change every phase's v1
  bounds when `--background` already gives callers a hard bound.
- **A fixed environment for `ps`.** Chosen: every `ps` call runs with
  `LC_ALL=C` and `TZ=UTC0`, so the launcher, the worker and later job
  subcommands read the same `pidStart` string for one process. Rejected:
  the caller's environment, where two processes with different locale or
  time zone settings print different start times for the same process
  and a live job reads as lost.
- **A failed `ps` means running.** Chosen: only a `ps` exit of 1 with
  empty output means the process is gone; any other failure (another exit
  code, a signal death, or an OSError) leaves the job reading as running.
  Rejected: treating every failed query as an absent process, which marks
  a live job lost when `ps` itself fails.
- **A malformed job id has its own reason.** Chosen: a job id that does
  not match `<UTC timestamp>-<8 hex>` is rejected as `usage-error` with the
  reason `not a job id: <id>` before any path is built from it. Rejected:
  reporting it as `no such job: <id>`, which hides that the id could never
  name a job.

## Detached jobs

### Launch

`ask` and `review` accept `--background`. With it, `--format` may be
omitted or `json` (either spelling, `--format json` or `--format=json`);
an explicit `--format text` is a `usage-error`.

The launcher checks argument syntax, the `--format` rule above, the
`--timeout` range, and that the caller did not pass the internal flags
`--job` or `--job-fds`. If stdout is closed, so the job id could not be
printed, the launcher writes one line to stderr, exits 2 and creates no
run directory.

It then runs the version gate. It resolves agy and runs the launch
self-check against the project's Claude rules before anything executes
agy, because those rules govern `agy --version` too. Then it reads the
version (the 10 s `agy --version` bound) and checks the floor and the
validated versions. A refusal prints the full v1 contract object with
`agyPath` and `agyVersion` when known and `runDir` null, and creates no
run directory:

- a blocked self-check or unreadable Claude settings is
  `blocked-by-claude` and exits 6;
- a missing binary is `not-installed`, and a version that cannot be read,
  is below the floor, or is not validated is `not-ready`; both exit 3.

A job for such an agy could only end in that refusal, and a caller would
spend a `wait` to learn it. A fingerprint that fails with an OSError (agy
replaces its binary while it updates), or a project top level that git
cannot report in time, proves nothing about the run, so the launch goes
ahead. The worker repeats the self-check and the gate, because agy and the
rules can change between launch and run.

Every other check belongs to the worker and arrives as the job's result:
reading `--input`, `--prompt-file` and `--schema` files, building the
prompt and applying the prompt cap, the review diff (including an empty
diff), and the repeated self-check and version gate.

The launcher then:

1. prunes old runs and creates the run directory with the v1 safety checks
   (`create_run_dir`); an unsafe run root is `error`, as in v1;
2. opens two pipes, `go` (launcher writes, worker reads) and `ready`
   (worker writes, launcher reads), and starts the worker:
   `sys.executable -I -c <the shim's bootstrap> <lib dir> <worker args>`,
   that is the interpreter the shim resolved with the same isolated
   bootstrap and `lib/` directory. The worker gets `start_new_session=True`,
   stdin from `/dev/null`, stdout and stderr appended to
   `<run dir>/job-stderr.txt` (created `0600`, exclusively), the
   launcher's environment and working directory unchanged, `close_fds=True`
   and `pass_fds` holding only its two pipe ends. A pipe end that lands on
   descriptor 0, 1 or 2 (because the caller closed stdin or stderr) is
   moved above 2 first, so setting up the worker's stdin, stdout and
   stderr cannot overwrite it. From this step until it prints, the
   launcher ignores SIGINT and SIGTERM;
3. waits up to 10 s for the line `ready` on the `ready` pipe;
4. reads the worker's start time with the `ps` query the runner uses for
   PID-reuse checks, run with a timeout (see "Launch bound"). The worker
   is blocked waiting for `go`, so it is alive and the start time is its
   own;
5. writes `<run dir>/job.json` atomically: `{"schema": 1, "jobId",
   "command": "ask"|"review", "pid", "pidStart", "createdAt"}`;
6. writes the line `go` to the `go` pipe and closes both pipes;
7. prints one JSON line, `{"status": "started", "exitCode": 0, "jobId",
   "runDir"}`, and exits 0. If that line cannot be written, the launcher
   first creates `job.cancel`, then points stdout at `/dev/null` (or drops
   it when `/dev/null` cannot be opened), names the job on stderr and
   exits 5.

**Worker arguments.** The launcher rewrites the caller's raw arguments.
Before the first `--` (or in all of them when there is none) it removes
every `--background`, every `--format X` pair and every `--format=X`, then
inserts `--format json --job <run dir> --job-fds <go fd>,<ready fd>`
immediately after the subcommand name. Arguments after `--` are passed
unchanged.

**Launch failure.** If any step from 2 to 6 fails (the worker cannot be
started, `ready` does not arrive in time, the `ready` pipe reaches
end-of-file, the `ps` query fails or times out, `job.json` cannot be
written, or writing `go` fails), the launcher closes both pipes, waits up
to 5 s for the worker to exit, sends SIGKILL if it has not, and waits up
to 5 s more to reap it. A worker still unreaped after that is reported in
the reason; it never received `go`, so it cannot start agy. The
launcher is the worker's parent and has not reaped it, so its PID cannot
have been reused and needs no start-time check. It removes `job.json` if
it wrote one, then prints the full v1 contract object with status
`error`, the reason, and `runDir` set, and exits 5. The worker never
received `go`, so agy never started.

**Launch bound.** Once the worker has been started, every step that can
block shares one 20 s launch deadline, measured on a monotonic clock: the
`ready` wait (at most 10 s of it), then the `ps` query (run with a timeout
of the remaining time, at most 5 s), then writing `job.json` and `go`.
Running out of the deadline is a launch failure. Cleanup after a failure
has its own fixed limit of 10 s (the two 5 s waits above). The version
gate runs before the worker starts and adds at most its 10 s version
read. The launcher therefore returns within 30 s of starting the worker, plus the local
filesystem calls that create the run directory and write `job.json`,
which v1 already treats as non-blocking. Writing `go` cannot block: the
pipe is empty and the line is 3 bytes.

### Worker

In job mode the worker, before anything else:

1. installs its SIGINT and SIGTERM handlers (the CLI's normal handlers);
2. checks `--job`: the directory must be a direct child of the run root,
   user-owned, a real directory, named to match the job id pattern below,
   and must hold no `job-result.json`;
3. claims the job by creating `<run dir>/job.lock` with
   `O_CREAT|O_EXCL|O_NOFOLLOW` and mode `0600`;
4. writes the line `ready` to the `ready` pipe;
5. reads one line from the `go` pipe.

Before step 3 the worker also checks `--job-fds`: two different open
pipe descriptors, `go` readable and `ready` writable; anything else exits
2 like a failure in steps 2 to 4, before `job.lock` exists, and a failed
read in step 5 counts as the launcher giving up.
A failure in steps 2 to 4 exits 2 without writing `job-result.json`, so a
second claimant (any process passing `--job` for a directory whose
`job.lock` exists) changes nothing. If step 5 reads anything other than
`go`, including end-of-file, the launcher has given up: the worker exits
2 without running agy or writing `job-result.json`. Because the job id is
printed only after `ready`, no caller can hold an id before the worker's
handlers are installed, so a SIGTERM sent by anyone holding the id cannot
reach a worker that would ignore it.

After `go`, the worker runs the v1 path unchanged (preflight and version
gate, Claude rule loading, input reads, the review diff, overlay
construction, the launch self-check, the process lifecycle,
classification, the post-run read check) with two differences:

- it uses the run directory named by `--job` instead of creating one, so
  `runDir` in its result is that directory even for failures that precede
  the agy run;
- where a foreground run prints its final JSON object, the worker writes
  it to `<run dir>/job-result.json` (temporary file and rename, `0600`).
  Every exit path that prints in the foreground writes this file,
  including `usage-error` from a worker-side check, `not-ready`, an empty
  review diff, `blocked-by-claude` and `interrupted`;
- it acts on a cancel request. The worker checks for `<run dir>/job.cancel`
  (with `lstat`, so any entry by that name counts) immediately before
  starting agy and on every 0.1 s slice of the runner's existing wait
  while agy runs. Finding it has exactly the effect of a SIGTERM recorded
  at that moment (v1 "Process lifecycle"): agy's tree is terminated if it
  was started, and the result is `interrupted` with exit 143, except that
  the reason is `the job was cancelled`. Before agy starts, a request takes
  effect only at that check, so the pre-run phases (bounded by their v1
  limits) finish first. A check that fails counts as no request, so agy
  is never left running without its wrapper and stays bounded by the
  watchdog. As in the wait, whichever of a signal and the request was
  recorded first decides the outcome: when the check before agy starts
  finds a request but a signal was recorded while it ran, the result
  reports that signal with the reason `the wrapper received signal N
  before agy started`, agy does not start, and the signal is not
  delivered a second time. A signal recorded during a check that finds
  no request is handled as before: agy starts and is terminated at once.

The review diff is built when the worker reaches that step, normally
within a second of launch, so it reflects the working tree at that moment.
Dropping run output after an interrupt or a late failure (v1 "Run
directory") never removes `job.json`, `job.lock`, `job.cancel`,
`job-result.json` or `job-stderr.txt`.

### Job records

A job id must match `^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$` exactly. Readers
open `job.json` and `job-result.json` with `O_NOFOLLOW`, and accept a file
only if it is a regular file owned by the current user with no group or
other permission bits, and at most 4 KiB (`job.json`) or 1 MiB
(`job-result.json`).

`job.json` is valid when it is a JSON object with exactly the keys
`schema` (the integer 1), `jobId` (equal to the directory name), `command`
(`"ask"` or `"review"`), `pid` (an integer greater than 1; a JSON boolean
is not an integer), `pidStart` (a non-empty string) and `createdAt` (a
string). A job whose directory is missing, or whose `job.json` is missing,
unreadable, rejected by the file checks or invalid, is not a job: every
job subcommand reports it as `usage-error` with the reason `no such job:
<id>` or `invalid job record: <id>`, and nothing is signalled. An id that
does not match the job id pattern is reported the same way with the reason
`not a job id: <id>`.

`job-result.json` is valid when it is a JSON object holding every v1
contract key, with `status` one of the v1 statuses and `exitCode` the
integer that status maps to.

For a valid job record, the job's state is total:

- `job-result.json` exists and is valid: `done`, with its stored result;
- `job-result.json` exists and is invalid or rejected by the file checks:
  `done`, with result status `error` and the reason `the job's result file
  is malformed`;
- `job-result.json` does not exist and the process `pid` is alive with the
  start time `pidStart`: `running`. Job subcommands read the start time
  with the same `ps` query run with a 5 s timeout; if that query fails or
  times out, the state is `running`, because `lost` is a final claim the
  reader cannot make without the start time;
- otherwise the reader checks for `job-result.json` once more (a worker
  that finished between the two reads is `done`), and if it is still
  absent the job is `lost`, with result status `error` and the reason
  `the job's wrapper exited without a result`.

### Job subcommands

Each prints exactly one JSON line on every exit path, whatever `--format`
says, as `preflight` and `validate` do. `status` and `wait` take one or
more job ids; `result` and `cancel` take exactly one.

`status` and `wait` always print an object with exactly the keys `status`,
`exitCode`, `reason` and `jobs`. `jobs` lists `{"jobId", "state",
"result"}` per job id in argument order, where `result` is the result
status for `done` and `lost` jobs and null for `running` ones. On a usage
error or an interrupt, `jobs` is empty.

- `agy-hp status JOB...` prints status `ok`, exit 0, reason null.
- `agy-hp wait JOB... [--timeout S]` polls every 0.5 s until no job is
  `running`, or until `S` seconds pass (default 540, range 1 to 86400). It
  prints status `ok` and exit 0 when no job is running, otherwise status
  `running`, exit 7, and a reason naming the budget.

`result` and `cancel` always print the full v1 contract object (every key
present), including for usage errors and interrupts, where the keys that
do not apply are null or empty.

- `agy-hp result JOB` prints the stored result for a `done` job exactly as
  written, and exits with its `exitCode`. A `done` job with a malformed
  result file and a `lost` job print status `error`, exit 5, the reason
  from "Job records", and `runDir` set. A `running` job prints status
  `running`, exit 7, and `runDir` set.
- `agy-hp cancel JOB`, for a `running` job, creates `<run dir>/job.cancel`
  with `O_CREAT|O_EXCL|O_NOFOLLOW` and mode `0600`; an existing entry by
  that name means a cancel was already requested, and `cancel` proceeds
  as if it had created it. `cancel` never signals any process. It then
  waits up to 15 s for the job to leave `running` and prints what `result`
  would print at that point. For a job it finds already `done` or `lost`
  it creates nothing and prints the `result` output.

Cancellation is a request, and a job that finishes first keeps its own
result. The worker stops looking for `job.cancel` once agy has exited, so
a request that lands during classification, the post-run read check or
result publication (or between `cancel`'s state check and its creating
the file) leaves the job's result unchanged, and `cancel` prints that
result. A `job.cancel` left in a finished job's directory has no effect.
No lock serialises the two: the job's own result is accurate in that
window, since agy has already finished, and every run is read-only.

A `running` result after `cancel` means the worker has not yet reached a
cancel check (it is still in a pre-run phase) or has not finished
terminating agy within 15 s. The caller can `wait` on the job. A `lost`
worker never reads the request, and its job stays `lost`.

**Interrupts.** SIGINT or SIGTERM received by a job subcommand ends it
with status `interrupted` (exit 130 or 143) in that subcommand's object
shape. For `status`, `wait` and `result`, and for `cancel` before it
creates `job.cancel`, the job is unchanged. Creating `job.cancel` is
`cancel`'s commit point: an interrupt after it stops the 15 s wait, and
the reason says `cancel was requested for job <id>; it may still be
terminating`.

### Contract changes

- New status `running`, exit code 7, added to the v1 status table. It
  appears only in the output of `result`, `wait` and `cancel`.
- New output objects: the launch line, and the `status`/`wait` object,
  both above. Launch failures and `result`/`cancel` output use the v1
  contract object.
- The v1 statement that `result.json` is written after an interrupt still
  holds; `job-result.json` is additional.

### Residual risk

- A worker killed with SIGKILL (or any end that skips its handlers) cannot
  terminate agy. agy then runs until its own `--print-timeout` expires, and
  the job is reported `lost`. A foreground run killed the same way has the
  same exposure in v1.
- Job records protect against accidents and stale state, not against
  another process running as the same user, which can already read and
  write everything under `~/.cache/agy-hp`.
- There is no limit on concurrent jobs. Each job is one agy process with
  the same overlay a foreground run would have.

## Review context: `review --input`

`review` gains the repeatable `--input FILE` from `ask`. Each file is read
with the existing bounded wrapper read and passes the same Claude Read
check, so a file matching a Claude read rule ends the run
`blocked-by-claude` before agy starts. Each file is embedded under a
`### <path>` header. The prompt order is: the review instructions and
focus, then the inputs in argument order, then the diff.

The 100 KiB prompt cap covers the whole prompt. When `review` exceeds it,
the `usage-error` reason names both remedies: a closer `--base`, or fewer
or smaller inputs.

## The shipped review schema: `--schema builtin:review`

`--schema builtin:review`, accepted by `ask` and `review`, selects a schema
shipped in the package. Any other `--schema` value is a path, as in v1, so
a file named `builtin:review` is passed as `./builtin:review`. The schema
is snapshotted to `<run dir>/schema.json` and passed with `--json-schema`,
as v1 does for caller schemas.

The shape:

| Key | Type |
|---|---|
| `verdict` | `"approve"` or `"needs-attention"` |
| `findings` | array of finding objects |
| `summary` | string |

Each finding object has the required keys `severity` (`"critical"`,
`"high"`, `"medium"` or `"low"`), `title` (string), `issue` (string) and
`recommendation` (string), and the optional keys `file` (string) and
`line` (integer of 1 or more), which are omitted when a finding has no
location. Neither the top-level object nor a finding object has other
keys. The shipped JSON Schema uses only `type`, `properties`, `required`,
`items`, `enum`, `minimum` and `additionalProperties: false`.

Measured on agy 1.5.9 (2026-11-16): a schema whose `line` had type
`["integer", "null"]` was rejected by the model backend with `INVALID_ARGUMENT
(code 400)` ("schema didn't specify the schema type field") before any
answer; the same schema with `file` and `line` optional instead of nullable
was accepted, and the answer followed it, omitting both keys for a finding
with no location. v1 classifies that backend rejection as `not-ready`,
because it matches agy's model-error signature; the shipped schema avoids
it, and that classification is unchanged here.

After a run with this schema, agy-hp parses the final answer and checks it
against the shape, in this fixed order, reporting the first failure:

1. the answer is a JSON object;
2. missing top-level keys, in the order `verdict`, `findings`, `summary`;
3. extra top-level keys, in sorted order;
4. `verdict` is one of its two values;
5. `findings` is an array;
6. each finding, in index order: it is an object; missing required keys
   in the order `severity`, `title`, `issue`, `recommendation`; extra keys
   in sorted order; then the value of each present key in the order
   `severity`, `title`, `file`, `line`, `issue`, `recommendation` (a JSON
   boolean is not an integer);
7. `summary` is a string.

A failure makes the run `error` with the reason `answer does not match the
review schema: <problem> at <JSON path>`, for example `$.findings[2].line`.
The check applies only to `builtin:review`; caller-supplied schemas keep
the v1 rule (the final answer must parse as a JSON object).

The answer reaches the caller as in v1: in `text` when it is 8 KiB or
smaller, otherwise through `resultPath`.

## Timeouts

The default `--timeout` for `ask` and `review` becomes 540 s; the range
stays 1 to 86400 s. The wrapper watchdog stays at timeout plus 30 s, so
with the default the agy phase of a run ends within 570 s. `wait --timeout`
defaults to 540 s for the same reason.

This bounds the agy phase, not the whole command. The phases before it
keep their v1 bounds (version detection 10 s, each review git call 60 s)
and normally finish within a second, so a default foreground run normally
ends well inside a 600 s caller limit; a hung git call or binary can still
push it past. A caller that needs a hard bound on its own command uses
`--background`: the launcher returns within 30 s of starting the worker
(see "Launch bound"), and `wait --timeout` bounds each wait.

The `--help` text for `--timeout` says the default is sized for a 600 s
caller limit and that longer runs, or callers that need a hard bound,
should use `--background`. The slash commands do not change: they stay
foreground.

## Testing

Offline tests use the fake agy from `tests/conftest.py` with an isolated
HOME, as in v1.

- **Jobs.** A background `ask` and a background `review` each print the
  launch line and later return, through `result`, an object equal to the
  foreground run's apart from `runDir` and `resultPath`. `status` and
  `wait` report `running` and then `done`; `wait` exits 7 when its budget
  runs out against a slow fake agy. `cancel` during the agy run produces
  `interrupted` with the reason `the job was cancelled` and leaves no agy
  process; a `job.cancel` present before agy starts produces the same
  result without agy starting. `cancel` sends no signal to any process
  (checked by a worker whose SIGTERM handler records any delivery), and on
  a `done` or `lost` job creates nothing. An interrupt delivered to
  `cancel` before it creates `job.cancel` leaves the job running; one
  delivered after reports the commit-point reason. A `job.cancel`
  created after the fake agy has exited (held at a barrier before result
  publication) leaves the job's own result, and `cancel` prints it. A worker killed with SIGKILL is
  `lost`, and `result` reports `error`. Malformed ids (`../x`, an absolute
  path, a near-miss of the pattern) and a well-formed id with no directory
  are `usage-error`. A pre-run failure in the worker (`not-ready`, an empty
  review diff, an unreadable `--input`) arrives as the job's result. An
  interrupt leaves `job.json`, `job.lock`, `job.cancel`, `job-result.json`
  and `job-stderr.txt` while dropping the other run files.
- **Launch protocol.** The launch line is printed only after `job.json`
  exists. Each launch failure (worker cannot start, no `ready` within the
  wait, `ready` end-of-file, failed `ps` query, failed `job.json` write)
  ends with the worker reaped, no agy started, no `job.json` left and an
  `error` object. A worker whose `go` pipe reaches end-of-file exits
  without running agy. A second worker given `--job` for a claimed
  directory exits 2 and changes no file. `--job` naming a directory
  outside the run root, a non-matching name, or a directory with a
  `job-result.json` is rejected. A launch-time `ps` query that hangs (a
  fake `ps` that sleeps) makes the launch fail within the 20 s deadline,
  with the worker reaped and no `job.json` left.
- **Bounded `ps` in job subcommands.** For an already-launched running
  job, a `ps` query that hangs or fails makes `status` report `running`
  (never `lost`) within its 5 s timeout.
- **Job records.** A `job.json` with a missing key, an extra key, a wrong
  type, a boolean `pid`, a `jobId` that differs from the directory, a
  symlink, a group-readable mode or an oversized file is `invalid job
  record`, and `cancel` creates nothing. A malformed `job-result.json` gives
  `done` with `error`.
- **Arguments.** `--background` with omitted `--format`, `--format json`
  and `--format=json` launches; `--format text` and `--format=text` are
  `usage-error`; the worker argument rewrite handles both spellings,
  repeated flags, and `--format` or `--background` appearing as prompt
  text after `--`, which is left unchanged.
- **`review --input`.** The input is embedded under its header between the
  focus and the diff; a file matching a Claude read rule gives
  `blocked-by-claude`; the prompt cap counts the inputs, and its reason
  names both remedies.
- **`builtin:review`.** A conforming answer is `ok`, with and without the
  optional `file` and `line`; a missing key, an extra key, a bad enum
  value, a wrong type, a boolean `line` and a `line` of 0 each give
  `error` with the JSON path in the reason; when an answer has several
  problems, the reason names the first in the fixed order;
  `./builtin:review` is read as a path. Hypothesis generates conforming
  objects (all accepted) and single mutations of them (all rejected).
- **Timeouts.** `ask`, `review` and `wait` default to 540; the one-day cap
  is unchanged.
- **Live** (`AGY_HP_LIVE=1`, via `scripts/live-tests`): one background
  `review --input <file> --schema builtin:review` whose result passes the
  shape check, and one `cancel` of a background `ask` that ends
  `interrupted` with no agy process left.
- **Manual acceptance.** From Claude Code, a background launch through the
  shim survives the end of the Bash call that started it, and a later
  `result` call returns its result.

## Assumptions

- Assumption: a worker started with `start_new_session=True` from a
  Claude Code Bash call keeps running after that call returns, validate
  via the manual acceptance check. If it does not, implementation stops
  and returns to this spec.

## Out of scope

Everything out of scope for v1, plus: a broker or queue, a concurrency
limit, resuming or continuing a finished job, streaming partial output
while a job runs, reclassifying a model-backend schema rejection (now
`not-ready`, see the review schema section), and anything specific to a
particular caller.
