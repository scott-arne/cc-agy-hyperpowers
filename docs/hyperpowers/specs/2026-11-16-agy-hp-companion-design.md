# agy-hp companion: detached jobs, review context and a review schema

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
  library code. Rejected: leaving every caller to write a schema, which
  produces a different review shape per caller; rejected: general JSON
  Schema validation, which stays out of scope as in v1.
- **Default `--timeout` of 540 s.** Chosen: 540 s, so the timeout plus the
  30 s watchdog ends within a 600 s caller limit such as Claude Code's
  foreground Bash cap; longer runs use `--background`. Rejected: keeping
  600 s, where a default run can outlast its caller and be killed before
  reporting.

## Detached jobs

### Launch

`ask` and `review` accept `--background`. Output from a background launch
is always JSON; `--background` together with `--format text` is a
`usage-error`.

The launcher:

1. parses and checks the arguments exactly as a foreground run does, so a
   usage error still exits 2 before anything starts;
2. prunes old runs and creates the run directory with the v1 safety checks
   (`create_run_dir`); an unsafe run root is `error`, as in v1;
3. starts the worker: `sys.executable -I -c <the shim's bootstrap>
   <lib dir> ...`, that is the interpreter the shim resolved, with the
   same isolated bootstrap and `lib/` directory the shim passes, and with
   the caller's arguments minus `--background`, `--format` forced to
   `json`, and the internal flag `--job <run dir>`. The worker
   runs with `start_new_session=True`, stdin from `/dev/null`, stdout and
   stderr appended to `<run dir>/job-stderr.txt` (created `0600`,
   exclusively), the launcher's environment and working directory
   unchanged, and `close_fds=True`;
4. reads the worker's start time with the same `ps` query the runner uses
   for PID-reuse checks, and writes `<run dir>/job.json` atomically:
   `{"schema": 1, "jobId", "command": "ask"|"review", "pid", "pidStart",
   "createdAt"}`;
5. prints one JSON line, `{"status": "started", "exitCode": 0, "jobId",
   "runDir"}`, and exits 0.

The job id is printed only after `job.json` exists, so no caller can hold
an id whose record is missing. From step 3 until it has printed, the
launcher ignores SIGINT and SIGTERM, so a signal cannot leave a running
worker whose id nobody received. If starting the worker or writing
`job.json` fails, the launcher sends SIGTERM to any worker it started
(after the start-time check), reports `error` with the reason, and exits 5.

`--job` is internal: the CLI rejects it as a `usage-error` unless it
names an existing, user-owned run directory under the run root whose name
matches the job id pattern and which holds no `job-result.json` yet. It is
not documented in `--help`.

### Worker

The worker runs the v1 path unchanged (preflight and version gate, Claude
rule loading, the review diff, overlay construction, the launch
self-check, the process lifecycle, classification, the post-run read
check) with two differences:

- it uses the run directory named by `--job` instead of creating one, so
  `runDir` in its result is that directory even for failures that precede
  the agy run;
- where a foreground run prints its final JSON object, the worker writes
  it to `<run dir>/job-result.json` (temporary file and rename, `0600`).
  Every exit path that prints in the foreground writes this file,
  including `usage-error`, `not-ready`, an empty review diff,
  `blocked-by-claude` and `interrupted`.

The review diff is built when the worker reaches that step, normally
within a second of launch, so it reflects the working tree at that moment.
Dropping run output after an interrupt or a late failure (v1 "Run
directory") never removes `job.json`, `job-result.json` or
`job-stderr.txt`.

### Job subcommands

Each takes one or more job ids (`result` and `cancel` take exactly one).
A job id must match `^[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$` exactly; anything
else, including a path, is a `usage-error`. A well-formed id whose
directory or `job.json` is missing, unreadable, not user-owned or of
another schema is a `usage-error` with the reason `no such job: <id>`.
Every job subcommand prints exactly one JSON line on every exit path,
whatever `--format` says, as `preflight` and `validate` do. A usage error
prints `{"status": "usage-error", "exitCode": 2, "reason"}` and exits 2.

A job's state is:

- `done` when `job-result.json` exists and parses as a JSON object;
- `running` when it does not, and the process `pid` is alive with the
  start time `pidStart`;
- `lost` when it does not, and `pid` is gone or now has a different start
  time. Before reporting `lost`, the reader checks for `job-result.json`
  once more, so a worker that finished between the two reads is `done`.

Subcommands:

- `agy-hp status JOB...` prints `{"status": "ok", "exitCode": 0, "jobs":
  [{"jobId", "state", "result": <the job's result status or null>}]}` and
  exits 0. `result` is the stored status for `done`, `error` for `lost`,
  and null for `running`.
- `agy-hp wait JOB... [--timeout S]` polls every 0.5 s until no job is
  `running`, or until `S` seconds pass (default 540, range 1 to 86400). It
  prints the `status` object; `status` and `exitCode` are `ok`/0 when no
  job is running, otherwise `running`/7.
- `agy-hp result JOB` prints the stored result object for a `done` job,
  exactly as written (its `exitCode` is the job's), and exits with that
  code. For a `running` job it prints a full contract object with status
  `running`, exit code 7, `runDir` set and every other nullable key null.
  For a `lost` job it prints status `error`, exit 5, reason `the job's
  wrapper exited without a result`, and `runDir` set.
- `agy-hp cancel JOB` sends SIGTERM to `pid` only if the job is `running`
  and the start time still matches immediately before the signal. The
  worker's existing handler terminates agy and records `interrupted`.
  `cancel` then waits up to 15 s for the job to leave `running` and prints
  what `result` would print at that point. On a job that is already `done`
  or `lost` it sends nothing and prints the `result` output.

A `running` result after `cancel` means the worker has not finished
terminating agy within 15 s. The caller can `wait` on the job.

SIGINT or SIGTERM received by `status`, `wait`, `result` or `cancel` ends
that subcommand with status `interrupted` (130 or 143) in the same
one-line object shape and never signals or changes the job. Only `cancel`
signals a worker.

### Contract changes

- New status `running`, exit code 7, added to the v1 status table. It
  appears only in the output of `result`, `wait` and `cancel`.
- New output objects: the launch line, and the `status`/`wait` object,
  both above.
- The v1 statement that `result.json` is written after an interrupt still
  holds; `job-result.json` is additional.

### Residual risk

- A worker killed with SIGKILL (or any end that skips its handlers) cannot
  terminate agy. agy then runs until its own `--print-timeout` expires, and
  the job is reported `lost`. A foreground run killed the same way has the
  same exposure in v1.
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

Each finding object has `severity` (`"critical"`, `"high"`, `"medium"` or
`"low"`), `title` (string), `file` (string or null), `line` (integer of 1
or more, or null), `issue` (string) and `recommendation` (string). Both
the top-level object and finding objects have no other keys.

After a run with this schema, agy-hp parses the final answer and checks
it against the shape: every required key present, no extra keys, each
enum value allowed, and each type as listed (a JSON boolean is not an
integer). A mismatch makes the run `error` with the reason `answer does
not match the review schema: <first problem, with its JSON path>`. The
check applies only to `builtin:review`; caller-supplied schemas keep the
v1 rule (the final answer must parse as a JSON object).

The answer reaches the caller as in v1: in `text` when it is 8 KiB or
smaller, otherwise through `resultPath`.

## Timeouts

The default `--timeout` for `ask` and `review` becomes 540 s; the range
stays 1 to 86400 s. The wrapper watchdog stays at timeout plus 30 s, so a
default run ends within 570 s. `wait --timeout` defaults to 540 s for the
same reason.

The `--help` text for `--timeout` says the default fits a 600 s caller
limit and that longer runs should use `--background`. The slash commands
do not change: they stay foreground, and their default runs now fit
Claude Code's 600 s Bash limit.

## Testing

Offline tests use the fake agy from `tests/conftest.py` with an isolated
HOME, as in v1.

- **Jobs.** A background `ask` and a background `review` each print the
  launch line and later return, through `result`, an object equal to the
  foreground run's apart from `runDir` and `resultPath`. `status` and
  `wait` report `running` and then `done`; `wait` exits 7 when its budget
  runs out against a slow fake agy. `cancel` produces `interrupted` and
  leaves no agy process. `cancel` with a `pidStart` that does not match
  sends no signal. A worker killed with SIGKILL is `lost`, and `result`
  reports `error`. Malformed ids (`../x`, an absolute path, a near-miss of
  the pattern) and a well-formed id with no directory are `usage-error`.
  A pre-run failure in the worker (`not-ready`, an empty review diff)
  arrives as the job's result. An interrupt leaves `job.json`,
  `job-result.json` and `job-stderr.txt` while dropping the other run
  files. The launch line is printed only after `job.json` exists.
  `--background --format text` is a `usage-error`. `--job` naming a
  directory outside the run root, a non-matching name, or a directory with
  a `job-result.json` is rejected.
- **`review --input`.** The input is embedded under its header between the
  focus and the diff; a file matching a Claude read rule gives
  `blocked-by-claude`; the prompt cap counts the inputs, and its reason
  names both remedies.
- **`builtin:review`.** A conforming answer is `ok`; a missing key, an
  extra key, a bad enum value, a wrong type, a boolean `line` and a `line`
  of 0 each give `error` with the JSON path in the reason; `./builtin:review`
  is read as a path. Hypothesis generates conforming objects (all accepted)
  and single mutations of them (all rejected).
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
  via the manual acceptance check.
- Assumption: agy accepts the `builtin:review` schema, including its enums
  and its string-or-null and integer-or-null types, and returns answers
  that follow it, validate via the live background review. If agy rejects
  the nullable types, `file` and `line` become optional keys that are
  omitted when they do not apply, and the shape check changes to match.

## Out of scope

Everything out of scope for v1, plus: a broker or queue, a concurrency
limit, resuming or continuing a finished job, streaming partial output
while a job runs, and anything specific to a particular caller.
