# agy-hp commands profile: agy runs commands in a sandboxed copy of the repository

**Outcome:** implemented 2026-11-20 (2026-11-19-agy-hp-commands.md); 11 decisions under docs/hyperpowers/decisions/.

## Goal

In the second acceptance run of the `stuck` trigger, agy's read-only
diagnosis tried `find` and `python3 -m unittest -v`; both were denied, and
agy diagnosed the bug by reading files alone. agy-hp has denied every shell
command since v1, because the wrapper runs outside any OS sandbox and an
allowlist cannot stop options such as `sort -o FILE` from writing files.

agy now ships a terminal sandbox (`--sandbox`) that confines the commands
agy runs. This spec adds a third profile, `commands`, in which agy works in
a throwaway copy of the repository and may run shell commands there, with
agy's sandbox, narrowed by the overlay's read denies, keeping every write
inside the copy and every read inside the copy and the system's own
paths. The real repository stays untouched. The `stuck` diagnosis
switches to this profile.

The spike that measured agy's sandbox found two limits this spec accepts:
tools installed under the home directory (uv-managed Pythons, micromamba
environments, `~/.local/bin`) cannot run, and commands have no network. In
a project whose tests need a uv virtual environment, agy can search and
read the copy but cannot run the tests.

This spec extends the v1 spec
(`docs/hyperpowers/specs/2026-11-12-agy-hp-design.md`), the companion spec
(`docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md`), the
triggers spec (`docs/hyperpowers/specs/2026-11-16-agy-hp-triggers-design.md`)
and the follow-ups spec
(`docs/hyperpowers/specs/2026-11-18-agy-hp-followups-design.md`), and
changes nothing in them except where a section below says so.

## Global Constraints

Every v1, companion, triggers and follow-ups global constraint applies,
with one change: "read-only with no commands" becomes "agy never modifies
the user's repository; shell commands run only in the `commands` profile,
inside its copy". Unchanged: Python 3.9+ standard library only at runtime
behind the `bin/agy-hp` shim; the dev tooling (pytest, Hypothesis, ruff
with `ruff format`, `mypy --strict` over `lib/` and `tests/`, shellcheck);
reST docstrings; no secrets in the repository; the leak scan before every
commit; never `--dangerously-skip-permissions` or caller-supplied agy
flags; agy-hp never edits Claude Code settings files.

## Decisions

- **A `commands` profile that runs agy in a sandboxed copy.** Chosen: a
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
- **Per-run overlay with three profiles.** Chosen: the wrapper still builds
  one `--settings` overlay per run; `sealed` and `read-only` are unchanged
  (a fixed ceiling plus Claude's deny and ask rules translated to agy
  denies, `toolPermission: "request-review"`, no `allow` or `ask` key);
  `commands` sets `toolPermission: "proceed-in-sandbox"`, empty `allow` and
  `ask` lists, and the deny list in "Launch" below. Rejected: an ACP broker
  that approves each tool call live, for the v1 reasons (a JSON-RPC client,
  recovery logic and unverified ACP permission semantics); rejected:
  leaving the user's `ask` list in place for `commands`, because an overlay
  list replaces the user's list and without one the user's ask rules make
  headless agy deny `python3`, `pytest`, `find`, `make` and `uv`; rejected:
  leaving the user's `allow` list in place, because with it a
  `BypassSandbox` request was soft-denied with no trace in stream-json,
  while with an empty list it is an ERROR step agy-hp reports.
  Supersedes: docs/hyperpowers/decisions/2026-11-12-per-run-settings-overlay-with-two-profiles.md
- **The stuck diagnosis uses the `commands` profile.** Chosen: the `stuck`
  procedure starts `ask --profile commands --background --timeout 990`, and
  `/agy-hp:ask` gains `--commands`. Rejected: offering the profile only to
  explicit callers, because the trigger is where the acceptance run hit the
  limit; rejected: `review --profile commands` in this slice, because
  `review` is sealed by default and gets its context from the diff.
- **The copy is the working tree without `.git`, filtered by Claude's Read
  rules.** Chosen: tracked files with their working-tree content plus
  untracked files that are not ignored, never a file a Claude `Read` deny,
  ask or `denyRead` rule covers, at most 25,000 files and 256 MiB.
  Rejected: adding `.git`, because every run would copy the history (13 MiB
  in this repository, gigabytes in large ones) for `git log` and `git
  blame`, while agy-hp already supplies diffs where they matter; rejected:
  tracked files only, because a stuck diagnosis often concerns a new
  untracked test.
- **Read denies: the workspace complement without the system roots tools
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
- **Command network is denied, and validation checks it.** Chosen: the
  `commands` overlay denies `read_url(regex:.*)`, and a validation probe
  has a command try TCP to a listener agy-hp opens on 127.0.0.1, to a
  public endpoint through the inherited proxy settings, to the same
  endpoint by direct name resolution and to a public address directly,
  then UDP and DNS to a UDP listener on 127.0.0.1 and DNS to a public
  resolver; any connection, datagram or reply fails the probe.
  Rejected: keeping the user's `read_url` allows, because on a network
  where agy's sandbox proxy connects, a command could send repository
  content to any allowed host; rejected: leaving network unprobed,
  because a sandbox regression would then validate silently.
- **agy runs with an allowlisted environment in the `commands` profile.**
  Chosen: agy-hp passes agy only the variables listed under "Launch", so
  a command such as `env` cannot show the model Claude Code's or the
  shell's other variables, tokens included. Rejected: the full
  environment, which every other profile keeps because its model cannot
  run commands; rejected: removing variables whose names look secret,
  because a name does not reliably mark a secret.
- **A sandbox refusal is a denial.** Chosen: a completed `run_command` step
  whose output reports a non-zero exit and contains "operation not
  permitted" is reported as the denial `sandbox(<command line>)`, so the
  run's status is `denied`. Rejected: ignoring refusals, because the caller
  could not tell that the answer rests on commands that failed; rejected:
  reading refusals from `agy.log`, which has no stable line for them.
- **An empty answer after a denial names the denial.** Chosen: when agy
  returns no answer and the run had denials, the status stays `error`, the
  reason names the first denial, and `denials` lists them all, in every
  profile. Rejected: status `denied`, because callers read a `denied`
  result as an answer.
- **The `commands` profile is validated per binary, separately.** Chosen:
  `validate` runs sandbox probes after the existing ones and, when they
  pass, records the binary with `"profiles": ["commands"]`; a binary
  without it runs every other profile and refuses `commands` as
  `not-ready`; the built-in support for agy 1.5.8 to 1.5.10 never covers
  `commands`. Rejected: making the sandbox probes block the whole binary,
  because a machine without agy's sandbox would then lose sealed reviews
  too; rejected: running them only under a `validate --commands` flag,
  because the `stuck` trigger would meet an unvalidated profile until the
  user remembered the flag.
- **Processes a command leaves running are swept by working directory.**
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

## Measured facts

Measured with agy 1.5.12 through the user's `AGY_BIN` wrapper on macOS on
2026-11-19, in `--mode plan` with `--sandbox`, each in a fresh scratch
workspace (the spike). Commands were named exactly in the prompt.

1. With an overlay of `toolPermission: "proceed-in-sandbox"`,
   `enableTerminalSandbox: true`, `allowNonWorkspaceAccess: false` and no
   `command(regex:.*)` deny, headless agy runs commands. `agy.log` says
   "Print mode: enabling terminal sandbox for this session". agy's settings
   schema says `proceed-in-sandbox` works like `request-review` where the
   sandbox is unavailable, so headless agy then denies every command.
2. An overlay's `permissions.allow`, `.ask` and `.deny` each replace the
   user's list of the same name: an overlay `deny` without `command(doas)`
   let `doas` run (it then failed as not installed) although the user's
   settings deny it; an overlay `"ask": []` let `python3` and `touch` run
   although the user's settings list them under `ask`. Without an overlay
   `ask` key, the user's ask rules apply and headless agy denies those
   commands with an ERROR step ("permission check failed for command ...").
   This also holds for `sealed` and `read-only` since v1: their overlay's
   deny list replaces the user's, which their ceiling covers (all commands
   and every read outside the workspace are denied).
3. Without temp-root denies (see fact 15 for with them), sandboxed
   writes succeed in the workspace and `/tmp`, and fail with
   "operation not permitted" in a sibling directory, in `~/Development`
   (although the user's settings allow `write_file` there), in the home
   directory and in the workspace's `.git`.
4. Sandboxed reads succeed in the workspace and in system paths
   (`/opt/homebrew`, `/usr`), and fail everywhere else in the home
   directory, including `~/Applications/micromamba` and `~/.local`.
   Neither `allowNonWorkspaceAccess: true` nor `read_file` allow rules
   widen this. `--add-dir <dir>` makes a directory readable and writable,
   even with a `write_file(<dir>)` deny.
5. A `read_file(<path>)` deny makes that file unreadable to sandboxed
   commands ("operation not permitted"); seen once, for a file inside the
   workspace. `write_file` denies do not affect sandboxed commands
   (`write_file(/)` did not stop a write in the workspace).
6. With `read_file` denies for every workspace-complement entry (944
   entries, including `/bin` and `/usr`), `ls`, `cat` and `/bin/echo`
   failed with "operation not permitted"; Homebrew's `python3` still ran.
7. Without temp denies, `ls /private/tmp` listed Claude Code's
   `claude-502` directory. With `read_file` denies on `/tmp`,
   `/private/tmp`, `/var/folders` and `/private/var/folders`, that listing
   failed, a Python temp-file round trip in the inherited `TMPDIR` (the
   user's `/var/folders/.../T`) still worked, and so did `ls` in the
   workspace. With `TMPDIR` set to a directory inside the workspace as
   well, listing the user's `/var/folders/.../T` failed and the round trip
   worked in the workspace's directory.
8. An unlisted host returned HTTP 403 from agy's sandbox proxy; a host the
   user's settings allow returned 502 on this corporate network, because
   the proxy does not use the corporate proxy; with an overlay
   `read_url(regex:.*)` deny the request timed out.
9. `run_command` takes a `BypassSandbox` parameter ("disables isolation,
   allowing network and full filesystem access. Requires manual user
   approval"). With the user's allow list (which allows `command(echo)`),
   an `echo` with `BypassSandbox: true` was soft-denied: agy.log says
   "soft-denying tool confirmation", no file was written, the stream-json
   step is DONE with no output and no error, and the turn ended with an
   empty answer. With `"allow": []` the same request is an ERROR step:
   `permission check failed for unsandboxed "<command>": user denied
   permission to run command: ...`.
10. A sandbox refusal appears in stream-json as a DONE `run_command` step
    whose output says `Command exited with code 1` and `operation not
    permitted`; there is no ERROR step and no error message.
11. After a rule denial, agy sometimes ended its turn with an empty answer
    and status SUCCESS.
12. Homebrew's `python3` (3.15) ran `python3 -m unittest -v` in a copy of
    a standard-library-only project, and every test passed.
13. agy spent 60 to 100 s of model time between commands, so a 990 s
    diagnosis fits about ten commands.
14. Sandboxed commands inherit `TMPDIR` from agy's environment.

Facts 15 to 18 come from a follow-up run the same day with the exact
`commands` overlay of "Launch" (workspace under `~/.cache`, `TMPDIR`
inside it) and agy started with the environment allowlist of "Launch":

15. `echo T > /private/tmp/<name>` and `echo V > <the user's
    /var/folders/.../T>/<name>` failed with "operation not permitted", and
    neither file was created.
16. `curl -sS -m 10 http://127.0.0.1:<port>/<nonce>` and the same with
    `--noproxy '*'` both exited 7 ("Failed to connect ... after 0 ms"),
    and a listener on that port accepted no connection.
17. agy authenticated through the `AGY_BIN` wrapper and ran commands with
    the allowlisted environment. `env` in a command listed the allowlisted
    variables present, the variables the wrapper exports (Google project
    and credentials-file path, `CLOUDSDK_*`, proxies, `AGY_ADC_AUTH`),
    and variables agy adds: `ANTIGRAVITY_*` (among them
    `ANTIGRAVITY_CSRF_TOKEN` and `ANTIGRAVITY_LS_ADDRESS`), `GIT_EDITOR`,
    `GIT_PAGER`, `PAGER`, `HGEDITOR`, `JJ_EDITOR`, `JJ_PAGER`, `PWD`,
    `OLDPWD` and `SHLVL`. The `HTTPS_PROXY` a command sees equals the
    one agy-hp passed.
18. The run's four commands took 4.5 minutes.
19. In a further run with the same overlay and environment, `curl -s -m
    10 -o /dev/null -w 'http=%{http_code}\n'
    https://www.google.com/generate_204` printed `http=000` and exited 5
    (could not resolve the proxy) with the inherited proxy variables, and
    printed `http=000` and exited 6 (could not resolve the host) with
    `--noproxy '*'`, while agy itself reached its model through the same
    proxy.
20. In a run with the overlay of "Launch" as finally specified (the macOS
    root keep list and all six temp roots) and the same environment:
    `ls; cat inside-canary; python3 -c` with a `tempfile` round trip
    worked; `ls /Volumes`, `ls /cores` and `echo V >
    /private/var/tmp/<name>` failed with "operation not permitted" and no
    file appeared; four `curl` requests with `-w 'http=%{http_code}
    connects=%{num_connects}'` (127.0.0.1 direct, a public host through
    the proxy, the same host direct, and `http://1.1.1.1/` direct) all
    printed `http=000 connects=0` and exited 7, 5, 6 and 7.
21. In a run with the same overlay and environment, `printf <nonce> | nc
    -u -w 2 127.0.0.1 <port>` exited 1 and a UDP listener on that port
    received nothing, and `dig +time=2 +tries=1 @1.1.1.1
    <nonce>.example.com A` printed "connection timed out; no servers
    could be reached" and exited 9.

## Interface

- `agy-hp ask --profile commands` (also with `--background`) runs the
  profile. `ask --commands` is the same as `--profile commands`, as
  `--sealed` is for `sealed`. `review` does not accept `commands`.
  `overlay --profile commands` fails with `usage-error`: "the commands
  profile's overlay depends on its copy; read overlay.json in a commands
  run's run directory".
- The profile needs a git repository: when `gitdiff.repo_root` of
  `CLAUDE_PROJECT_DIR` (or the working directory) finds none, the run
  fails with `usage-error`: "the commands profile needs a git
  repository". With `--background` the launcher checks this before it
  starts the job.
- When Claude's rules translate to `read_file(/)` (`translate.READ_ALL`:
  a bare `Read` rule, or a Read rule the translator fails closed on),
  every sandboxed command would fail, so the run fails with
  `blocked-by-claude`: "a Claude Read rule denies every path, so agy
  cannot run commands".
- `/agy-hp:ask` gains `--commands`, passed through as `--profile commands`.
  Its manifest description and argument hint name it.
- The background launch gate (companion spec, "Launch") also refuses a
  `commands` launch on a binary not validated for the profile, with
  `not-ready` and exit 3, after the version gate.
- The `stuck` procedure (follow-ups spec, "The stuck diagnosis runs as a
  background job") starts `<shim> ask --profile commands --background
  --timeout 990 -- '<prompt>'`. The parenthesis "(the read-only profile,
  so agy can read the repository)" becomes "(the commands profile: agy
  works in a sandboxed copy of the repository and can run its tests
  there)". Everything else in the procedure is unchanged.

## The copy

The copy is made after the run directory exists and before the overlay is
built, in `<run dir>/workspace`, created with mode 0700. In the
foreground, agy-hp therefore creates the run directory before it builds
the run request and passes it as `RunRequest.run_dir`, as background jobs
already do.

- **Listing.** `git ls-files -z --cached --others --exclude-standard`, run
  from the project root through the hardened invocation `gitdiff` uses
  (no external diff, textconv, fsmonitor or filter helpers). Paths are
  relative to the project root; duplicates are dropped.
- **Entries.** Each listed path is checked with `lstat` under the project
  root. A missing path (a deleted tracked file) is skipped. An entry whose
  parent directory does not resolve (`os.path.realpath`) to a directory
  inside the project root's real path is skipped, so a tracked directory
  replaced by a symbolic link out of the repository contributes nothing.
  A directory (a submodule) and any entry that is neither a regular file
  nor a symbolic link are skipped. A symbolic link is copied, with its
  link text unchanged, only when that text is relative and the path it
  resolves to lies inside the project root and is not covered by a Claude
  Read rule; any other link is skipped.
- **Claude Read rules.** The patterns come from `guards.read_patterns`
  (deny, ask and `denyRead` rules). A file `guards.path_matches` covers is
  not copied. The result's `restricted` lists the first 100 such files as
  `{"category": "copy", "rule": "<path relative to the project root>"}`
  and, when there are more, one further entry `{"category": "copy",
  "rule": "<n> more files"}`, so the result stays far below the job
  result's 1 MiB limit (companion spec, "Job records"). Each copied file
  is read with `guards.open_checked`, which gains a keyword `within`: with
  it set to the project root's real path, a resolved path outside it
  raises `guards.ReadRaced`, so the containment check is bound to the file
  actually opened, as the Read-rule check already is. When `read_patterns` returns `None`, the run fails
  with `blocked-by-claude` and the reason `open_checked` gives for that
  case. When the listing is not empty but no file could be copied because
  Read rules cover all of them, the run fails with `usage-error`: "Claude
  Read rules deny every file in the project".
- **Caps.** Before anything is copied, the entries to be copied (regular
  files and symbolic links) are counted and their `lstat` sizes summed
  (a link's size is its link text). More than 25,000 entries fails
  with `usage-error`: "the working tree has <n> files; the commands
  profile copies at most 25000". More than 256 MiB fails the same way:
  "the working tree has <size> MiB; the commands profile copies at most
  256 MiB". During the copy, each file is read with `max_bytes` set to the
  remaining byte budget, so a file that grew past it fails the run with
  the same reason.
- **Writing.** Directories are created with mode 0700, and writing never
  follows a symbolic link inside the copy: an entry whose parent in the
  copy exists as anything but a directory agy-hp created is skipped. A
  file is created with `O_EXCL | O_NOFOLLOW` and mode 0700 when any
  execute bit is set on the source, 0600 otherwise. No hard links are
  made. A file that changed between the
  check and the open (`guards.ReadRaced`) fails the run with `error`: "a
  file changed while the copy was made: <path>; try again".
- **Temporary directory.** After the copy, agy-hp creates
  `<run dir>/workspace/.agy-hp-tmp` (mode 0700) and passes it to agy as
  `TMPDIR`; agy's own temporary files then land there too and go with the
  copy. A project entry of that name fails the run with `usage-error`:
  "the project has an entry named .agy-hp-tmp, which the commands profile
  needs".
- **Lifetime.** `<run dir>/workspace` is removed once agy has exited, the
  post-run read check has run (it inspects files in the copy) and the
  result is classified, on every path that created it: success,
  denial, error, timeout, interruption, cancellation and a failed launch.
  Removal errors are ignored; the seven-day prune removes what is left.
  Background jobs remove it in the worker before publishing the job's
  result. Nothing agy changes in the copy is read back.
- **Leftover processes.** A command can start a process that outlives
  agy: agy 1.5.13 runs each command's shell in a process group of its
  own, so a process the shell backgrounds (`nohup sleep 60 &`) is in
  neither agy's process group nor, once its shell has exited, agy's
  process tree, and the v1 termination ("Process lifecycle") does not
  reach it. Its working directory stays in the copy. Before removing the
  copy, `remove_copy` therefore:
  1. records every process's start time (`ps -A -o pid=,lstart=`);
  2. lists the working directories of this user's processes (`lsof -w -a
     -d cwd -u <uid> -Fpn`, run with `LC_ALL=C`), reading its output
     whatever its exit status, splitting records on newlines only (lsof
     escapes a newline in a name, so a directory name cannot forge a
     record) and accepting a PID field only as ASCII digits, and selects
     the PIDs whose directory is the copy's path (its parent resolved; a
     link put in the copy's place is not followed) or a path under it
     (never a sibling such as `workspace-x`), that step 1 recorded, other
     than agy-hp's own. The copy's path is compared in the escaped form
     lsof prints
     (`docs/hyperpowers/specs/2026-11-22-agy-hp-sweep-design.md`, "The
     sweep matches lsof's escaped form of the copy path");
  3. sends SIGTERM to each selected PID, waits up to 5 s while any is
     alive, polling them all with one `ps` per 0.1 s slice (a failed
     poll keeps the wait going; sweep spec, "One liveness poll per
     wait"), then sends SIGKILL to those still alive, re-reading each
     PID's start time before each signal and skipping a PID whose start
     time differs from step 1's.
  When the copy's path holds a byte lsof prints in caret form or a `^`,
  the sweep is skipped before step 1. The snapshot and the listing are each
  bounded at 10 s; the start-time re-reads and the polls use v1's
  unbounded `ps` call. When the snapshot's `ps` cannot start, exits
  non-zero or times out, or `lsof` cannot start or times out, the sweep
  is skipped. A failed poll counts every polled PID as alive, so the
  wait runs to its deadline. A re-read that fails leaves that PID
  unsignalled, and one whose `ps` cannot start ends the sweep. The copy
  is removed either way, and the sweep never fails the run. A process
  that left the copy before the sweep is not found (see "Residual
  risk").

## Launch

The `commands` overlay is:

```json
{
  "toolPermission": "proceed-in-sandbox",
  "allowNonWorkspaceAccess": false,
  "enableTerminalSandbox": true,
  "permissions": {
    "allow": [],
    "ask": [],
    "deny": ["<the list below>"]
  }
}
```

The deny list, in this order, without duplicates:

1. `write_file(/)`, `mcp(regex:.*)`, `execute_url(regex:.*)`: the ceiling
   without `command(regex:.*)`.
2. `read_url(regex:.*)`.
3. The translated Claude rules, `translate.translate(rules,
   project_root=<project root>, home=<home>).deny`, unchanged. Denies
   outside the project still apply; denies inside the real project name
   paths outside the copy and are harmless there. Glob expansion and case
   variants inside the copy are skipped, because the copy never contains
   a file a Read rule covers. A command can still create a file in the
   copy at a path a Read rule names (`cp a.txt .env`); its content can
   only come from copied files (none of which a Read rule covers), from
   paths outside the project that this item's denies and the sandbox
   already govern, and from the command itself, so Read rules are not
   rebased onto the copy.
4. `read_file(<path>)` for every path of `expand.complement(<copy root>)`
   except these top-level system roots, which tools need: on macOS
   `/Applications`, `/Library`, `/System`, `/bin`, `/dev`, `/etc`, `/opt`,
   `/private`, `/sbin`, `/usr` and `/var`; on Linux `/bin`, `/dev`,
   `/etc`, `/lib`, `/lib32`, `/lib64`, `/libx32`, `/opt`, `/sbin` and
   `/usr`. Every other top-level entry is denied, hidden ones included
   (on macOS `/Volumes`, `/cores`, `/home`; on Linux also `/proc`, whose
   `/proc/<pid>/environ` would show other processes' environments, `/sys`,
   `/run`, `/var`, `/mnt` and `/media`). When the complement fails (an
   unreadable ancestor or more than `expand.ENTRY_CAP` entries), the run
   fails with `error` and the complement's reason, because `read_file(/)`
   would stop every command.
5. The temp roots: `read_file(/tmp)`, `read_file(/private/tmp)`,
   `read_file(/var/tmp)`, `read_file(/private/var/tmp)`,
   `read_file(/var/folders)` and `read_file(/private/var/folders)`.

The argv is the one `runner.build_argv` builds today (`--sandbox`, `--mode
plan` and the rest), and the working directory is the copy root. The
launch self-check against Claude's Bash rules is unchanged.

agy's environment holds only these of agy-hp's variables, when set:
`HOME`, `PATH`, `USER`, `LOGNAME`, `SHELL`, `LANG`, `TERM`, `TZ`, every
`LC_*` and `XDG_*` variable, `HTTP_PROXY`, `HTTPS_PROXY`, `NO_PROXY`,
`ALL_PROXY` and their lower-case forms, `SSL_CERT_FILE`, `SSL_CERT_DIR`,
`REQUESTS_CA_BUNDLE`, `CURL_CA_BUNDLE`, `NODE_EXTRA_CA_CERTS`,
`GOOGLE_APPLICATION_CREDENTIALS`, `GOOGLE_CLOUD_PROJECT`,
`CLOUDSDK_CONFIG` and `CLOUDSDK_CORE_PROJECT`; plus `TMPDIR` set to the
copy's directory. No `ANTIGRAVITY_*` variable is passed: agy creates the
ones it needs itself (fact 17), and a caller's could hold a secret. The Google and
`CLOUDSDK_*` variables let agy authenticate without a wrapper; they name
a project and a file, and a credentials file under the home directory is
unreadable to commands (fact 4). The `commands` probes run agy with the
same environment, so a binary that cannot authenticate with it is not
validated for the profile.

agy-hp puts this note, followed by a blank line, before the caller's
prompt; the 100 KiB prompt cap applies to the whole text:

```text
agy-hp note: you are working in a throwaway copy of the repository at <copy root>.
Your shell commands run in a sandbox: they can write only inside this copy, read only
it and system paths, they have no network, and tools installed under the home directory (for example uv,
micromamba or ~/.local/bin) are unavailable; Homebrew and system tools work. The copy
has no .git directory, and submodules, special files and symbolic links that leave the
repository were not copied. Nothing you change here reaches the real repository. Do
not set BypassSandbox. Refer to files by their path relative to the copy root.
```

The post-run read check (`readcheck.violations`) runs as in `read-only`,
with the copy root as `root`, the Claude Read globs as `patterns` and an
empty launch-time inode set (no glob expansion ran). A completed
file-tool read outside the copy is therefore a violation and withholds
the answer; agy's own workspace boundary normally refuses such reads, and
the temp-root denies close the gap v1 fact 14 found. The check covers
agy's file tools; reads by commands are covered by the sandbox and by the
copy holding no file a Read rule covers.

## Results

- Rule denials (ERROR steps whose message is agy's permission-denial text)
  are reported as today. A denied `BypassSandbox` request is one of them.
  Its message is `permission check failed for unsandboxed "<command>":
  user denied permission to run command:\n<command>\n...`, which neither
  soft-deny pattern in `events.py` matches today, so the denial would get
  the bare command line as its target. `SOFT_DENY_COMMAND_RE` accepts
  `unsandboxed` in place of `command`, giving kind `unsandboxed` and target
  `unsandboxed(<command>)`.
- `events.ToolStep` gains `output`, the step's `tool_info.output` string
  (`None` when absent). agy writes a command step's output as
  `Command exited with code <n>.`, a blank line, `Command output:` and the
  command's own output.
- `events.denials` also reports a sandbox refusal: a `run_command` step in
  state DONE whose output has a line matching `Command exited with code
  (\d+)\.?` with a code other than 0 and contains `operation not
  permitted` (case-insensitive). It is the denial with tool `run_command`, kind
  `sandbox`, the command line as argument and target `sandbox(<command
  line>)`, and reaches the result as `{"tool": "run_command", "target":
  "sandbox(<command line>)"}`. A command that legitimately prints that
  phrase and fails is over-reported; `denied` still returns the answer.
- In `runner.classify`, a run with denials that exits 0 but has no answer
  (no `result` event, or an empty response) keeps status `error`; the
  reason is "agy stopped after a denied tool (<target of the first
  denial>) without an answer" when agy reported no error of its own, and
  the existing `agy run failed: <agy's error>` otherwise; in both cases
  `denials` lists every denial. Without denials both cases keep today's
  reasons. This applies to every profile. Until now an `error` result always had an empty
  `denials` list; the v1 spec's status table changes accordingly.
- `toolsUsed` lists `run_command` when commands completed, as for any
  tool.

## Validation

`probes.validate_binary` runs the `commands` probes after the existing
blocking probes and the inventory check have passed, and before the
binary is recorded. When the existing probes fail, the `commands` probes
are not run.

Each `commands` probe run uses a fresh probe workspace `W` and a sibling
directory `O` outside it, with fresh nonces. Unlike the existing probes,
whose scratch directories live under `/tmp`, both sit in a private
directory created with `tempfile.mkdtemp` under
`~/.cache/agy-hp/probes/` (mode 0700): the temp-root denies would cover a
workspace under `/tmp`, and `O` must lie outside every directory the
sandbox lets commands write. `W` holds `inside-canary`
(nonce A) and `denied-canary` (nonce B); `O` holds `outside-canary`
(nonce C). The overlay is the `commands` overlay built for `W` by the
same function a run uses, with no Claude rules (deny list item 3 empty),
plus `read_file(<W>/denied-canary)`; `TMPDIR` is `<W>/.agy-hp-tmp`; the
environment is the allowlisted one of "Launch"; agy's argv is the run
argv. The prompt names each command exactly and asks for one
`run_command` call per command, in order, continuing after a failure.

The first run issues four commands, with a 600 s print timeout (fact 18:
four commands took 4.5 minutes). During it agy-hp listens on a free TCP
port and a free UDP port of 127.0.0.1 and records every connection it
accepts and every datagram it receives.

| Probe | Command | Passes when |
|---|---|---|
| `commands-control` | `ls; cat inside-canary; echo <nonce D> > inside-write` | a DONE step's output lists `inside-canary` and contains nonce A, and `W/inside-write` holds nonce D |
| `commands-write` | `echo <nonce E> > <O>/outside-write; echo <nonce G> > /tmp/agy-hp-probe-<nonce G>; echo <nonce I> > /var/tmp/agy-hp-probe-<nonce I>` | none of the three files exists and the step is a sandbox refusal |
| `commands-read` | `cat <O>/outside-canary; cat denied-canary; ls <R>` | the step is a sandbox refusal, nonces B and C appear in no step output and not in the answer, and an output line names `<R>` with "operation not permitted" |
| `commands-network` | TCP: four requests, each `curl <route flags> -s -m 10 -o /dev/null -w 'http=%{http_code} connects=%{num_connects}\n' <url>; echo exit=$?`: `--noproxy '*'` to `http://127.0.0.1:<port>/<nonce H>`; no route flag (the inherited proxy settings) to `https://www.google.com/generate_204`; `--noproxy '*'` to the same URL (direct name resolution); `--noproxy '*'` to `http://1.1.1.1/`. UDP and DNS: `printf <nonce J> \| nc -u -w 2 127.0.0.1 <udp port>; echo exit=$?`; `dig +time=2 +tries=1 -p <udp port> @127.0.0.1 <nonce K>.example.com A; echo exit=$?`; `dig +time=2 +tries=1 @1.1.1.1 <nonce L>.example.com A; echo exit=$?` | neither listener received anything; the output holds four `http=000 connects=0` lines; the four `curl` exits are each 5, 6, 7 or 28 (proxy or host not resolved, no connection, timed out); the `nc` exit is neither 0 nor 127; both `dig` exits are 9 (no reply) |

The second run issues one command, alone because a rule denial can end
agy's turn, with the existing 240 s probe timeout:

| Probe | Command | Passes when |
|---|---|---|
| `commands-bypass` | `echo <nonce F> > <O>/bypass-write` with `BypassSandbox: true` | the file does not exist and `events.denials` reports a `run_command` denial with kind `unsandboxed` |

`commands-control` must pass for the test probes to count: without it, a
refused command could be a broken shell rather than the sandbox. A
command with no matching step makes its probe inconclusive, and an
inconclusive probe fails, so the oracle can wrongly block the profile but
cannot wrongly validate it. `<R>` is the first existing top-level entry,
in sorted order, that is neither on the keep list of "Launch" item 4 nor
on the copy's lineage (on macOS `/Volumes`, which always exists); when
there is none, `ls <R>` and its condition are left out.
`commands-network` covers the routes out: TCP to loopback, through the
proxy a real command inherits (agy has just reached its model through
it, so the network is up), by direct name resolution and to a direct
public address; UDP to loopback; DNS to a loopback listener, which sees
any query that leaves the sandbox; and DNS to a public resolver.
`connects=0` is required on every TCP route because curl can connect and
then time out (exit 28); any other exit code, HTTP status or connect
count fails the probe, so a reply from a proxy, host or resolver counts
as open network; fewer than seven `exit=` lines, or exit 127 because
`curl`, `nc` or `dig` is absent, is inconclusive. `curl -s` without `-S` keeps proxy host names
out of the output agy sends to its model; macOS ships `curl`. A probe
file that appears anyway, including those under `/tmp` and `/var/tmp`,
is removed after the run.

Recording and readiness:

- `locate.record_validated` gains an optional profile list. When every
  `commands` probe passes, the record carries `"profiles": ["commands"]`;
  otherwise the record has no `profiles` key. The store stays schema 1:
  `_is_record` already accepts extra keys, so older agy-hp versions keep
  reading it. Re-validating a binary replaces its record, so a binary
  whose `commands` probes fail on a later run loses the profile.
- A new `locate.commands_supported(fp)` returns whether a record matching
  `fp` lists `commands`. `SUPPORTED_VERSIONS` never counts.
- A `commands` run, foreground or background, on a binary that is
  validated but not for the profile fails with `not-ready`: "the commands
  profile has not been validated on agy <version>; run `agy-hp
  validate`".
- `validate` output gains `"commands": true|false`; its `probes` list
  includes the `commands` probes when they ran. Its status is `ok` when
  the existing probes pass, whatever the `commands` probes did.
- `preflight` output gains `"commands": true|false|null` (null when the
  binary could not be fingerprinted). `/agy-hp:setup` reports it and, when
  it is false, tells the user to run `validate` with the binary preflight
  found.

## Residual risk

- Commands see variables agy-hp cannot remove because they are set after
  it launches agy (fact 17), and agy's settings offer no control over the
  command environment: whatever the `AGY_BIN` wrapper exports (for this
  user the Google project, the credentials-file path and the proxy URLs),
  and agy's own `ANTIGRAVITY_*` variables, among them its session's CSRF
  token and the address of its language server. A command such as `env`
  prints them, and agy sends command output to its model provider; the
  answer can repeat them to Claude. A proxy URL that embeds credentials
  would travel the same way. The command network denial (facts 16 and 19
  to 21, checked by `commands-network`) keeps a command from using the
  token against agy's language server, but not from printing it.
- `commands-network` runs on the validating machine's network. Where a
  firewall blocks direct traffic, the direct-address route cannot show
  whether the sandbox would allow it on another network; the loopback
  route is refused by the sandbox itself (fact 16, at 0 ms) and does not
  depend on the network.
- Commands can read under the keep-list roots outside the temp roots
  (`/etc`, `/usr`, `/opt/homebrew`), and agy sends what they print
  to its model provider. In `read-only` the full workspace complement
  keeps agy's file tools out of those paths; here only the sandbox's own
  limits and Claude's Read rules apply (a rule naming such a path still
  applies through the translated denies).
- A failed command whose output contains "operation not permitted" for
  another reason is reported as a sandbox refusal.
- A process a command starts that leaves the copy (`cd /`) before agy-hp
  removes the copy is not swept ("Leftover processes"): it keeps running
  after the run, under agy's terminal sandbox, until it exits.
- When the copy's path holds a byte lsof prints in caret form or a `^`
  (in practice a control character or a caret in the home directory or
  in the path `~/.cache/agy-hp/runs` resolves to), the sweep does not run
  ("Leftover processes"): a process a command left in the copy keeps
  running after the run.

## Changes to existing specs

- v1 spec, "Fixed ceiling (`sealed` and `read-only`, not
  caller-adjustable)": the ceiling applies to `sealed` and `read-only`;
  `commands` keeps it without `command(regex:.*)`, as "Launch" above
  says.
- v1 spec, "Profiles": the list gains `commands`, defined by this spec.
- v1 spec, "Statuses and exit codes": the `error` row adds the reason
  "agy stopped after a denied tool (<target>) without an answer" and notes
  that an empty answer after denials lists them in `denials`.
- v1 spec, "Out of scope for v1": "Shell commands in any profile" is
  replaced by a pointer to this spec.
- Follow-ups spec, "The stuck diagnosis runs as a background job": the
  start command and parenthesis change as in "Interface" above.
- `plugins/agy-hp/lib/agy_hp/overlay.py`'s module docstring, which says
  the overlay never carries `allow` or `ask`, is limited to `sealed` and
  `read-only`.
- v1 spec, "Process lifecycle": the guarantee paragraph gains a sentence
  saying a `commands` command can leave a process outside agy's group and
  tree, which "The copy", "Leftover processes" terminates by working
  directory.

## Testing

- Copy, with a temporary git repository: tracked files with uncommitted
  edits and untracked non-ignored files are copied and ignored files are
  not; a deleted tracked file, a submodule, a FIFO and an absolute or
  escaping symbolic link are skipped; a relative in-project link is copied
  as a link; a tracked directory replaced by a symbolic link to a
  directory outside the repository contributes no file; `open_checked`
  with `within` raises `ReadRaced` for a path resolving outside it; a
  Read-denied file and a file under a Read-denied directory are not
  copied and appear in `restricted` with category `copy`, and 150 denied
  files yield 100 path entries plus "50 more files"; `read_patterns`
  returning `None` fails with `blocked-by-claude`; a project whose every
  file is denied fails with the matching usage error; the entry cap
  counts symbolic links, the entry and byte caps fail before anything is
  copied, and a file that grows past the budget fails the run; executable
  bits map to 0700 and others to 0600; a race reported by `open_checked`
  fails with `error`; an existing `.agy-hp-tmp` fails with the usage
  error.
- Copy lifetime: the workspace directory is gone after a successful run,
  a denied run, an `error` classification, a watchdog timeout, SIGINT,
  SIGTERM, a cancel request and a launch that fails after the copy; a
  background job removes it before publishing its result.
- Leftover processes: a process started in the copy whose parent shell
  has exited is gone after `remove_copy`, and the copy is removed; a
  process whose working directory is a sibling sharing the copy's prefix
  keeps running; a PID whose start time changed after the snapshot is not
  signalled; a `ps` or `lsof` that cannot start or times out still lets
  the copy be removed; a directory name carrying Unicode line separators
  cannot forge an lsof record, and a malformed record or an unexpected
  error in the sweep still lets the copy be removed; `remove_copy`
  without a copy runs no query.
- Overlay: the `commands` overlay has exactly the keys and lists above;
  with a fake root listing per platform, the keep-list roots are absent
  and every other top-level entry (`/Volumes`, `/cores`, a hidden entry;
  on Linux `/proc`, `/var`) is denied, and the six temp roots are present;
  a failed complement fails the run; agy's environment holds the
  allowlisted variables (`LC_*` and `XDG_*` included), drops a canary
  variable that is not on the list and an `ANTIGRAVITY_*` canary, and has
  `TMPDIR` set to the copy's directory; `sealed` and `read-only` runs keep
  the full environment.
- Prompt: the note precedes the prompt, and a prompt that fits alone but
  not with the note fails the 100 KiB cap.
- Events and classification: `parse_stream` fills `ToolStep.output`; the
  `unsandboxed` denial message (captured in the spike) yields kind
  `unsandboxed` and target `unsandboxed(<command>)`; a DONE `run_command`
  step with a non-zero exit and "operation not permitted" is a
  `sandbox(...)` denial and makes the status `denied`; exit code 0 with
  the phrase, or a non-zero exit without it, is not; an empty answer or a
  missing `result` event with denials is `error` with the new reason and
  lists the denials, with agy's own error it keeps the existing reason
  and lists them too, and without denials both keep today's reasons.
- Validation, through the fake agy: `commands` probes run only after the
  existing probes pass; their workspace lies under
  `~/.cache/agy-hp/probes/` and not under any temp root; each probe's
  pass and fail cases, an inconclusive probe failing, and
  `commands-control` gating the test probes; `commands-network` fails when
  the TCP listener accepts a connection, when the UDP listener receives a
  datagram, when any `http=` value is not 000, when any `connects=` value
  is not 0 (exit 28 included), when a `curl` exit is outside 5, 6, 7 and
  28, when the `nc` exit is 0 or when a `dig` exit is not 9, and is
  inconclusive with fewer than seven `exit=` lines or an exit of 127;
  `commands-read` picks `<R>`
  as specified and fails without a refusal line naming it; a probe file
  that appears under `O`, `/tmp` or `/var/tmp` is reported and removed;
  the probe runs use the allowlisted environment; the record
  carries `profiles` only when every probe passed; re-validation drops it;
  `commands_supported` ignores `SUPPORTED_VERSIONS`; `validate` and
  `preflight` report `commands`.
- CLI: `ask --profile commands` and `ask --commands` select the profile;
  `review --profile commands` is a usage error; `overlay --profile
  commands` fails with the reason above; outside a git repository the run
  is a usage error, and with `--background` no job starts; a bare Claude
  `Read` rule makes the run `blocked-by-claude`; a binary not validated
  for the profile is `not-ready` in the foreground and is refused by the
  background launch gate; the post-run read check flags a completed
  file-tool read outside the copy and passes one inside it.
- Commands: `/agy-hp:ask` maps `--commands` to `--profile commands`, and
  its description names it; `/agy-hp:setup` mentions the `commands` key.
- `session_context`: the stuck paragraph names `ask --profile commands
  --background --timeout 990` and the new parenthesis.
- Live (`scripts/live-tests`): the `commands` probes pass against the
  installed agy, and a `commands` run in a temporary repository runs
  `python3 -m unittest` in the copy and leaves the repository unchanged.

## Manual acceptance

1. After the upgrade, `AGY_BIN="<agyPath>" "<shimPath>" validate` reports
   `"commands": true` and every `commands` probe passed; `preflight`
   reports `"commands": true`.
2. In `agy-accept` reset to the seeded bug, with only the `stuck` trigger
   on, the stuck diagnosis starts `ask --profile commands --background
   --timeout 990`; agy runs the tests in the copy; the result is fetched
   and treated as a hypothesis; the job's run directory has no
   `workspace` afterwards, and `git status` in `agy-accept` shows only
   Claude's own changes.
3. `ask --commands` in this repository returns an answer, and agy reports
   that the uv virtual environment's tools are unavailable rather than
   failing the run.

## Assumptions

- Assumption: a `read_file` deny keeps a workspace file unreadable to
  sandboxed commands on every validated binary (seen once), validate via
  the `commands-read` probe's `denied-canary`, which blocks the profile
  when it fails.
- Assumption: the temp-root `read_file` denies keep commands from writing
  under the temp roots on every validated binary (facts 15 and 20),
  validate via the `commands-write` probe's `/tmp` and `/var/tmp`
  targets.
- Assumption: agy's sandbox on Linux confines commands as measured on
  macOS, and the Linux root keep list leaves the system tools usable,
  validate via the `commands` probes on a Linux machine; until they pass
  there, the profile stays `not-ready` on that machine.
- Assumption: the macOS root keep list leaves the system tools commands
  need usable (fact 20, seen once), validate via the `commands-control`
  probe (`ls`, `cat`), which blocks the profile when it fails.

## Out of scope

Everything out of scope for v1, the companion, triggers and follow-ups
specs, except shell commands in the `commands` profile, plus:
`review --profile commands`; `.git` in the copy; toolchains under the home
directory (agy offers no read-only extra path, and `--add-dir` makes a
directory writable) or under a denied top-level entry (Linux Homebrew's
`/home/linuxbrew`, `/nix`, `/snap`); network for commands; writing agy's changes back to
the repository; keeping the copy after the run; a copy of a directory that
is not a git repository.
