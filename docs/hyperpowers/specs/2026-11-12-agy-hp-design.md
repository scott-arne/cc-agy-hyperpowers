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

- **Read-only.** No profile in v1 lets agy write files or run commands that
  the user's agy allow list does not explicitly permit. A write-capable
  profile is future work behind the same CLI.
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
    runner.py           # argv, process, timeout, outcome, run directory
    cli.py              # preflight | ask | review | overlay
  commands/setup.md, ask.md, review.md
tests/
pyproject.toml          # ruff, mypy, pytest config; dev deps only
```

`translate.py` and `overlay.py` are pure functions over JSON-compatible
data. Only `locate.py` and `runner.py` start processes. `cli.py` parses
arguments and wires the modules; it holds no policy.

## Binary resolution (`locate.py`)

1. If `AGY_BIN` is set: it must be an existing executable file, otherwise
   `not-installed` with reason `AGY_BIN=<value> is not an executable file`.
   No fallback.
2. Otherwise the first of: `agy` on `PATH`, `~/.local/bin/agy`,
   `/opt/antigravity/bin/agy`, `/usr/local/bin/agy`.
3. Otherwise `not-installed` with the install hint.

Version: `<bin> --version` with stdin closed, first `N.N[.N]` match.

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
- `permissions.deny` includes `write_file(/)` and an all-MCP deny.

Argv: `--sandbox`, `--mode plan`, `--disable-slash-commands`,
`--print-timeout <timeout>s` (default 600), `--log-file <run dir>/agy.log`.
The working directory is the repository root (`git rev-parse
--show-toplevel` from `CLAUDE_PROJECT_DIR` or the current directory; the
current directory when not in a repository).

The overlay never contains `permissions.allow` or `permissions.ask` and
never sets `toolPermission` to anything else. Callers can pass only
`--model`, `--effort` and `--timeout`; any other agy flag is a usage error.

### Profiles

- **`sealed`**: ceiling plus deny-all rules for commands, file reads and URL
  reads. agy reasons only over prompt content the wrapper supplies.
- **`read-only`**: ceiling plus translated Claude rules. A tool runs only
  if the user's agy settings allow it **and** no Claude deny or ask rule
  covers it.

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

**Self-check.** If an effective Claude deny rule covers `agy` or the
resolved binary path as a Bash command, the run stops with
`blocked-by-claude` before agy starts.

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

### Prompt delivery

The prompt is sent on stdin with `--input-format stream-json
--output-format stream-json`, which avoids argv size limits and should
carry structured tool and denial events. `--schema FILE` maps to
`--json-schema FILE`. If stream-json does not expose denials, the fallback
is the prompt in argv capped at 256 KiB (larger prompts fail with a usage
error) with `--output-format text` and detection of the auto-deny text.

### Run directory

`~/.cache/agy-hp/runs/<UTC timestamp>-<8 hex>/` holds `prompt.md`,
`overlay.json`, `argv.json`, `events.jsonl`, `agy.log`, `result.md` and
`result.json`. Runs older than 7 days are pruned at startup.

### Output

- `--format json` (for hyperpowers) prints one line:
  `{"status", "profile", "model", "exitCode", "denials": [{"tool", "target"}],
  "restricted": [{"category", "rule"}], "runDir", "resultPath", "text"}`.
  `text` is inlined only when the result is 8 KiB or smaller, otherwise
  `null` and the caller reads `resultPath`.
- `--format text` (default for slash commands) prints the final answer and
  one footer line: `[agy-hp] status=<s> profile=<p> run=<runDir>`.

### Statuses and exit codes

| Status | Exit | Meaning |
|---|---|---|
| `ok` | 0 | completed, no denials |
| `denied` | 0 | completed but at least one tool was auto-denied; answer may be incomplete |
| (usage) | 2 | bad arguments, rejected agy flag, prompt too large |
| `not-installed`, `not-ready` | 3 | binary missing or not authenticated; known auth signatures (fact 6) map to `not-ready` with a hint to run preflight |
| `timeout` | 4 | `--print-timeout` or wrapper watchdog (timeout + 30 s) fired |
| `error` | 5 | any other agy failure |
| `blocked-by-claude` | 6 | self-check refused the run |

## Slash commands

Each is a short Markdown file making one Bash call to
`${CLAUDE_PLUGIN_ROOT}/bin/agy-hp` outside the sandbox.

- `/agy-hp:setup`: runs preflight; reports the binary and whether it came
  from `AGY_BIN`; prints the Claude allow rule and `excludedCommands` entry
  to add. It does not edit any settings.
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
- **Runner**: a fake `agy` script records argv, the `--settings` value and
  stdin, and replays canned output for ok, auto-denied, auth failure, a hang
  past the timeout, and malformed output; tests assert status, exit code
  and run-directory contents.
- **Binary resolution**: `AGY_BIN` valid, set but invalid (no fallback),
  unset.
- **Live tests** (`AGY_HP_LIVE=1`, skipped by default, run unsandboxed):
  replay facts 1 to 4 against the real binary, and validate the assumptions
  below. Fact 5 stays a manual check.

## Assumptions

- Assumption: `command(regex:.*)` denies every command, validate via a live
  probe asking agy to run a base-allowed command under that overlay.
- Assumption: an all-MCP deny can be written as an agy rule (candidate
  `mcp(regex:.*)` or `mcp(*/*)`), validate via a live probe with an MCP
  server configured, and read agy's settings schema.
- Assumption: `read_file(/)` denies all file reads and `read_url(regex:.*)`
  denies all URL reads, validate via live probes reading a base-allowed path
  and fetching a base-allowed domain.
- Assumption: agy's `command(...)` rules match by prefix, validate via a live
  probe where `command(git log)` denies `git log --oneline`.
- Assumption: `--input-format stream-json` with `--output-format stream-json`
  accepts a single prompt on stdin and its events identify auto-denied
  tools, validate via a live run capturing `events.jsonl` with a denied tool;
  on failure use the argv fallback.
- Assumption: `--sandbox` combined with the overlay adds no failure for
  read-only commands the user allows, validate via the live `ls` probe with
  `--sandbox`.
- Assumption: `agy models` exits 0 promptly when authenticated, validate via
  preflight against `AGY_BIN` in the live suite.
- Assumption: `--json-schema` constrains the final message in stream-json
  mode, validate via a live run with a two-field schema.

## Out of scope for v1

Write-capable profiles, an ACP broker, model aliases, image generation, a
subagent or skill, an in-sandbox mode, and the hyperpowers-side gate
integration (a separate project that consumes `preflight` and
`review --format json`).
