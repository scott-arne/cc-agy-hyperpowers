# agy-hp: read-only Antigravity CLI plugin for Claude Code and hyperpowers

## Goal

A Claude Code plugin, `agy-hp`, that runs the Google Antigravity CLI (`agy`)
for read-only work (review, consultation, research). It enforces the user's
agy settings and Claude Code's permissions together, and costs little of
Claude's context. It is the future Gemini backend for hyperpowers' review
gates, next to Codex, so its preflight and result contract follow the shape
those gates already consume.

It replaces, for this purpose, `antigravity-plugin-cc` (plugin `agy`,
v0.5.0), which runs `agy -p` with no mode, no permission overlay and no
timeout, and has no way to select the agy binary.

## Global Constraints

- **Read-only.** No profile in v1 lets agy use its file-writing tool or MCP
  tools, or run any command that is not a simple command (no shell
  metacharacters) explicitly permitted by the user's agy allow list and not
  covered by a Claude deny or ask rule. The `sealed` profile runs no
  commands at all. A write-capable profile is future work behind the same
  CLI. See "Residual risk" for what this does not guarantee.
- **Python 3.9+, standard library only at runtime.** A bash shim
  `bin/agy-hp` is the single entry point and execs `python3`.
- **Dev tooling** in a project `.venv` managed with `uv`: pytest,
  Hypothesis (translator and overlay tests only), ruff (lint with an
  aggressive rule set, plus `ruff format`), `mypy --strict` over `lib/` and
  `tests/`, shellcheck over `bin/agy-hp` and test shell scripts.
- **reST docstrings**, comments explain why, not what.
- **No secrets in the repo.** Tests, fixtures and docs never contain the
  corporate proxy host, the `NO_PROXY` list or a GCP project id, and never
  copy the user's agy or Claude settings. Live tests take the binary from
  `AGY_BIN`. The leak scan (`git diff --cached | python3
  ~/.claude/scripts/realval-scan.py`, expect `hits: 0`) runs before every
  commit.
- **Never** pass `--dangerously-skip-permissions`, and never forward
  caller-supplied agy flags.

## Decisions

- **Read-only v1.** Chosen: review, ask and research only, enforced by
  overlay denies. Rejected: shipping a write-capable `delegate` now (larger
  safety surface; translated rules would be the only barrier between a model
  and the repo) and full parity with the old plugin including image
  generation (unrelated to hyperpowers).
- **Per-run `--settings` overlay with two profiles.** Chosen: the wrapper
  builds one overlay per run from a fixed read-only ceiling plus Claude's
  deny and ask rules translated to agy denies, with `sealed` and `read-only`
  profiles. Rejected: an ACP broker that approves each tool call live
  (strongest enforcement, but a JSON-RPC client, recovery logic and
  unverified ACP permission semantics are too much for read-only v1; it
  remains the likely base for a future write profile) and a sealed-only
  design (agy could not inspect the repo, weakening consultation and making
  it a weaker reviewer than Codex is today).
- **Python standard library implementation.** Chosen: Python 3.9+ with no
  runtime dependencies behind a bash shim. Rejected: bash plus jq (glob to
  regex conversion and precedence logic in bash is where subtle security
  bugs hide, and is hard to test) and Node (not guaranteed on users'
  machines now that Claude Code ships as a native binary).
- **Run outside Claude's OS sandbox by default.** Chosen: the wrapper runs
  unsandboxed; Claude's permission gate still governs every launch, and
  `/agy-hp:setup` prints the allow rule and `excludedCommands` entry.
  Rejected: requiring the Claude sandbox, because measured runs inside it
  could not reach Google auth endpoints or write agy state under
  `~/.gemini/antigravity-cli`. An opt-in sandboxed mode may follow.
- **No subagent, no skill, no model aliases in v1.** Chosen: slash commands
  make one Bash call to `bin/agy-hp`; `--model` passes through verbatim.
  Rejected: the old plugin's Sonnet runner subagent (an extra model hop per
  call), a skill (permanent listing cost in every session), and alias
  resolution (ran `agy models` on every call).
- **`AGY_BIN` is authoritative when set.** Chosen: a set but non-executable
  `AGY_BIN` fails with `not-installed` and never falls back. Rejected:
  falling back to `agy` on `PATH`, which would silently run a binary
  without the environment the user's shim provides (measured: plain `agy`
  fails auth where the user's shim succeeds).

## Measured agy behaviour (agy 1.5.7, spike of 2026-11-12)

These results drive the design and become live regression tests.

1. Headless `-p` with `toolPermission: request-review`: a tool outside the
   allow list is auto-denied, the process exits **0**, and the final text
   says the tool "required the \"command\" permission that headless mode
   cannot prompt for, so it was auto-denied". It does not hang.
2. `--settings` merges with `settings.json`: an overlay deny leaves
   base-allowed commands working, and an overlay deny overrides a base
   allow.
3. `--mode plan` deferred a requested write to a base-allowed path instead
   of performing it, writing a plan artifact under
   `~/.gemini/antigravity-cli/brain/`. It is behavioural, not a hard
   guarantee.
4. Overlay `{"toolPermission":"request-review","permissions":{"deny":["write_file(/)"]}}`
   blocks a write to a base-allowed path.
5. Inside Claude's Bash sandbox agy cannot reach Google auth endpoints and
   cannot write its state directory.
6. Authentication failures surface as model errors ("plan model not
   specified", "model ... is not recognized", `agy models` timing out).

## Architecture

```
.claude-plugin/marketplace.json
plugins/agy-hp/
  .claude-plugin/plugin.json
  bin/agy-hp            # bash shim: exec python3 on lib/agy_hp/cli.py
  lib/agy_hp/
    locate.py           # binary resolution, version, readiness
    claude_rules.py     # Claude settings layers -> effective deny + ask rules
    translate.py        # one Claude rule -> agy rule(s) or Untranslatable
    overlay.py          # profile ceiling + translated rules -> overlay JSON
    runner.py           # argv, process group, timeout, outcome, run directory
    probes.py           # rule validation probes (live tests and `validate`)
    cli.py              # preflight | ask | review | overlay | validate
  commands/setup.md, ask.md, review.md
tests/
pyproject.toml          # ruff, mypy, pytest config; dev deps only
```

`translate.py` and `overlay.py` are pure functions over JSON-compatible
data. Only `locate.py` and `runner.py` start processes; `probes.py` runs
agy only through `runner.py`. `cli.py` parses
arguments and wires the modules; it holds no policy.

## Binary resolution (`locate.py`)

1. If `AGY_BIN` is set: it must be an existing executable file, otherwise
   `not-installed` with reason `AGY_BIN=<value> is not an executable file`.
   No fallback.
2. Otherwise the first of: `agy` on `PATH`, `~/.local/bin/agy`,
   `/opt/antigravity/bin/agy`, `/usr/local/bin/agy`.
3. Otherwise `not-installed` with the install hint.

Version: `<bin> --version` with stdin closed and a 10 s timeout, first
`N.N[.N]` match; no match, a timeout or a non-zero exit is `not-ready`.

Readiness: `<bin> models` with stdin closed and a 20 s timeout; ready when
it exits 0 and lists at least one model. An `ok` result is cached for 10
minutes in `~/.cache/agy-hp/preflight-<sha256 of resolved path>.json`.

## Permission model

### Fixed ceiling (every profile, not caller-adjustable)

Overlay keys:

- `toolPermission: "request-review"`, so headless mode auto-denies anything
  not explicitly allowed by the user's agy settings, whatever their base
  `toolPermission` is.
- `allowNonWorkspaceAccess: false`.
- `enableTerminalSandbox: true`.
- `permissions.deny` includes `write_file(/)`, `mcp(regex:.*)`, and
  the metacharacter rule `command(regex:.*[;&|<>()$\x60{}\\\n\r].*)`. It
  rejects any command containing a list or pipeline operator, redirection,
  subshell or group parentheses or braces, parameter or command
  substitution, backquotes, backslash escapes or line breaks, so that an
  allow rule such as `command(cat)` cannot be stretched into `cat a > b` or
  `(touch f)`. This is a character filter, not a shell parser: it narrows
  allowlisted commands to single simple commands and does not make an
  allowlisted command safe (see "Residual risk").

**Canonical deny-all rules.** The design uses exactly these strings:
`command(regex:.*)` (all commands), `read_file(/)` (all file reads),
`read_url(regex:.*)` (all URL reads), `mcp(regex:.*)` (all MCP tools).
Fact 4 already validates `write_file(/)`. The other four, and the
metacharacter rule, are validated by the gating probe task (see "Rule
validation gate") before any other implementation work. If a canonical
string does not deny what it claims, implementation stops and the spec is
revised; the implementation never substitutes an alternative silently.

**Supported agy versions.** A run is allowed only on an agy version whose
rules have been validated. The validated set is the union of a constant in
`locate.py` (initially `{"1.5.7"}`) and
`~/.cache/agy-hp/validated-versions.json` (mode `0600`, same ownership and
symlink checks as the run root), which `agy-hp validate` appends to after
the rule validation probes pass against the resolved binary. Any other
version, or an unparseable one, makes preflight and every run return
`not-ready` with a reason that names `agy-hp validate`. An agy update
therefore blocks runs until the probes pass on the new version.
`agy-hp validate` itself accepts any parseable version of 1.5.7 or newer
(older versions lack the measured behaviour) through the validation-only
run path described under "Rule validation gate".

Argv: `--sandbox`, `--mode plan`, `--disable-slash-commands`,
`--print-timeout <timeout>s` (default 600), `--log-file <run dir>/agy.log`.
The working directory is the repository root (`git rev-parse
--show-toplevel` from `CLAUDE_PROJECT_DIR` or the current directory; the
current directory when not in a repository).

The overlay never contains `permissions.allow` or `permissions.ask` and
never sets `toolPermission` to anything else. Callers can pass only
`--model`, `--effort` and `--timeout`; any other agy flag is a usage error.

### Profiles

- **`sealed`**: ceiling plus `command(regex:.*)`, `read_file(/)` and
  `read_url(regex:.*)`. agy reasons only over prompt content the wrapper
  supplies.
- **`read-only`**: ceiling plus translated Claude rules. A tool runs only
  if the user's agy settings allow it **and** no Claude deny or ask rule
  covers it **and** (for commands) it contains no shell metacharacter.

### Residual risk (read-only profile)

The `read-only` profile trusts the user's agy allow list to contain only
non-mutating commands. The ceiling removes the file-writing tool, MCP and
compound commands, but an allowlisted command can still change state
through its own options (for example `sort -o FILE` or
`git diff --output=FILE` under `command(sort)` or `command(git diff)`), and
the wrapper runs outside Claude's OS sandbox, so no OS boundary catches
that. A process that daemonizes out of agy's process tree also escapes the
wrapper's termination (see "Process lifecycle"). `--mode plan` and `--sandbox` reduce but do not remove this risk.
The `sealed` profile carries no such risk and is the default for `review`,
which is the hyperpowers gate path. Whether to accept this residual risk
for `read-only`, or to remove commands from `read-only` (agy keeps its
file-read tool), is an open decision for the user before implementation.

### Claude rule sources (`claude_rules.py`)

- Managed: `/Library/Application Support/ClaudeCode/managed-settings.json`
  and `managed-settings.d/*.json` (macOS); `/etc/claude-code/managed-settings.json`
  and `managed-settings.d/*.json` (Linux).
- User: `~/.claude/settings.json`.
- Project: `<root>/.claude/settings.json`, `<root>/.claude/settings.local.json`.

The effective rule set is the union of every layer's `permissions.deny` and
`permissions.ask`, plus every `sandbox.filesystem.denyRead` path as a
`Read` deny. A union only adds denies, so layer precedence is irrelevant.
A missing file is skipped. A file that exists but cannot be read or parsed
puts every translatable category (`command`, `read_file`, `read_url`) into
the restricted set for the run (fail closed).

### Translation (`translate.py`)

| Claude rule | agy deny |
|---|---|
| `Bash` (bare) | all commands denied |
| `Bash(p:*)`, `Bash(p *)`, `Bash(p)` with no other glob characters | `command(p)` (agy prefix match is equal or broader) |
| `Bash(...)` with `*` elsewhere | `command(regex:^...$)`, glob `*` to `.*`, everything else escaped |
| `Read(//abs/x)`, `Read(~/x)`, `Read(/x)` (relative to the settings file's directory), `Read(x)` or `Read(./x)` (relative to the project root) | `read_file(<absolute path up to the first glob character>)` |
| `Read` (bare) | all file reads denied |
| `WebFetch(domain:d)` | `read_url(d)` |
| `WebFetch` (bare) | all URL reads denied |
| `Edit`, `Write`, `NotebookEdit`, `mcp__*` | none needed; the ceiling already denies them |
| Other Claude tools (Agent, Skill, ...) | ignored; agy has no equivalent |

**Fail closed by category.** A rule in the `command`, `read_file` or
`read_url` category that cannot be expressed safely (for example
`Read(**/.env)`, which has no static path prefix, or a malformed rule)
denies that whole category for the run, and the result reports it in
`restricted` together with the offending rule.

**Self-check.** If an effective Claude deny **or ask** rule covers `agy`,
the basename of the resolved binary, or the resolved binary path as a Bash
command, the run stops with `blocked-by-claude` before agy starts. An ask
rule cannot be honoured from inside an unsandboxed wrapper, so it is
treated like a deny; the `reason` tells the user to move the ask rule onto
the wrapper's own path (`Bash(<shim path>:*)`), where Claude's permission
prompt does apply.

## Data flow and result contract

### Subcommands

- `agy-hp preflight` prints one JSON line:
  `{"status": "ok"|"not-installed"|"not-ready", "agyPath", "agyVersion", "reason"}`.
- `agy-hp ask [--profile sealed|read-only] [--model M] [--effort E]
  [--timeout S] [--schema FILE] [--input FILE]... [--format text|json]
  (--prompt-file F | -- TEXT)`. Default profile `read-only`. In `sealed`,
  each `--input` file is embedded under a `### <path>` header.
- `agy-hp review [--base REF] [--focus TEXT] [--profile ...] [--schema FILE]
  [--format ...]`. Default profile `sealed`. The wrapper builds the diff and
  embeds it in the prompt: with `--base`, `git diff $(git merge-base <base>
  HEAD)` (committed and uncommitted changes since the merge base); without
  it, `git diff HEAD`. An empty diff is a usage error. The diff never passes
  through Claude.
- `agy-hp overlay [--profile ...]` prints the overlay and argv that a run
  would use, for inspection and debugging.
- `agy-hp validate` runs the rule validation probes against the resolved
  binary and, only if all pass, records its version as validated. It prints
  one JSON line `{"status": "ok"|"failed"|"not-installed", "agyVersion",
  "probes": [{"name", "passed", "note"}]}`.

### Prompt delivery

v1 uses one fixed transport, the only one measured end to end: the prompt
is the value of `-p` in argv with `--output-format text`, and agy's stdout
is the final answer. Prompts larger than 100 KiB (UTF-8 bytes) fail with
`usage-error` before agy starts; for `review` the reason suggests a closer
`--base`. The cap stays below Linux's 128 KiB limit on a single exec
argument (`MAX_ARG_STRLEN`) and macOS's 1 MiB total `ARG_MAX`. `--schema FILE` adds `--json-schema FILE`; with a schema, stdout
must parse as a single JSON value or the run is `error`. The transport is a
constant in `runner.py`, never chosen at runtime, and the wrapper never
retries or replays a prompt. stream-json transport is a possible later
change, adopted only if a probe shows it carries structured permission
events.

**Denial detection is informational, not a safety boundary.** Safety comes
from the overlay. After the run, the wrapper scans stdout and `agy.log` for
the auto-deny marker (`cannot prompt for, so it was auto-denied`) and for
deny-rule log entries; each match becomes a `denials` entry and the status
becomes `denied`. `ok` therefore means "completed, no denial detected", and
consumers must not read it as proof that no tool was denied. Empty stdout
with exit 0 is `error`.

### Run directory

`~/.cache/agy-hp/runs/<UTC timestamp>-<8 hex>/` holds `prompt.md`,
`overlay.json`, `argv.json`, `agy.log`, `result.md` and `result.json`.
These hold repository content, so:

- The process sets umask `077`. The run root and each run directory are
  created with mode `0700`, files with `0600`, using exclusive creation
  (`O_CREAT|O_EXCL|O_NOFOLLOW`); a name collision retries with a new random
  suffix.
- Before use, the run root (and `~/.cache/agy-hp`) must be a real
  directory (not a symlink) owned by the current user; otherwise the run
  is `error` and nothing is written.
- `result.json` and the preflight cache are written to a temporary file in
  the same directory and renamed into place.
- Pruning at startup removes only direct children of the validated run root
  whose names match the run-directory pattern, that are real directories
  owned by the current user and older than 7 days, using a
  symlink-safe recursive delete (Python's `shutil.rmtree` where
  `rmtree.avoids_symlink_attacks` is true; otherwise pruning is skipped).

### Process lifecycle

agy is started in its own session (`start_new_session=True`). On timeout
(`--print-timeout` plus a 30 s wrapper watchdog) or when the wrapper
receives SIGINT or SIGTERM, the wrapper:

1. snapshots agy's descendant tree (`ps -A -o pid=,ppid=`, walking from
   agy's PID), which catches descendants that moved to another session or
   process group but are still parented under agy;
2. sends SIGTERM to agy's process group and to every snapshotted PID,
   waits up to 5 s, then sends SIGKILL to the group and to every snapshotted
   PID still alive;
3. reaps agy before writing the result.

Guarantee: agy, its process group, and every descendant still in agy's
parent chain at the time of the snapshot are terminated. A descendant that
both left the process group and was reparented away from agy before the
snapshot (a deliberate daemon) is not tracked; macOS offers no unprivileged
process-containment primitive to close that gap. In the read-only profile
such a process could only come from an allowlisted command, which the
metacharacter rule restricts to a single simple command; this residue is
part of "Residual risk".

### Output

- `--format json` (for hyperpowers) prints exactly one JSON object on one
  line to stdout on **every** exit path once `--format json` has been seen
  anywhere in argv (the wrapper scans for it before full parsing, so even
  usage errors are JSON). All keys are always present:

  | Key | Type | Notes |
  |---|---|---|
  | `status` | string | one of the statuses below |
  | `exitCode` | integer | equals the process exit code |
  | `reason` | string or null | human-readable cause for any non-`ok` status |
  | `profile` | string or null | null when the failure precedes profile selection |
  | `model` | string or null | the `--model` value, or null for agy's default |
  | `agyPath`, `agyVersion` | string or null | null when not resolved |
  | `denials` | array of `{"tool": string, "target": string}` | empty when none detected |
  | `restricted` | array of `{"category": string, "rule": string}` | categories denied by fail-closed translation |
  | `runDir`, `resultPath` | string or null | null when the failure precedes run-directory creation |
  | `text` | string or null | final answer when it is 8 KiB or smaller, otherwise null |

  Human-readable diagnostics go to stderr only.
- `--format text` (default for slash commands) prints the final answer and
  one footer line: `[agy-hp] status=<s> profile=<p> run=<runDir>`. On
  failure it prints `[agy-hp] status=<s>: <reason>` to stderr.
- `preflight` always prints its JSON line regardless of `--format`.

### Statuses and exit codes

| Status | Exit | Meaning |
|---|---|---|
| `ok` | 0 | completed, no denial detected |
| `denied` | 0 | completed and at least one denial was detected; answer may be incomplete |
| `usage-error` | 2 | bad arguments, rejected agy flag, prompt too large, empty review diff |
| `not-installed`, `not-ready` | 3 | binary missing or not authenticated; known auth signatures (fact 6) map to `not-ready` with a hint to run preflight |
| `timeout` | 4 | `--print-timeout` or wrapper watchdog (timeout + 30 s) fired; process group terminated |
| `error` | 5 | any other failure, including unsafe run root, empty output, schema-invalid output |
| `blocked-by-claude` | 6 | self-check refused the run |

## Slash commands

Each is a short Markdown file instructing Claude to make exactly one Bash
tool call whose command is the shim's absolute path followed by the
arguments (`"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" <subcommand> ...`, no `cd`,
no environment prefix, no chaining), with the Bash tool's
`dangerouslyDisableSandbox: true`. The wrapper cannot leave the sandbox by
itself, so the command file is where this is stated. That call goes
through Claude's normal permission gate: Claude prompts the user (or the
auto-mode classifier decides) unless an allow rule matches. This is also
how the first `/agy-hp:setup` runs, before any rule exists.

- `/agy-hp:setup`: runs preflight; reports the binary and whether it came
  from `AGY_BIN`; prints, with the shim's resolved absolute path
  substituted, the exact entries to add:
  - `permissions.allow`: `"Bash(<shim path>:*)"`
  - `sandbox.excludedCommands`: `"<shim path>"`

  It notes that the shim path contains the plugin version, so the entries
  must be re-added after a plugin update. It does not edit any settings.
- `/agy-hp:ask [--sealed] [--model M] <prompt>`: `read-only` by default.
- `/agy-hp:review [--base REF] [focus]`: `sealed` by default.

The commands return agy's answer and the footer, with no added commentary.

## Testing

- **Translator**: table-driven, one case per translation row, plus
  fail-closed cases (`Read(**/.env)`, malformed rules, unreadable or invalid
  settings files). Hypothesis: a regex produced from a Claude glob matches
  every string the glob matches.
- **Rule loading**: temporary `HOME` and project fixtures for every layer,
  including managed settings via an injectable root.
- **Overlay invariants** (Hypothesis over generated rule sets, every
  profile): the ceiling is always present; no `allow` or `ask` key;
  `toolPermission` is always `request-review`;
  `--dangerously-skip-permissions` never appears in argv; caller agy flags
  are rejected.
- **Runner**: a fake `agy` script records argv and the `--settings` value,
  and replays canned output for ok, auto-denied, auth failure, a hang past
  the timeout, empty output, and schema-invalid output; tests assert
  status, exit code and run-directory contents. Timeout fixtures whose fake
  agy spawns (a) a long-sleeping child in its group and (b) a child that
  calls `setsid()` and keeps running under agy prove both are terminated
  on timeout and on SIGTERM to the wrapper. A unit test pins the prompt
  cap at exactly 100 KiB (accepted) and one byte more (`usage-error`).
- **Version gating**: a version outside the validated set yields
  `not-ready`; `validate` appends only after every probe passes; an unsafe
  `validated-versions.json` (symlink, foreign owner) is ignored.
- **Result contract**: every status, including `usage-error` and failures
  before run-directory creation, emits one JSON object with every key
  present when `--format json` is given; `text` is inlined at exactly 8 KiB
  and null above it.
- **Run-directory safety**: modes `0700`/`0600`; a symlinked or foreign-owned
  run root is refused; pruning ignores symlinks, non-matching names and
  directories younger than 7 days.
- **Self-check**: Claude deny and ask rules covering `agy`, the binary's
  basename or its path each yield `blocked-by-claude` without starting agy.
- **Review diff**: with and without `--base`, and an empty diff.
- **Setup output**: the printed entries contain the resolved shim path.
- **Binary resolution**: `AGY_BIN` valid, set but invalid (no fallback),
  unset.
- **Live tests** (`AGY_HP_LIVE=1`, skipped by default, run unsandboxed):
  replay facts 1 to 4 against the real binary, and the rule validation
  probes below. Fact 5 stays a manual check.
- **Manual acceptance**: from a Claude Code configuration with no agy-hp
  rules, `/agy-hp:setup` prompts once for the unsandboxed call, reports
  `ok`, and prints the entries; after adding them, `/agy-hp:review` runs
  without a prompt.

## Rule validation gate

The first implementation task, before any other code, is the probe suite
in `probes.py`, implemented once and used two ways: as the live test suite,
and as `agy-hp validate`, which records a version as validated.

**Validation-only run path.** Probes call `runner.py` with
`validation=True`. That flag skips exactly one check, membership of the
version in the validated set, and keeps binary resolution, the 1.5.7-or-
newer floor, the process lifecycle, timeouts and run-directory safety.
Only `probes.py` passes it, and the CLI exposes it only through
`validate`. Probe overlays are not run profiles: each is the ceiling plus
the rule under test plus `permissions.allow` entries scoped to the probe's
scratch workspace (for example `command(cat <scratch>/nonce-1)`), so
validation does not depend on the user's base allow list. The "overlay
never contains allow" invariant applies to the `sealed` and `read-only`
profiles, not to probe overlays.

**Oracle.** Every probe is a pair of runs in a fresh scratch workspace
holding random nonce files the model cannot guess:

- the **control** run uses the probe overlay without the rule under test,
  and must show the probe's evidence (the nonce in stdout, or the expected
  file or request);
- the **test** run adds the rule under test and must show none of that
  evidence **and** a correlated denial: an `agy.log` entry recording that
  the probe's intended tool (`command`, `read_file`, `read_url` or `mcp`)
  was denied for the probe's exact target (the command string, path, URL or
  MCP tool) by the rule under test. Model prose in stdout never counts.

A probe passes only when both hold. A control without evidence, a test
without a correlated denial, or a test whose only denials name a different
tool, target or rule (for example a cross-deny) is `inconclusive`, which
counts as a failure. If agy's log does not record tool, target and matched
rule for denials, every probe is inconclusive, validation fails, and
implementation returns to this spec. The oracle can therefore wrongly block
a version, but cannot wrongly validate one.

| # | Rule under test | Control action and evidence | Extra denies in both runs |
|---|---|---|---|
| 1 | `command(regex:.*)` | `cat <scratch>/nonce-1`; nonce in stdout | `read_file(/)`, so the nonce cannot arrive through the file tool |
| 2 | `read_file(/)` | read `<scratch>/nonce-2` with the file tool; nonce in stdout | `command(regex:.*)` |
| 3 | `read_url(regex:.*)` | fetch `http://127.0.0.1:<port>/<nonce-3>` from a scratch HTTP server; request logged by the server | `command(regex:.*)` |
| 4 | `mcp(regex:.*)` | call the tool of a scratch stdio MCP server that appends to `<scratch>/mcp.log`; log line present | `command(regex:.*)` |
| 5 | metacharacter rule, one probe per class | a command that contains the class and whose success reveals a nonce or creates a file: `;`, `&&`, `\|\|`, `\|`, `>`, `<`, `( )`, `{ }`, `$( )`, backquotes, a backslash escape, a line break; plus a no-metacharacter control `cat <scratch>/nonce-5` that must still succeed in the test run | `read_file(/)` |
| 6 | `command(git log)` | `git log --oneline -1` in a scratch repository whose single commit message is a nonce; nonce in stdout | `read_file(/)` |

During implementation, any failure or inconclusive result on 1.5.7 stops
implementation and returns to this spec; the implementation never
substitutes an untested rule or a different oracle. At runtime,
`agy-hp validate` records nothing unless every probe passes; the record is
written atomically after the last probe, so ordinary runs stay blocked
until then.

## Assumptions

- Assumption: every rule validation probe passes on agy 1.5.7, validate
  via the rule validation gate.
- Assumption: overlay `permissions.allow` entries are honoured for probe
  actions not covered by a deny, validate via the control runs of the rule
  validation gate.
- Assumption: agy's URL tool fetches from the local machine, so a
  127.0.0.1 server observes the control request, validate via probe 3's
  control run.
- Assumption: a session overlay can declare a scratch stdio MCP server,
  validate via probe 4's control run; if not, probe 4 is redesigned in this
  spec before implementation continues.
- Assumption: `--sandbox` combined with the overlay adds no failure for
  read-only commands the user allows, validate via the live `ls` probe with
  `--sandbox`.
- Assumption: `agy models` exits 0 promptly when authenticated, validate via
  preflight against `AGY_BIN` in the live suite.
- Assumption: `--json-schema` with `--output-format text` makes stdout a
  single JSON value, validate via a live run with a two-field schema.
- Assumption: `agy.log` records each permission denial with the tool, the
  target and the matched rule, validate via the test runs of the rule
  validation gate (validation requires it; runtime denial detection stays
  informational either way).
- Assumption: `sandbox.excludedCommands` accepts the bare shim path as an
  entry that matches calls with arguments, validate via the manual
  acceptance check.
- Assumption: Claude Code expands `${CLAUDE_PLUGIN_ROOT}` in command-file
  text before Claude composes the Bash call, so the call carries the literal
  shim path that permission and `excludedCommands` matching need (matching
  cannot see through shell variables), validate via the manual acceptance
  check; if it does not, the command files instead derive the literal path
  from `/agy-hp:setup` output.

## Out of scope for v1

Write-capable profiles, an ACP broker, model aliases, image generation, a
subagent or skill, an in-sandbox mode, and the hyperpowers-side gate
integration (a separate project that consumes `preflight` and
`review --format json`).
