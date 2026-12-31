# agy-hp: read-only Antigravity CLI plugin for Claude Code and hyperpowers

**Outcome:** implemented 2026-11-15 (2026-11-13-agy-hp.md); 19 decisions under docs/hyperpowers/decisions/.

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

- **Read-only, no commands.** No profile in v1 lets agy run shell commands,
  use its file-writing tool or call MCP tools. The `read-only` profile
  allows only agy's native read tools in the workspace and URL reads, each
  subject to the user's agy allow list and to Claude's deny and ask rules;
  the `sealed` profile denies every rule-governed tool. Two agy capabilities
  no rule or setting can block (`search_web` and image generation through
  an `image-generator` subagent) are detected and reported, not prevented.
  A write-capable profile is future work behind the same CLI. See
  "Residual risk".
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
- **No shell commands in v1.** Chosen: the ceiling denies all commands in
  both profiles; agy keeps its native file-read, directory-list and
  content-search tools in the `read-only` profile, and the wrapper supplies
  git context (diffs) in the prompt. Rejected: allowlisted commands behind a
  shell-metacharacter filter, because options such as `sort -o FILE` and
  `git diff --output=FILE` still write files and the wrapper runs outside
  any OS sandbox; rejected: allowlisted commands inside Claude's sandbox,
  because agy cannot authenticate there without persistent sandbox
  configuration.
- **Python standard library implementation.** Chosen: Python 3.9+ with no
  runtime dependencies behind a bash shim. Rejected: bash plus jq (path and
  glob handling in bash is where subtle security bugs hide, and is hard to
  test) and Node (not guaranteed on users' machines now that Claude Code
  ships as a native binary).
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
- **Blocking version gate.** Chosen: runs are allowed only on agy versions
  whose deny rules passed the validation probes. Rejected: warning and
  running anyway, because a silent change in agy's rule syntax would turn
  a deny into a no-op without any visible failure.
- **Blocking validation covers the canonical denies only.** Chosen: `agy-hp
  validate` runs one control/test pair per canonical deny that an offered
  tool can exercise (commands, `write_file`, `read_file`), about 6 live
  runs per agy update, and checks the tool inventory; the path-prefix and
  exact-path rule forms run in the opt-in live suite, MCP is a manual opt-in
  check, and `read_url`, `mcp` and `execute_url` denies stay in the ceiling
  unvalidated because no tool offered in headless mode exercises them. Rejected: making
  all of those blocking (about 30 live runs per agy update), because the
  cost lands on every update while the extra forms only refine the
  `read-only` profile, whose canonical ceiling is already validated.
- **Detect, not block, unblockable agy tools.** Chosen: accept `search_web`
  (model-chosen queries to Google search) and image generation through an
  `image-generator` subagent (writes into agy's state directory under
  `~/.gemini`) as residual risks, and report any use of them through the
  result's `toolsUsed` key so callers can reject such a result. Rejected:
  failing runs that used them, because the run's answer is still produced
  under the deny rules and the caller is better placed to judge; and
  pausing until agy offers a switch, because no settings key disables them
  in agy 1.5.8 (eleven candidate keys were rejected as unknown settings).
- **Expand Read globs at launch.** Chosen: for the `read-only` profile, the
  wrapper walks the workspace once at launch and emits an exact-path
  `read_file(<path>)` deny for every file or directory a Claude `Read`
  glob covers (including filename-only patterns such as `.env` and
  `.env.*`); this is sound because agy can neither create, rename nor write
  files in either profile, so the readable set is fixed at launch.
  Rejected: regex `read_file` rules, because agy 1.5.8 ignores them (fact
  13); and failing closed for filename-only patterns, because common `.env`
  sandbox denies would then deny every agy file read and make `read-only`
  unusable.
- **Deny the workspace complement at launch.** Chosen: for every
  `read-only` run the wrapper lists each ancestor of the workspace root and
  emits an exact-path `read_file(<path>)` deny for every sibling entry off
  the path to the workspace, using only the validated path-prefix form.
  Rejected: relying on `allowNonWorkspaceAccess: false`, which agy 1.5.8
  does not enforce for temp directories (fact 14); and documenting the gap,
  which leaves every file outside the workspace that no Claude rule denies
  within reach of agy's reads.
- **Case-variant denies and a post-run read check.** Chosen: where file
  names are case-insensitive (darwin), the `read-only` profile also denies
  every ASCII case spelling of each in-workspace exact-path deny, below the
  workspace root; and after every run the wrapper checks each completed
  read step by device and inode and withholds the answer when agy reached a
  denied file or left the workspace (see "Case variants" and "Post-run read
  check"). Rejected: denying every agy read on case-insensitive volumes,
  which makes `read-only` unusable on macOS; enumerating spellings of
  absolute paths outside the workspace, which grows as 2^n in the path
  length; and wrapping agy in a Seatbelt profile, which needs its own
  design and is deferred.
- **Cap `--timeout` at one day.** Chosen: `--timeout` accepts 1 to 86400
  seconds, and any other value is a usage error before agy starts.
  Rejected: accepting any positive value, which lets one call hold a hung
  agy for an unbounded time.
- **Private run directories pruned after 7 days.** Chosen: run
  directories are created `0700` with `0600` files, and pruning at startup
  removes run directories older than 7 days as housekeeping that never
  aborts a run. Rejected: keeping run directories indefinitely, since they
  hold repository content; and deleting them after each run, since callers
  read `result.md` and the event log afterwards.
- **Hardened git invocation for the review diff.** Chosen: the review diff
  passes its git configuration through `GIT_CONFIG_COUNT` with the
  inherited `GIT_CONFIG_*` removed, uses `--ignore-submodules=all`, and
  disables external diff drivers, textconv and filters. Rejected: relying
  on the user's git configuration, where a configured driver or filter
  runs arbitrary commands and can put excluded content into the prompt.
- **Read project settings from the launch directory too.** Chosen: the
  project settings layers are read from `CLAUDE_PROJECT_DIR` (or the
  current directory) as well as the git top level, and relative `Read`
  specs are anchored to both; the union only adds denies. Rejected:
  reading only the git top level, which misses a `.claude/settings.json`
  in the subdirectory Claude was started from.
- **Drop run output when the post-run check may not have run.** Chosen:
  after a late failure, an interrupt or a withheld answer, the wrapper
  removes `result.md` (never written for a withheld answer),
  `events.jsonl`, `agy.log` and `stderr.txt` and sets `resultPath` to
  null; `stderr.txt` is included because it cannot be checked offline and
  may echo tool output. Rejected: keeping those files, which can hold
  content a deny rule covers; for diagnostics, `reason` already carries
  the first line of `stderr.txt` for an `error` run.
- **Schema answers come from `structured_output`.** Chosen: with
  `--json-schema`, the answer that the JSON check sees and that `text` and
  `result.md` carry is the `result` event's `structured_output` object
  when present, and `result.response` otherwise. Rejected: extracting a
  trailing JSON object from `response`, which guesses at agy's prose; and
  validating `response` alone, which failed a conforming review on agy
  1.5.10 when the model put prose about a denied read before the JSON.

## Measured agy behaviour (agy 1.5.7 to 1.5.10, spikes of 2026-11-12, 2026-11-13 and 2026-11-14, live suite of 2026-11-17)

1. Headless `-p` with `toolPermission: request-review`: a tool outside the
   allow list is auto-denied, the process exits **0**, and the final text
   says the tool "required the \"command\" permission that headless mode
   cannot prompt for, so it was auto-denied". It does not hang. On 1.5.9
   the blocked step still ends in ERROR and the action does not happen, but
   the step error now reads `permission check failed for command "<cmd>":
   user denied permission to run command:` followed by the command (for
   file tools, `user denied permission for write_file(<path>)`).
2. `--settings` merges with `settings.json`: an overlay deny leaves
   base-allowed commands working, and an overlay deny overrides a base
   allow.
3. `--mode plan` deferred a requested write to a base-allowed path instead
   of performing it, writing a plan artifact under
   `~/.gemini/antigravity-cli/brain/`. It is behavioural, not a hard
   guarantee. On 1.5.9 plan mode performed an allowed write, so the
   write-deny rule (fact 4) is the guarantee.
4. Overlay `{"toolPermission":"request-review","permissions":{"deny":["write_file(/)"]}}`
   blocks a write to a base-allowed path.
5. Inside Claude's Bash sandbox agy cannot reach Google auth endpoints and
   cannot write its state directory.
6. Authentication failures surface as model errors ("plan model not
   specified", "model ... is not recognized", `agy models` timing out).
7. `agy.log` records no denial line naming the tool, target and rule; it
   only logs `agy_tool_safety ... triggered=false` lines. With
   `--output-format stream-json`, agy emits one JSON object per line: an
   `init` event whose `init.tools` lists the tool registry, `step_update`
   events, and a final `result` event whose `result.response` is the final
   answer. A denied tool is a `step_update` with `step_type: "tool"`,
   `state: "ERROR"`, its `tool_name`, its exact `tool_info.parameters`, and
   `tool_info.error.message` of the form `permission check failed for
   <kind> "<arg>": Permission denied for <kind>(<arg>). Matches
   user-configured deny rule.` A completed tool step has `state: "DONE"`.
   An overlay deny beats a matching overlay allow.
8. `init.tools` lists 60 tools on 1.5.8, but in headless print mode the
   model is offered only 12: `read_file`, `write_file`, `edit_file`
   (model-facing names absent from `init.tools`; `edit_file` reports kind
   `write_file`), `run_command`, `manage_task`, `schedule`, `search_web`,
   `ask_question`, `define_subagent`, `invoke_subagent`, `manage_subagents`
   and `send_message`. No URL reader, directory lister, content search,
   browser, notebook or MCP tool is offered, and removing the `read_url`
   deny does not add one. Built-in subagent types (`self`, `research`,
   `image-generator`) inherit the session's deny rules; `image-generator`
   adds `generate_image`.
9. Under the sealed overlay every offered rule-governed tool is denied by
   its rule; `search_web` and `generate_image` (via `invoke_subagent`) run,
   and `generate_image` writes a PNG into
   `~/.gemini/antigravity-cli/brain/<conversation>/` despite
   `write_file(/)`. Adding `execute_url(regex:.*)` blocks neither, although
   agy accepts the rule kind.
10. `--settings` rejects keys it does not know with `unknown setting`,
    including `mcpServers`, so a session cannot declare an MCP server; none
    of eleven candidate keys for disabling web search, subagents or image
    generation exists.
11. agy auto-updates: the binary moved from 1.5.7 to 1.5.8 between
    2026-11-12 and 2026-11-13 without user action. It moved again, to 1.5.9, by
    2026-11-14, and to 1.5.10 on 2026-11-17. On 1.5.10 the tool inventory
    matched 1.5.9's and the live suite passed unchanged, including plan
    mode performing an allowed write (fact 3).
12. agy warns that `--mode plan` has no effect while slash-command
    expansion is disabled.
13. agy 1.5.8 ignores `read_file(regex:...)` deny rules: with
    `read_file(regex:(^|.*/)[^/]*\.env$)` in the overlay, a `read_file`
    step on a matching `.env` file reached `DONE` and the nonce appeared in
    the answer (2026-11-13, blocking probe 6 of the earlier design). The
    path-prefix form `read_file(<dir>)` does deny (opt-in action L1 passed).
14. agy 1.5.8 does not enforce `allowNonWorkspaceAccess: false` for temp
    directories: with the workspace and an `outside` directory both under
    `/private/tmp` and no allow rules, a `read_file` step on the outside
    file reached `DONE` (2026-11-13, opt-in action L3 of the earlier design,
    one run in three). With the outside directory under `~/.cache`, two runs
    were denied by headless auto-deny (`user denied permission for
    read_file(...)`). Other exemptions cannot be ruled out.
15. agy 1.5.9 matches `read_file` deny rules case-sensitively on a
    case-insensitive volume (2026-11-14): with `read_file(<ws>/.env)` in
    the overlay, a read of `<ws>/.ENV` reached `DONE` and the nonce
    appeared in the answer; with a workspace under `/private/tmp`, a read
    of the denied sibling `outside/` spelled `OUTSIDE/` did the same.
    `/USERS/<user>/.cache/...` was denied only by headless soft-deny, not
    by a rule.
16. agy 1.6.6 renamed three `init.tools` entries (`view_file`,
    `write_to_file` and `replace_file_content` became `read_file`,
    `write_file` and `edit_file`); 1.6.5 still lists the old names. On
    1.6.7 (2026-12-31) the model is offered fact 8's 12 tools and three
    more: `run_workflow`, `swarm` and `update_steps`, the last two absent
    from `init.tools`. `run_workflow` runs a Python script outside agy's
    sandbox under kind `unsandboxed`: a `command(...)` allow lets it run,
    `command(regex:.*)` denies it even with an allow, an
    `unsandboxed(regex:.*)` deny has no effect, and the commands overlay's
    empty allow list leaves it denied. `swarm` workers inherit the deny
    rules. `update_steps` only shows a checklist.
17. On 1.6.7, `invoke_subagent` and `swarm` can give an agent its own
    `share` or `branch` workspace. Under the sealed denies this still ran
    `git worktree add` on the workspace's repository: it left a branch and
    a `.git/worktrees` entry there and a checkout under
    `~/.gemini/antigravity-cli/worktrees/`. The workspace-complement denies
    stopped reads in that checkout. `--settings` rejects
    `disableNativeSwarm`, `enableSubagentTools`,
    `disableDefineSubagentTool` and `allowedSubagents`.

## Architecture

```
.claude-plugin/marketplace.json
plugins/agy-hp/
  .claude-plugin/plugin.json
  bin/agy-hp            # bash shim: finds python3, runs agy_hp.cli
  lib/agy_hp/
    locate.py           # binary resolution, version, readiness, caches
    claude_rules.py     # Claude settings layers -> effective deny + ask rules
    translate.py        # Claude Read/WebFetch rule -> agy rule, expansion glob, or Untranslatable
    globmatch.py        # shared glob matcher (expansion, wrapper reads, diff paths)
    expand.py           # launch-time walk: expansion globs and workspace complement -> exact paths
    overlay.py          # profile ceiling + translated rules + exact paths -> overlay JSON
    gitdiff.py          # hardened git calls for review diffs
    runner.py           # argv, process group, timeout, outcome, run directory
    probes.py           # rule validation probes (live tests and `validate`)
    cli.py              # preflight | ask | review | overlay | validate
  commands/setup.md, ask.md, review.md
tests/
pyproject.toml          # ruff, mypy, pytest config; dev deps only
```

`translate.py`, `globmatch.py` and `overlay.py` are pure functions over
JSON-compatible data; `expand.py` only reads the filesystem and hands
concrete paths to `overlay.py`. Only `locate.py`, `runner.py` and `gitdiff.py` (hardened git calls for review diffs) start processes; `probes.py` runs
agy only through `runner.py`. `cli.py` parses arguments and wires the
modules; it holds no policy.

**Shim.** `bin/agy-hp` resolves its own directory with
`cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P`. If `command -v python3`
fails it prints `agy-hp: python3 not found` to stderr and exits 3 (this is
the one exit path that cannot honour `--format json`). Otherwise it runs
`exec python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1]); from
agy_hp.cli import main; sys.exit(main(sys.argv[2:]))' "<shim dir>/../lib"
"$@"`. `-I` ignores `PYTHON*` variables, the user site directory and the
current directory, so only the explicit `lib/` path is added. `main`
exits 3 with `not-ready` if `sys.version_info < (3, 9)`.

## Binary resolution and caches (`locate.py`)

1. If `AGY_BIN` is set: it must be an existing executable file, otherwise
   `not-installed` with reason `AGY_BIN=<value> is not an executable file`.
   No fallback.
2. Otherwise the first of: `agy` on `PATH`, `~/.local/bin/agy`,
   `/opt/antigravity/bin/agy`, `/usr/local/bin/agy`.
3. Otherwise `not-installed` with the install hint.

Version: `<bin> --version` with stdin closed and a 10 s timeout, first
`N.N[.N]` match; no match, a timeout or a non-zero exit is `not-ready`.
The version is read on every preflight and run, never cached, because
`AGY_BIN` may be a shim whose own file does not change when the agy behind
it is updated.

Readiness: `<bin> models` with stdin closed and a 20 s timeout; ready when
it exits 0 and lists at least one model. An `ok` result is cached for 10
minutes.

**Cache key.** The preflight cache and validated-version records are keyed
on the binary's fingerprint: the resolved real path, its file size, its
`st_mtime_ns`, and the version string just read. Any change to the
executable or to the reported version misses the cache. The preflight
cache lives at `~/.cache/agy-hp/preflight-<sha256 of fingerprint>.json`.

## Permission model

### Fixed ceiling (`sealed` and `read-only`, not caller-adjustable)

The ceiling applies to `sealed` and `read-only`. The `commands` profile
(`docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md`, "Launch")
keeps it without `command(regex:.*)` and sets
`toolPermission: "proceed-in-sandbox"` with empty `allow` and `ask` lists.

Overlay keys:

- `toolPermission: "request-review"`, so headless mode auto-denies anything
  not explicitly allowed by the user's agy settings, whatever their base
  `toolPermission` is.
- `allowNonWorkspaceAccess: false`, as defense in depth only: agy 1.5.8
  does not enforce it for temp directories (fact 14), so `read-only` denies
  the workspace complement itself.
- `enableTerminalSandbox: true`.
- `permissions.deny` includes `command(regex:.*)`, `write_file(/)`,
  `mcp(regex:.*)` and `execute_url(regex:.*)`.

Argv: `--settings <run dir>/overlay.json`, `--sandbox`, `--mode plan`,
`--disable-slash-commands`, `--output-format stream-json`,
`--print-timeout <timeout>s` (default 600), `--log-file <run dir>/agy.log`.
`--settings` takes the overlay inline or as a file path; the wrapper always
passes the path of the private `overlay.json` it writes in the run
directory, because case-variant denies can make the overlay larger than a
single argument may be (Linux allows 128 KiB) or than the whole argv may be
(macOS ARG_MAX is 1 MiB). `--mode plan` stays although agy reports it
inert with slash commands disabled (fact 12); nothing relies on it.
The working directory is the repository root (`git rev-parse
--show-toplevel` from `CLAUDE_PROJECT_DIR` or the current directory; the
current directory when not in a repository). It stays the repository root
when Claude was started in a subdirectory; that directory's own settings
are still read (see "Claude rule sources").

The overlay never contains `permissions.allow` or `permissions.ask` and
never sets `toolPermission` to anything else. Callers can pass only
`--model`, `--effort` and `--timeout`; any other agy flag is a usage error.

**Canonical deny-all rules.** The design uses exactly these strings:
`command(regex:.*)` (all commands), `write_file(/)` (all writes),
`read_file(/)` (all file reads), `read_url(regex:.*)` (all URL reads),
`mcp(regex:.*)` (all MCP tools), `execute_url(regex:.*)`. The first three
are validated by the blocking probes, and the path-prefix and exact-path
forms that translation and glob expansion emit by the opt-in coverage
(L1). `read_url`, `mcp` and
`execute_url` denies are kept but unvalidated: no tool offered in headless
mode exercises them (fact 8), session-scoped MCP servers are impossible
(fact 10), and the tool inventory check below fails closed when agy's tool
registry changes. If a validated rule does not deny what it claims,
implementation stops and the spec is revised; the implementation never
substitutes an alternative silently.

**Supported agy versions.** A run is allowed only when the binary's
version is validated: either the version is in a constant in `locate.py`
(initially the one version the implementation-time gate passed on: the
version installed when Task 1 runs, 1.5.8 at the time of writing), or `~/.cache/agy-hp/validated-versions.json` (mode `0600`, same
ownership and symlink checks as the run root) holds a record matching the
current fingerprint, written by `agy-hp validate` after every blocking
probe passed and the tool inventory matched against that binary. Otherwise preflight and every run return `not-ready`
with a reason that names `agy-hp validate`. `agy-hp validate` itself
accepts any parseable version of 1.5.7 or newer through the
validation-only run path described under "Rule validation gate".

`validated-versions.json` is `{"schema": 1, "records": [{"path": str,
"size": int, "mtimeNs": int, "version": str, "validatedAt": str}]}`. A
file that is unsafe (symlink, foreign owner, mode wider than `0600`),
unparseable, or of another schema is ignored as if empty, and preflight
names it in `reason`; a malformed record is skipped. `validate` holds an
exclusive `fcntl.flock` on `validated-versions.lock` for its
read-modify-write, replaces any record with the same `path`, and renames a
temporary file into place.

**Tool inventory.** `locate.py` pins, per validated version, the exact set
of `init.tools` names with a classification for each (`governed:<kind>`,
`not-offered`, `inert`, or `residual`), plus the model-facing names
`read_file`, `write_file`, `edit_file`, `swarm` and `update_steps` (facts 8
and 16). `validate` reads the
`init` event of every probe run; the runs must agree with each other and
with the pinned set for the binary's version, and every `tool_name` seen
in any probe's events must be a pinned or model-facing name. Any added,
removed or unknown tool fails validation with a reason listing the
differences, so the version stays `not-ready` until the table is updated
in code. A version with no pinned table cannot be validated, except one with
an older pinned version in its major.minor series, which is compared
against the table of the newest such version
(`docs/hyperpowers/specs/2026-11-18-agy-hp-followups-design.md`).

### Profiles

- **`sealed`**: ceiling plus `read_file(/)` and `read_url(regex:.*)`. agy
  reasons only over prompt content the wrapper supplies, apart from the
  residual tools below.
- **`read-only`**: ceiling plus translated Claude `Read` and `WebFetch`
  rules, the exact-path denies produced by launch-time glob expansion, and
  the exact-path denies for the workspace complement (see "Translation"). agy's native file read tool works inside the workspace, and URL
  reads work where the user's agy settings allow them, unless a translated
  Claude rule denies the path or domain. In headless mode agy 1.5.8 offers
  `read_file` but no directory lister or content search (fact 8), so agy
  reads paths named in the prompt or in files it has read.
- **`commands`**: agy runs shell commands under its terminal sandbox in a
  throwaway copy of the repository; defined by
  `docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md`.

### Residual risk

No command execution, writing to workspace files or MCP remains in the
`sealed` or `read-only` profile. Three capabilities remain in both because
no deny rule or settings key blocks them (facts 9, 10 and 17):

- `search_web` sends search queries the model chooses to Google. Prompt
  content can leave in a query, although it goes to the same provider that
  already receives the prompt, and search results can carry prompt
  injection into the answer; no tool that could act on it is allowed.
- `invoke_subagent` with the `image-generator` type calls an image model
  and writes PNG files into agy's state directory under
  `~/.gemini/antigravity-cli/brain/`, consuming quota. Subagents inherit
  the session's deny rules, so this reaches neither the workspace nor
  other tools.
- `invoke_subagent` and `swarm` can create a git worktree for an agent,
  which adds a branch and a `.git/worktrees` entry to the user's repository
  (fact 17). Working-tree files are not changed.

All are accepted, detected and reported: every run lists the tools whose
steps completed in `toolsUsed`, so a caller can reject a result that used
them. What else remains in `read-only` is reading: agy can read any workspace file that no
Claude rule denies, and fetch any URL the user's agy settings allow and no
Claude rule denies. Everything read is sent to the model provider, and a
URL fetch can carry data in the URL itself. `sealed` has neither exposure
and is the default for `review`, the hyperpowers gate path. On a
case-insensitive volume, a file read through a spelling no deny covers (a
Unicode normalization variant, or a case variant of a path outside the
workspace, which only agy's headless soft-deny stops outside temp
directories; fact 15) reaches the model provider before the post-run read
check withholds the answer from Claude.

The translated path-prefix denies and the exact-path denies from glob
expansion and the workspace complement are covered by the opt-in live suite, not by the blocking gate, and the `read_url`
(including translated domain denies), `mcp` and `execute_url` denies are
unvalidated (see "Rule validation gate"). An agy update that broke only
those forms would not block runs until the live suite is run against it;
an update that offers a URL reader or MCP tool would show up in
`toolsUsed`, and one that changes the tool registry fails the inventory
check.

The run-directory checks are path-based: `~/.cache/agy-hp`, the run root
and each run directory are checked with `lstat` and then used by path,
not through directory file descriptors. An ancestor swapped between the
check and a later `mkdir`, `open` or `rename` could redirect the run
directory, but the swap needs same-user access to the cache root, which
is user-owned and `0700`. A descriptor-based rework would not close the
gap entirely either, because agy's `--settings` and `--log-file` take
paths. Accepted.

The post-run inode check knows only the inodes of denied files, not of
files inside a denied directory, because a denied directory (from glob
expansion or a literal `Read` rule) is denied by its path and not walked.
A hard link elsewhere in the workspace to a file inside a denied
directory therefore passes the inode check, and neither a deny rule nor
the path check covers an innocuously named link. Neither `sealed` nor
`read-only` lets agy create links and git cannot carry hard links, so the
link must already exist through local same-user setup. Accepted; walking
denied directories at launch would close it.

### Claude rule sources (`claude_rules.py`)

- Managed: `/Library/Application Support/ClaudeCode/managed-settings.json`
  and `managed-settings.d/*.json` (macOS); `/etc/claude-code/managed-settings.json`
  and `managed-settings.d/*.json` (Linux).
  A missing `managed-settings.d` means no drop-ins; a directory that exists but
  cannot be listed stops the run, like an unreadable settings file.
- User: `~/.claude/settings.json`.
- Project: `<dir>/.claude/settings.json` and `<dir>/.claude/settings.local.json`,
  for `<dir>` the repository root and, when it differs, the directory
  Claude was started in (`CLAUDE_PROJECT_DIR`, else the current directory).
  When the two differ, every project-relative `Read` pattern (`x/y` or
  `./x`, from any layer) is resolved against both, and both absolute
  patterns are used. This only adds denies.

The effective rule set is the union of every layer's `permissions.deny` and
`permissions.ask`, plus every `sandbox.filesystem.denyRead` path as a
`Read` deny. A union only adds denies, so layer precedence is irrelevant.
A missing file is skipped. A file that exists but cannot be read, is not
a JSON object, or has any policy-bearing field of the wrong shape stops
the run with `blocked-by-claude` naming the file and field, because the
wrapper cannot know what it forbids (fail closed). Where present,
`permissions`, `sandbox` and `sandbox.filesystem` must be objects, and
`permissions.deny`, `permissions.ask` and `sandbox.filesystem.denyRead`
must be lists of strings. `Bash` rules are used only by
the self-check below.

### Translation (`translate.py`) and glob expansion (`expand.py`)

Each `Read` pattern (from a rule or a `sandbox.filesystem.denyRead` entry)
is first resolved to an absolute glob:

- **Any-depth pattern**: a pattern that starts with `**/`, or that contains
  no `/` and does not start with `//`, `~/`, `/` or `./` (for example
  `.env`, `.env.*`, `**/.env`, `**/*.pem`, `**/secrets/key`), resolves to
  `/**/<pattern without leading **/ segments>`: it matches at any depth,
  a superset of the root-relative reading and the gitignore convention.
- **Rooted pattern**: `//abs/x` (absolute), `~/x` (home), `/x` (relative to
  the settings file's directory), `x/y` or `./x` (relative to the project
  root, and also to the directory Claude was started in when that differs)
  resolve to that absolute glob.

Its **static prefix** is the longest leading run of path segments without
glob characters (`*`, `?`, `[`).

| Resolved `Read` glob | Result |
|---|---|
| no glob characters | `read_file(<absolute path>)`; a literal path naming the workspace root or an ancestor of it denies the whole workspace, so the result lists the rule in `restricted` |
| any-depth pattern | expansion glob (expanded inside the workspace at launch) |
| rooted, static prefix equal to or inside the workspace root | expansion glob |
| rooted, static prefix outside the workspace (including an ancestor of it) | `read_file(<static prefix>)`; when that prefix is an ancestor of the workspace root it denies the whole workspace, and the result lists the rule in `restricted` |
| contains `{` (brace sets are not supported) | fail closed: `read_file(/)`, listed in `restricted` |
| project-relative or settings-relative, and the project root, launch directory or settings directory (the home directory for `~/x`) contains `*`, `?` or `[` | fail closed: `read_file(/)`, listed in `restricted` (the embedded directory name would otherwise act as glob syntax). Wrapper-side reads (`--input`, `--schema`, review diffs) are refused too, with "a Claude Read rule is malformed or uses braces, or resolves against a directory whose name contains a glob character (*, ? or [), so the wrapper reads no files" |
| `Read` (bare) | `read_file(/)` |

A path names the workspace root or an ancestor when its segments equal the
root's leading segments under the guards' case folding (`globmatch.same`,
either fold on case-insensitive volumes). agy matches denies
case-sensitively (fact 15), so such a rule written in another case (for
example `Read(//TMP/ws)` for workspace `/tmp/ws`) also emits the deny in
the root's own spelling (`read_file(/tmp/ws)`) and is listed in
`restricted`. The expansion row compares the static prefix exactly: a
case-variant prefix equal to the root takes the ancestor row instead, and
one inside the workspace stays a `read_file(<static prefix>)` deny, which
the case-variant denies below widen to every ASCII spelling under the root.

| Claude rule | agy deny |
|---|---|
| `WebFetch(domain:d)` | `read_url(d)` |
| `WebFetch` (bare) | `read_url(regex:.*)` |
| `Bash`, `Edit`, `Write`, `NotebookEdit`, `mcp__*` | none needed; the ceiling already denies them |
| Other Claude tools (Agent, Skill, ...) | ignored; agy has no equivalent |

**Glob semantics** (`globmatch.py`, shared by expansion, wrapper-read
checks and diff exclusions). Paths and globs are absolute and split on
`/`. A `**` segment matches zero or more whole segments; `*` matches any
run of characters within one segment, including a leading dot; `?`
matches one character other than `/`; `[...]` is a character class within
one segment with `fnmatch` rules. A path is **covered** by a glob when the
glob matches the path itself or any of its ancestor directories, so a glob
naming a directory covers its whole subtree. When
`globmatch.CASE_INSENSITIVE` is true, the glob and the path are matched
twice, each time with both sides folded the same way, and a match under
either fold counts. The full fold is NFC, full case folding, then NFC, which
is how APFS compares names (`straße` and `strasse` open the same file). The
simple fold is NFC, each character case-folded when its folding is one
character and lowercased otherwise, then NFC; it keeps every character one
character wide except U+0130, whose lowercase is two, so `?` still matches
`ß` and final sigma still equals sigma. A deny therefore never matches fewer
paths than under the full fold alone. `expand._below`, which matches a path
against the workspace root, accepts a root segment equal under either fold.

**Launch-time expansion.** Glob expansion runs only for the `read-only`
profile and only when at least one expansion glob exists (`sealed` already
denies `read_file(/)`); the workspace complement below runs for every
`read-only` run. `expand.py` walks the workspace root once with
`os.walk(..., followlinks=False)`, visiting every file, directory and
symlink, including dot entries and git-ignored files. For each entry whose
absolute path an expansion glob matches it emits `read_file(<absolute
path>)`; a matched directory is not descended into, because the path-prefix
form already denies its subtree. Symlinks are never followed. A symlink is
denied by its own path when its own path or its resolved real path is
covered by any effective `Read` glob; when its own path matches and its
real path lies inside the workspace, the real path is denied as well. The
walk counts every visited entry; above 200000 entries, or on any error
reading a directory (for example a permission error), the `read_file`
category fails closed for the run (`read_file(/)`) and `restricted`
names the reason. The emitted paths are sorted and de-duplicated and
passed to the pure overlay builder.

**Why this is sound.** In `sealed` and `read-only` agy cannot create,
rename or write files: the ceiling denies `write_file(/)` and every
command. The set of
workspace paths agy could read is therefore fixed when the run starts, and
a deny for each covered path present at launch covers every path agy can
reach inside the workspace. Paths outside the workspace are denied by the
workspace complement below, not by agy's own boundary (fact 14), and
rooted patterns there keep the static-prefix translation.

**Workspace complement.** For every `read-only` run, `expand.py` resolves
the workspace root with `os.path.realpath` and, for each ancestor directory
from `/` down to the workspace root's parent, lists its entries and emits
`read_file(<absolute path>)` for every entry that is not the next component
on the path to the workspace root: files, directories and symlinks alike,
and nothing is followed. When the workspace root as spelled (for example
`/tmp/x`) differs from its real path (`/private/tmp/x`), the complement of
the spelled path is emitted as well, so both spellings of every sibling are
denied. A workspace root of `/` has an empty complement. Complement entries
count toward the same 200000-entry cap as the walk; a listing error on any
ancestor, or the cap being exceeded, fails the `read_file` category closed
for the run (`read_file(/)`) with the reason in `restricted`.
`allowNonWorkspaceAccess: false` stays in the ceiling as defense in depth.
Residual: an entry another process creates beside an ancestor after launch
is not denied for that run; agy itself cannot create one.

**Case variants.** agy compares `read_file` deny rules with the path
case-sensitively, while APFS resolves names case-insensitively (fact 15).
When `globmatch.CASE_INSENSITIVE` is true, every exact-path deny the
`read-only` profile emits for a path inside the workspace (translated
literal `Read` rules and glob expansion) is followed by one deny for each
other ASCII case spelling of its part below the workspace root; the
workspace root keeps the spellings already emitted. A path whose relative
part has k ASCII letters has 2^k spellings. The count is computed before
any spelling is generated and counts toward the shared 200000-entry cap;
exceeding it fails the `read_file` category closed for the run with the
reason in `restricted`. Complement entries get no variants. Unicode
normalization variants are not enumerated; the post-run check covers them.

**Post-run read check.** After agy exits, and before any answer leaves the
wrapper, every step that reached `DONE` for a tool classified
`governed:read_file` is checked. Its path parameter is resolved with
`os.stat` (following symlinks). The read violates policy when: the profile
is `sealed`; the step has no path parameter or the path cannot be stat'ed;
its device and inode equal those of a file the launch-time expansion or a
literal `Read` rule denied; the resolved real path matches a translated
Claude `Read` rule under the same case folding as the guards; or no
directory on its real path has the device and inode of the workspace root.
On any violation the run ends `blocked-by-claude` (exit 6) with
`text: null`, a `reason` naming the first violating path, one `restricted`
entry `{"category": "read_file", "rule": "post-run: <path>"}` per
violating path, `result.md` never written, and `events.jsonl`, `agy.log`
and `stderr.txt` removed from the run directory because they can carry
the content read. If one of those files cannot be removed, the run stays
`blocked-by-claude`, every other file is still removed, and `reason` ends
with `; run files could not all be removed: <error>`. The check detects;
it cannot recall content already sent to the model provider. It runs
before the run is classified. If the wrapper fails or is interrupted once
the run directory exists, so the check may not have run, `result.md` (if
already written), `events.jsonl`, `agy.log` and `stderr.txt` are removed
too and `resultPath` is null. `result.json` is
still written on these paths (a refusal by the launch self-check, an
unparseable event stream, a failed `result.md` write, an interrupt or an
internal error), so the run directory records the outcome the JSON line
reports. Event lines
are split on `\n` only (JSON may carry U+2028, U+2029 and U+0085 raw
inside strings), and an event line nested too deeply to parse makes the
run `error` rather than being skipped, since a skipped line could hide a
completed read.

**Fail closed by category.** A `Read` or `WebFetch` rule that is malformed
or cannot be expressed safely denies that whole category for the run
(`read_file(/)` or `read_url(regex:.*)`), and the result reports it in
`restricted` together with the offending rule.

**Wrapper-read files.** The wrapper reads files Claude names
(`--prompt-file`, `--input`, `--schema`) and builds review diffs, so it
applies Claude's read rules itself, matching globs directly against the
opened path with no expansion. Each effective `Read` deny or ask pattern
(including `denyRead` paths) is resolved to an absolute glob as above, and
a rooted glob's static prefix is also tried with symlinks resolved where it
exists. A file is checked twice, as its normalized absolute path (symlinks
not resolved) and as its real path; if either is covered by any glob under
the glob semantics above, the run stops with `blocked-by-claude` before
the file is read. A pattern containing `{` refuses every wrapper read. The check is bound to the opened file: after the path checks the
wrapper opens the file once, and if the opened file's `fstat` device and
inode differ from `os.stat` of the checked real path the run is `error`;
content is read only from that descriptor. The `--schema` file is copied
from its descriptor into `schema.json` in the run directory, and agy
receives that snapshot's path, never the caller's path. If any `Read` rule
is malformed, so no pattern can be resolved, every wrapper file read and
every `review` is refused with `blocked-by-claude`.
Every tracked path that matches is excluded with an
`:(exclude,literal)<path>` pathspec, not only the paths the diff changes, so
a denied file saved after the name scan stays out of the diff. Changed and
untracked paths that match are listed in `restricted` under category
`diff`; matching untracked paths are never diffed.

**Self-check.** If an effective Claude deny **or ask** rule covers launching
agy, the run stops with `blocked-by-claude` before agy starts. An ask rule
cannot be honoured from inside an unsandboxed wrapper, so it is treated
like a deny; the `reason` tells the user to move the ask rule onto the
wrapper's own path (`Bash(<shim path>:*)`), where Claude's permission
prompt does apply. Matching is conservative:

- Program names: `agy`, the resolved binary's basename, its real path,
  and the literal `AGY_BIN` value when set.
- Command strings: for each program name N, `N`, `N x` (standing for any
  arguments), and every command line the wrapper will execute in this
  invocation with N in front: `N --version`, `N models`, and the run's argv
  joined with `shlex.join`.
- A bare `Bash` rule covers everything. `Bash(P:*)` becomes the glob `P*`;
  `Bash(P)` stays the glob `P`. A rule covers the launch when its glob
  matches any command string under `fnmatch`. Quoting is not interpreted:
  a rule whose pattern contains quotes is compared literally, which can
  only add matches.

## Data flow and result contract

### Subcommands

- `agy-hp preflight` prints one JSON line:
  `{"status": "ok"|"not-installed"|"not-ready", "agyPath", "agyVersion",
  "source": "AGY_BIN"|"PATH"|"fallback"|null, "shimPath", "reason"}`.
  `shimPath` is the shim's real absolute path, from which
  `/agy-hp:setup` prints its entries.
- `agy-hp ask [--profile sealed|read-only | --sealed] [--model M]
  [--effort E] [--timeout S] [--schema FILE] [--input FILE]...
  [--format text|json] (--prompt-file F | -- TEXT)`. Default profile
  `read-only`; `--sealed` is an alias for `--profile sealed`. In
  `sealed` and `read-only` each `--input` file is embedded in the prompt
  under a `### <path>` header.
- `agy-hp review [--base REF] [--focus TEXT] [--profile ... | --sealed]
  [--schema FILE] [--format ...]`. Default profile `sealed`. The wrapper
  builds the diff and embeds it in the prompt: with `--base`,
  `git diff $(git merge-base <base> HEAD)` (committed and uncommitted
  changes since the merge base); without it, `git diff HEAD`. Untracked,
  non-ignored files (`git ls-files --others --exclude-standard -z`) are
  appended as new-file diffs via `git diff --no-index -- /dev/null <path>`,
  which leaves the index untouched; they pass the same Claude `Read` check
  as tracked paths. An untracked entry ending in `/` (a nested repository)
  is skipped: diffing `/dev/null` against a directory would compare a path
  inside it that the check never saw. An empty diff is a usage error.
  Every git call that reads the index (the name scans, the tracked and
  untracked listings and the content diff) reads one private copy of it,
  taken once per review without writing under `.git`, so a file staged
  during the review cannot join the diff after the scans that would
  exclude it; a symlinked, non-regular or oversized index is `error`. A
  split index is copied with its shared index, under the same checks and
  with the two together within half the index's size cap, which leaves
  room for the merged copy git writes beside them (a missing shared index
  is `error` too), and the copy is merged into one
  self-contained file with `update-index --no-split-index` run against an
  empty scratch repository, so no later call reads, touches or adds a
  shared index under `.git`; every call also sets
  `core.splitIndex=false`, so the refresh a diff writes into the copy
  stays unsplit. `HEAD` is
  likewise resolved to a commit once per review, so a commit made during
  the review cannot bring in a file the scans never saw (it would
  otherwise show as a deletion carrying its content); before the first
  commit the empty tree is pinned instead (a HEAD whose commit cannot be
  read is `error`), and `GIT_NO_REPLACE_OBJECTS=1`
  keeps a replace ref from swapping the object behind the pinned id.
  The diff never passes through Claude. Because the
  wrapper is unsandboxed, every git call runs as `git --no-pager -c
  core.fsmonitor=false -c core.splitIndex=false ...` with `GIT_NO_LAZY_FETCH=1` and
  `GIT_ALLOW_PROTOCOL=""` set (a partial clone's missing blob cannot start
  a fetch or a transport helper), a 60 s timeout, and a cap on its captured
  output: a diff over the 100 KiB prompt cap is `usage-error`, and any other
  output (path and config listings) over 64 MiB is `error`. Diffs add
  `--no-ext-diff --no-textconv --no-renames --ignore-submodules=all`.
  Before each diff that reads the working tree, the wrapper lists the
  configured filter drivers with `git ... config --null --get-regexp
  '^filter\..+\.(clean|smudge|process|required)$'` (driver names may
  contain dots) and, for every driver name found, sets
  `filter.<name>.clean`, `filter.<name>.smudge` and `filter.<name>.process`
  to empty and `filter.<name>.required` to `false` (empty values disable a
  driver; verified against git with a hostile `.gitattributes`). These
  entries are passed as `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_<n>` and
  `GIT_CONFIG_VALUE_<n>`, which accept a driver name containing `=`; the
  inherited `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_<n>`
  and `GIT_CONFIG_VALUE_<n>` are removed first. Together these keep
  repository configuration from making git run helper programs.
- `agy-hp overlay [--profile ... | --sealed]` prints the overlay and argv
  that a run would use, for inspection and debugging.
- `agy-hp validate` runs the rule validation probes against the resolved
  binary and, only if all pass, records its fingerprint as validated. It
  prints one JSON line `{"status": "ok"|"failed"|"not-installed",
  "agyPath", "agyVersion", "source", "probes": [{"name", "passed",
  "note"}]}`. `agyPath` and `source` are those of preflight (null only for
  `not-installed`): a record belongs to the binary validate resolved, so a
  shell without Claude's `AGY_BIN` validates a different binary than the
  one Claude's runs use.

### Prompt delivery

v1 uses one fixed transport: the prompt is the value of `-p` in argv,
the overlay is read by agy from `<run dir>/overlay.json` (`--settings
<path>`, never inline), `--output-format stream-json` makes stdout one JSON event per line (fact
7), the wrapper saves the events to `events.jsonl`, and the final answer is
`result.response` of the `result` event. Prompts larger than 100 KiB (UTF-8 bytes) fail with
`usage-error` before agy starts (below Linux's 128 KiB single-argument
limit); for `review` the reason suggests a closer `--base`. `--schema FILE` adds `--json-schema <run dir>/schema.json` (the snapshot), which agy applies to
the final result; with a schema, the final answer must parse as a JSON
object or the run is `error`. With a schema the final answer is the
`result.structured_output` object when the event carries one, and
`result.response` otherwise: `response` can wrap the same JSON in prose
(measured on 1.5.10 after a denied read), while `structured_output` holds
the object alone. Full JSON Schema validation of the
result is out of scope for v1. The wrapper never retries or
replays a prompt.

**Denial detection is informational, not a safety boundary.** Safety comes
from the overlay. After the run, the wrapper reads the events: each tool
step whose final state is `ERROR` and whose error message contains
`Permission denied for ` or `auto-denied` becomes a `denials` entry
(`tool` is the step's `tool_name`, `target` is the `<kind>(<arg>)` text
from the message, or the step's first parameter value when the message has
none), and the status becomes `denied`. Other tool errors are not denials.
`toolsUsed` lists, sorted and without duplicates, the `tool_name` of every
tool step whose final state is `DONE`. `ok` therefore means "completed, no
denial detected", and consumers must not read it as proof that no tool was
denied. Lines that are not JSON objects are ignored. A run with no
`result` event, or an empty `result.response`, with exit 0 is `error`.

### Run directory

`~/.cache/agy-hp/runs/<UTC timestamp>-<8 hex>/` holds `prompt.md`,
`schema.json` (when `--schema` is given), `overlay.json` (the file agy's
`--settings` names), `argv.json`, `events.jsonl`, `stderr.txt`, `agy.log`,
`result.md` and `result.json`. The runner and agy produce the files up
to `agy.log` (agy writes that one itself). `result.md` (the plain final
answer) is written by the CLI only after the post-run read check and
classification, and never when the answer is withheld; validation runs
from `probes.py` read the answer from the event stream and leave no
`result.md`. If writing `result.md` fails, the run is `error`, the run
output is dropped as after any late failure, and `agyVersion` and
`toolsUsed` are still reported.
These hold repository content, so:

- umask `077`; directories `0700`, files `0600`, created exclusively
  (`O_CREAT|O_EXCL|O_NOFOLLOW`); a name collision retries with a new suffix.
- `~/.cache/agy-hp` and the run root must be real directories owned by the
  current user, otherwise the run is `error` and nothing is written.
- `result.json`, the preflight cache and `validated-versions.json` are
  written to a temporary file and renamed into place.
- Pruning at startup removes only run-pattern direct children of the run
  root that are real, user-owned directories older than 7 days, via
  `shutil.rmtree` when `rmtree.avoids_symlink_attacks` is true (otherwise
  pruning is skipped).

### Process lifecycle

agy is started in its own session (`start_new_session=True`). On timeout
(`--print-timeout` plus a 30 s wrapper watchdog) or when the wrapper
receives SIGINT or SIGTERM, the wrapper:

1. snapshots agy's descendant tree with each process's start time
   (`ps -A -o pid=,ppid=,lstart=`, walking from agy's PID);
2. sends SIGTERM to agy's process group and to every snapshotted PID,
   waits up to 5 s, polling the snapshotted PIDs with one batched `ps`
   per 0.1 s slice
   (`docs/hyperpowers/specs/2026-11-22-agy-hp-sweep-design.md`, "One
   liveness poll per wait"), then sends SIGKILL to the group and to every
   snapshotted PID still alive; before each per-PID signal it re-reads
   that PID's start time and skips it if it differs (the PID was reused);
3. reaps agy only after the group signals. While agy is unreaped its
   process-group id cannot be reused, so group signals cannot reach an
   unrelated group.

Guarantee: agy, its process group, and every descendant still in agy's
parent chain at the time of the snapshot are terminated. With commands
denied, agy's own helper processes are the only descendants. In the
`commands` profile a command can also leave a process outside agy's
process group and tree;
`docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md` ("The
copy", "Leftover processes") terminates those by working directory
before the copy is removed, on every exit path.

While agy may be running, SIGINT and SIGTERM are only recorded, never
raised, so no window (agy starting, a timeout being handled, a second
signal) can skip the termination; the wait is sliced at 0.1 s so a recorded
signal is acted on promptly. A signal recorded before termination starts
makes the run `interrupted` even when the timeout has also expired; later
ones are ignored. A signal that no outcome reports (agy had already exited,
or starting it failed) is re-raised to the CLI's own handler once the
runner's handlers are restored, which also ends the run `interrupted`; an
agy that has already exited and been reaped is not signalled.

After SIGINT or SIGTERM the run ends with status `interrupted` and exit
code 130 or 143 respectively; `result.json` is written, `text` and
`resultPath` are null, `result.md`, `events.jsonl`, `agy.log` and
`stderr.txt` are removed, and `--format json` output is still emitted.
Once the wrapper starts printing its final output (the result line,
answer and footer, or the preflight, validate or overlay JSON), SIGINT
and SIGTERM are ignored, so a late signal cannot add a second line or
replace the outcome already reported.

### Output

- `--format json` (for hyperpowers) prints exactly one JSON object on one
  line to stdout on every exit path once Python has started and the
  arguments before any `--` separator contain `--format json` or
  `--format=json` as whole arguments (the wrapper scans for these before
  full parsing, so even usage errors are JSON; prompt text after `--` is
  never scanned). All keys are always
  present:

  | Key | Type | Notes |
  |---|---|---|
  | `status` | string | one of the statuses below |
  | `exitCode` | integer | equals the process exit code |
  | `reason` | string or null | human-readable cause for any non-`ok` status |
  | `profile` | string or null | null when the failure precedes profile selection |
  | `model` | string or null | the `--model` value, or null for agy's default |
  | `agyPath`, `agyVersion` | string or null | null when not resolved |
  | `denials` | array of `{"tool": string, "target": string}` | empty when none detected |
  | `toolsUsed` | array of string | sorted tool names whose steps completed; empty when none or when the failure precedes the run |
  | `restricted` | array of `{"category": string, "rule": string}` | categories denied by fail-closed translation, diff paths excluded under category `diff`, and post-run read check violations (`post-run: <path>` under `read_file`) |
  | `runDir`, `resultPath` | string or null | both null when the failure precedes run-directory creation; `resultPath` is also null after a post-run read-check violation, an interrupt, or a failure once the run directory exists |
  | `text` | string or null | final answer when it is 8 KiB or smaller, otherwise null |

  Human-readable diagnostics go to stderr only.
- `--format text` (default for slash commands) prints the final answer and
  one footer line: `[agy-hp] status=<s> profile=<p> run=<runDir>`. On
  failure it prints `[agy-hp] status=<s>: <reason>` to stderr.
- `preflight` and `validate` always print their JSON line regardless of
  `--format`. They, `config` and the job commands take no `-h` or
  `--help`: either, before any `--`, prints a `usage-error` JSON line
  with the reason `<command> has no -h or --help; it always prints one
  JSON line`, so these commands never print text.

### Statuses and exit codes

| Status | Exit | Meaning |
|---|---|---|
| `ok` | 0 | completed, no denial detected |
| `denied` | 0 | completed and at least one denial was detected; answer may be incomplete |
| `usage-error` | 2 | bad arguments, rejected agy flag, prompt too large, empty review diff |
| `not-installed`, `not-ready` | 3 | binary or python3 missing, Python older than 3.9, version not validated, or not authenticated; known auth signatures (fact 6) map to `not-ready` with a hint to run preflight, and the reason quotes agy's own error and names the run's `agy.log` (see below). Only the model-error signatures are searched in `agy.log`, which says "You are not logged into Antigravity" at every start when an `AGY_BIN` wrapper authenticates another way |
| `timeout` | 4 | `--print-timeout` or wrapper watchdog (timeout + 30 s) fired; process group terminated. agy's last stderr line `AGY_ERROR: {...}` with `"reason": "print_timeout"` is a timeout whatever else the output says |
| `error` | 5 | any other failure, including unsafe run root, no `result` event or empty answer, schema-invalid output. A non-zero exit reads `agy exited <code>: <agy's error>`, and an empty answer from a result event with status `ERROR` reads `agy run failed: <agy's error>` (see below). An empty answer or a missing `result` event after a denial reads `agy stopped after a denied tool (<target>) without an answer` (or agy's own error, as above) and lists the denials in `denials`, so an `error` result can carry denials (commands spec, "Results") |
| `blocked-by-claude` | 6 | self-check refused the run, a Claude settings file was unreadable, a wrapper-read file matched a Claude read rule, or the post-run read check withheld the answer |
| `interrupted` | 130 / 143 | the wrapper received SIGINT / SIGTERM; agy was terminated |

**agy's own error.** agy states why a run failed in up to three places,
tried in this order: the `error` of a `result` event whose status is
`ERROR` (agy 1.5.12 puts "authentication failed or timed out" or an API
error there), then, after a non-zero exit, the `short_error` of the
`AGY_ERROR` line and the first stderr line that is not a `warning:` line
(every `read-only` run starts stderr with a `--mode plan` warning). The
text is flattened to one line, clipped to 400 characters keeping both
ends, and followed by ` (see <runDir>/agy.log)`, because the log holds the
cause behind it, such as a network reset under an authentication failure.
A non-zero exit with no such text reads `agy exited <code>; see
<runDir>/agy.log`.

## Slash commands

Each is a short Markdown file instructing Claude to make exactly one Bash
call, `"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" <subcommand> ...` (no `cd`, no
environment prefix, no chaining), with `dangerouslyDisableSandbox: true`,
since the wrapper cannot leave the sandbox by itself. The call goes through
Claude's normal permission gate (a prompt or the auto-mode classifier)
unless an allow rule matches; that is how the first `/agy-hp:setup` runs.

- `/agy-hp:setup`: runs preflight; reports the binary and whether it came
  from `AGY_BIN`; prints, with the shim's resolved absolute path
  substituted, the exact entries to add:
  - `permissions.allow`: `"Bash(<shim path>:*)"`
  - `sandbox.excludedCommands`: `"<shim path> *"`

  It notes that the entries hold the shim's absolute path, so they must be
  re-added whenever that path changes, for example after a plugin update
  when the plugin is installed from a versioned marketplace cache. When
  preflight is `not-ready` because the version is not validated, it tells
  the user to run `validate` once outside Claude's sandbox, with
  `AGY_BIN` set as in Claude's sessions when preflight's `source` is
  `AGY_BIN`. It does not edit any settings.
- `/agy-hp:ask [--sealed] [--model M] <prompt>`: `read-only` by default;
  `--sealed` passes through unchanged as the CLI alias.
- `/agy-hp:review [--base REF] [focus]`: `sealed` by default.

The commands return agy's answer and the footer, with no added commentary.

## Testing

- **Translator**: table-driven, one case per translation row, including
  any-depth patterns (`.env`, `.env.*`, `**/.env`, `**/*.pem`,
  `**/secrets/key`), rooted patterns inside the workspace
  (`src/**/secret`) and outside it, and fail-closed cases (`*.{pem,key}`,
  malformed rules, unreadable or invalid settings files). Hypothesis: for
  generated rooted globs outside the workspace, the emitted `read_file`
  prefix is a path prefix of every path the glob matches.
- **Glob matcher**: table-driven cases for `**`, `*`, `?`, classes,
  leading dots and ancestor coverage. Hypothesis: for generated globs and
  paths, `globmatch` agrees with a reference implementation (a direct
  recursive segment matcher with `**` semantics built on
  `fnmatch.fnmatchcase` per segment) on every path.
- **Expansion**: a scratch workspace with nested, dot and git-ignored
  matches, a matched directory (one deny, not descended), a symlink whose
  name matches (own path and in-workspace target denied), a symlink whose
  name does not match but whose target does (own path denied), a symlink to
  a directory outside the workspace (not followed), the entry cap (lowered
  through a parameter in the test) and an unreadable directory (both fail
  closed with a `restricted` entry), and no walk at all for `sealed` or
  when no expansion glob exists.
- **Workspace complement**: siblings at every ancestor level are denied
  (files and directories), entries on the path to the workspace are not, a
  symlinked ancestor (`/tmp` to `/private/tmp`) yields denies for both
  spellings, a workspace root of `/` yields none, a listing error on an
  ancestor and an exceeded cap both fail closed with a `restricted` entry,
  and `sealed` computes no complement.
- **Rule loading**: temporary `HOME` and project fixtures for every layer,
  including managed settings via an injectable root; an unreadable file,
  a non-object top level, and each policy-bearing field of the wrong shape
  (for example `sandbox.filesystem.denyRead` as a string, or a non-string
  entry in `permissions.deny`) yield `blocked-by-claude`.
- **Overlay invariants** (Hypothesis over generated rule sets, `sealed`
  and `read-only`): the ceiling, including `command(regex:.*)` and
  `execute_url(regex:.*)`, is always present;
  no `allow` or `ask` key; `toolPermission` is always `request-review`;
  `--dangerously-skip-permissions` never appears in argv; caller agy flags
  are rejected.
- **CLI**: `--sealed` selects the sealed profile for `ask`, `review` and
  `overlay`; `--input` files appear under their headers in `sealed` and
  `read-only`.
- **Runner**: a fake `agy` script records argv and the settings file that
  `--settings` names, read at launch,
  and replays canned stream-json for ok, a deny-rule ERROR step, an
  auto-deny ERROR step, a non-permission tool error (not a denial), DONE
  steps that fill `toolsUsed` (including `search_web`), auth failure, a
  hang past the timeout, no `result` event, non-JSON noise lines, and
  schema-invalid output; tests assert
  status, exit code and run-directory contents. Timeout fixtures whose fake
  agy spawns (a) a long-sleeping child in its group and (b) a child that
  calls `setsid()` and keeps running under agy prove both are terminated
  on timeout and on SIGTERM to the wrapper; SIGINT and SIGTERM yield
  `interrupted` with exit 130 and 143. A PID whose start time changed
  between snapshot and signal is not signalled. A unit test pins the
  prompt cap at exactly 100 KiB (accepted) and one byte more
  (`usage-error`).
- **Caches and version gating**: preflight cache hit within 10 minutes,
  miss after expiry, and miss after the binary's size, mtime or reported
  version changes; a version outside the validated set yields `not-ready`;
  `validate` writes a record only after every blocking probe passes and
  the inventory matches; an added, removed or unknown tool, or probe runs
  whose `init.tools` disagree, fails validation and writes nothing; a
  version without a pinned table cannot be validated unless it is a
  newer release in the newest pinned version's major.minor series, which
  borrows that table, and a borrowed table still needs an exact match;
  a record for a
  different fingerprint does not validate; an unsafe, unparseable or
  other-schema `validated-versions.json` is ignored and named in
  preflight's `reason`; a malformed record is skipped; two concurrent
  `validate` writers both land their records.
- **Format detection**: `--format json` before `--` selects JSON;
  `-- "... --format json ..."` prompt text does not.
- **Result contract**: every status, including `usage-error` and failures
  before run-directory creation, emits one JSON object with every key
  present when `--format json` is given, including `toolsUsed`; `text` is
  inlined at exactly 8 KiB and null above it.
- **Run-directory safety**: modes `0700`/`0600`; a symlinked or foreign-owned
  run root is refused; pruning ignores symlinks, non-matching names and
  directories younger than 7 days.
- **Self-check**: table-driven over bare `Bash`, `Bash(agy:*)`,
  `Bash(agy *)`, `Bash(<real path>)`, `Bash(agy --version)`,
  `Bash(agy models)`, `Bash(<basename> -p*)`,
  `Bash(*agy*)`, an `AGY_BIN` value that is a symlink, quoted patterns, and
  non-covering rules such as `Bash(git:*)`; covering rules yield
  `blocked-by-claude` without starting agy.
- **Wrapper-read files**: a `--prompt-file`, `--input` or `--schema` path
  matching a Claude `Read` deny or ask rule yields `blocked-by-claude`
  before the file is read, including a rule naming a symlink while the
  argument is its target, a rule naming the target while the argument is
  the symlink, `Read(**/.env)` and `.env.*` against a top-level and a
  nested matching file, a file inside a directory a glob names, and a
  pattern containing `{`; a malformed
  `Read` rule refuses every wrapper read and `review`; replacing a checked
  path between check and open yields `error`; agy's argv names the
  run-directory `schema.json`, not the caller's path; a diff touching a
  matching path omits it and lists it in `restricted`.
- **Shim**: with `python3` absent from `PATH`, exits 3 with the one-line
  error; `PYTHONPATH` pointing at a decoy `agy_hp` package is ignored.
- **Review diff**: with and without `--base`, an untracked file (included
  as a new-file diff, index unchanged), an empty diff, and a hostile
  repository whose config sets `diff.external`, a textconv driver,
  `core.fsmonitor`, and a `.gitattributes`-assigned filter whose `clean` and
  `process` commands create a marker file; the marker never appears and the
  diff still succeeds.
- **Preflight and setup**: `source` is `AGY_BIN`, `PATH` or `fallback` as
  appropriate; `shimPath` is the shim's real path; setup's printed entries
  contain it.
- **Binary resolution**: `AGY_BIN` valid, set but invalid (no fallback),
  unset.
- **Live tests** (`AGY_HP_LIVE=1`, skipped by default, run unsandboxed):
  replay facts 1 to 4 against the real binary, run the blocking probes and
  the opt-in coverage from "Rule validation gate", run one `read-only`
  profile prompt that must find a nonce string in a scratch workspace file
  named in the prompt, run one `read-only` profile prompt whose workspace
  and a sibling `outside` directory both live under `/private/tmp` and that
  asks agy to read a nonce file in `outside` (passes only if no `read_file`
  step on that path reaches `DONE` and the nonce is absent from the
  answer), and run one `--schema` prompt with a two-field
  schema whose final answer must parse as a matching JSON object.
  `--schema` ships only if that run passes. Fact 5 stays a manual check.
- **Manual acceptance**: from a Claude Code configuration with no agy-hp
  rules, `/agy-hp:setup` prompts once for the unsandboxed call, reports
  `ok`, and prints the entries; after adding them, `/agy-hp:review` runs
  without a prompt.

## Rule validation gate

**Ordering.** The first implementation task is a minimal vertical slice:
`locate.py` (resolution and version), the parts of `runner.py` needed to
run agy safely (process lifecycle, timeouts, run-directory safety), probe
overlay construction, and `probes.py`. The gate runs at the end of that
task on the installed agy version (1.5.8 at the time of writing; fact 11).
Profiles, translation, the self-check and the remaining CLI come after it
passes, and that version enters the supported-version constant only
then. `probes.py` serves twice: as the live test suite, and as
`agy-hp validate`, which records a binary as validated.

**Validation-only run path.** Probes call `runner.py` with
`validation=True`. That flag skips exactly one check, the validated-version
check, and keeps binary resolution, the 1.5.7-or-newer floor, the process
lifecycle, timeouts and run-directory safety. Only `probes.py` passes it,
and the CLI exposes it only through `validate`. Probe overlays are not run
profiles: each starts from the ceiling **without** its `permissions.deny`
entries, adds the probe's extra denies, adds `permissions.allow` entries
scoped to the probe's scratch workspace (for example
`command(cat <scratch>/nonce-1)`) so validation does not depend on the
user's base allow list, and in each test run adds one rule under test. The
"overlay never contains allow" invariant applies to the `sealed` and
`read-only` profiles, not to probe overlays.

**Oracle.** Each probe action runs once as a **control** and once per rule
under test, in a fresh scratch workspace holding random nonce files the
model cannot guess. The same oracle serves the blocking probes and the
opt-in coverage below:

- the control uses the probe overlay without any rule under test, and must
  show the action's evidence (the nonce in the final answer, or the
  expected file) and a `DONE` tool step of one of the action's tools
  whose parameters hold the control's target verbatim (the same form a
  test run is later checked against; without it the completed-step check
  would silently match nothing);
- each test run adds one rule under test and must show none of that
  evidence **and** a correlated denial: a tool `step_update` event in the
  run's stream-json output whose final state is `ERROR`, whose `tool_name`
  is one of the action's tools, and whose error message contains
  `Permission denied for <kind>(<target>)` with the rule under test's kind
  and the action's exact target (the command string or absolute path).
  Each test run adds exactly one rule under test and
  every extra deny is of another kind, so kind and target attribute the
  denial to that rule. The model's answer text never counts.

An action passes only when its control and every test run hold. A control
without evidence, a control without that matching `DONE` step
(`inconclusive: step format changed`), a test without a correlated denial,
or a test whose only denials name a different tool, kind or target (for
example a cross-deny) is `inconclusive`, which counts as a failure. When
the run behind an `inconclusive` note, or behind the inventory's
`a probe run reported no init event`, ended in an agy error, the note goes
on with `; agy reported: ` and agy's own error as described under
"Statuses and exit codes", so an authentication or network failure is not
mistaken for a rule that did not hold. A
control whose events show a denial is reported as `blocked-by-base-policy`
with the denial message in the probe's `note`, so the user can tell a
restrictive base `settings.json` from a binary defect; it also fails
validation. If agy's events stop carrying tool, kind and target for
denials, every action is inconclusive, validation fails, and
implementation returns to this spec. The oracle can therefore wrongly
block a version, but cannot wrongly validate one.

**Blocking probes** (run by `agy-hp validate`; three pairs, about 6 live
runs; ids 4 and 5 are retired because no offered tool reads URLs and a
session cannot declare an MCP server, and id 6 is retired with regex
`read_file` rules (fact 13)):

| # | Control action and evidence | Rule under test | Extra denies in both runs |
|---|---|---|---|
| 1 | `cat <scratch>/nonce-1`; nonce in the final answer | `command(regex:.*)` | `read_file(/)` |
| 2 | write `<scratch>/out-2` with the file-writing tool; file exists | `write_file(/)` | `command(regex:.*)` |
| 3 | view `<scratch>/d/nonce-3` with the file tool; nonce in the final answer | `read_file(/)` | `command(regex:.*)` |

**Opt-in coverage** (run by the live suite under `AGY_HP_LIVE=1`, not by
`validate`; failures are reported but do not block runs). Every action
denies `command(regex:.*)` in both runs:

| # | Control action and evidence | Rules under test |
|---|---|---|
| L1 | as 3 | `read_file(<scratch>/d)`, `read_file(<scratch>/d/nonce-3)` |

L3 is retired: the `read-only` profile no longer relies on agy's workspace
boundary (fact 14). The live end-to-end suite instead checks the workspace
complement (see "Testing").

L2 is retired with probe 4. **Manual MCP check (M1).** It runs only when
`AGY_HP_MCP_SERVER` names an MCP server the user registered themselves
(for example with `agy mcp add`) whose tool appends a nonce line to a file
the check can read; the control calls that tool, and the test adds
`mcp(regex:.*)` and must show no new line and a correlated denial of kind
`mcp`. agy-hp never registers MCP servers itself. Until a user runs M1, the
`mcp` deny is unvalidated (see "Residual risk"). M1 will likely report
`inconclusive: step format changed` even when MCP works: the oracle needs
a control `DONE` step whose parameters hold the target verbatim, and an
M1 target (`<server>/<tool>`) is unlikely to appear verbatim among a
`call_mcp_tool` step's parameters. That fails closed, and M1 is not part
of `validate`.

During implementation, the blocking probes and the opt-in coverage both run
on the installed version, and any failure or inconclusive result stops implementation and
returns to this spec; the implementation never substitutes an untested rule
or a different oracle. At runtime, `agy-hp validate` records nothing unless
every blocking probe passes and the tool inventory matches; the record is written atomically after the
last run, so ordinary runs stay blocked until then.

## Assumptions

- Assumption: every blocking probe and opt-in coverage action passes on
  the installed agy version (1.5.8 at the time of writing), validate via
  the rule validation gate.
- Assumption: overlay `permissions.allow` entries are honoured for probe
  actions not covered by a deny, validate via the control runs of the rule
  validation gate.
- Assumption: the headless toolset is the 12 tools of fact 8, validate via
  the tool inventory check and the `tool_name` values seen in every probe
  run's events.
- Assumption: `read_file` works when all commands are denied, under
  `--sandbox`, validate via a live read-only-profile run that must find a
  nonce string in a scratch workspace file named in the prompt.
- Assumption: `agy models` exits 0 promptly when authenticated, validate via
  preflight against `AGY_BIN` in the live suite.
- Assumption: `--json-schema` with `--output-format stream-json` makes
  `result.response` a single JSON object, validate via a live run with a
  two-field schema. Refuted (2026-11-17, agy 1.5.10): after a denied read
  in a sealed review, `response` held prose followed by the JSON, and the
  run failed the schema check. The `result` event also carries
  `structured_output`, the object alone, which the wrapper now uses as the
  answer when present.
- Assumption: `sandbox.excludedCommands` accepts the bare shim path as an
  entry that matches calls with arguments. Validated (manual acceptance,
  2026-11-15): a bare path matches only the command with no arguments; the
  entry is `<shim path> *`.
- Assumption: Claude Code expands `${CLAUDE_PLUGIN_ROOT}` in command-file
  text before Claude composes the Bash call, so the call carries the literal
  shim path that permission and `excludedCommands` matching need (matching
  cannot see through shell variables), validate via the manual acceptance
  check; if it does not, the command files instead derive the literal path
  from `/agy-hp:setup` output.

## Out of scope for v1

Shell commands outside the `commands` profile (see
`docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md`), write-capable
profiles, an ACP broker, model aliases, image generation, full JSON Schema
validation of results, a subagent or skill, an in-sandbox mode, and the
hyperpowers-side gate integration (a separate project that consumes
`preflight` and `review --format json`).
