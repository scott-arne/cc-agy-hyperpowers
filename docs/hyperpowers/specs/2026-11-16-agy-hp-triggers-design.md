# agy-hp triggers: Claude calls agy at set points the user turns on

**Outcome:** implemented 2026-11-17 (2026-11-17-agy-hp-triggers.md); 8 decisions under docs/hyperpowers/decisions/.

## Goal

Let Claude Code bring agy in on its own at four moments the user chooses
during setup: when a code change is done, before a commit, when a bug
resists two fixes, and before presenting a design. Every trigger is off
until the user turns it on, and a session with every trigger off carries
nothing from this feature.

Requests in plain words ("ask agy", "have agy review this") already work
without this spec: Claude Code lists the agy-hp command files as
model-invocable skills, so Claude can run `/agy-hp:ask` and
`/agy-hp:review` when asked. This spec adds only the unrequested runs.

This spec extends the v1 spec
(`docs/hyperpowers/specs/2026-11-12-agy-hp-design.md`) and the companion
spec (`docs/hyperpowers/specs/2026-11-16-agy-hp-companion-design.md`) and
changes nothing in them except where a section below says so. agy-hp stays
agnostic about other tools: the triggers concern agy alone and assume no
other agent, workflow package or reviewer is installed.

## Global Constraints

Every v1 and companion global constraint applies unchanged: read-only
with no commands, Python 3.9+ standard library only at runtime behind the
`bin/agy-hp` shim, the dev tooling (pytest, Hypothesis, ruff with
`ruff format`, `mypy --strict` over `lib/` and `tests/`, shellcheck),
reST docstrings, no secrets in the repository, the leak scan before every
commit, and never `--dangerously-skip-permissions` or caller-supplied agy
flags.

agy-hp never edits Claude Code settings files or anything under
`~/.claude`. The only file this spec adds that agy-hp writes is its own
config file.

## Decisions

- **Triggers reach Claude through a SessionStart hook.** Chosen: the
  plugin ships a SessionStart hook that runs `agy-hp session-context`,
  which adds instruction text naming only the enabled triggers to the
  session, and prints nothing when every trigger is off. Rejected: one
  always-listed plugin skill that checks the config at each moment,
  because with the default settings every session would pay its listing
  line and every checkpoint a skill load and a shim call that answers
  "off"; rejected: setup writing one skill per enabled trigger into
  `~/.claude/skills`, because agy-hp would be editing the user's Claude
  configuration, which it avoids everywhere else, and would have to manage
  stale files across upgrades. The v1 decision "No subagent, no skill, no
  model aliases in v1" stands: this design adds no skill, and its reason
  (a permanent listing cost) is the cost the hook avoids.
- **One user-level config file, every trigger off by default.** Chosen:
  `config.json` under `$XDG_CONFIG_HOME/agy-hp/` (`~/.config/agy-hp/`
  when the variable is unset, empty or relative), holding four booleans that apply
  to every project, with a missing file meaning all off. Rejected: a
  per-project override, because it needs a precedence rule now and can be
  added later without changing the file's format; rejected: per-project
  settings only, because each repository would need its own setup run.
- **`config --triggers` sets the whole list.** Chosen: one call names
  exactly the triggers to turn on and turns the rest off, with `none` for
  all off, matching how setup asks with one multi-select question.
  Rejected: per-trigger `--enable` and `--disable` flags, which need a
  read-modify-write and give setup two ways to express one answer.
- **`session-context` exits 0 and stays silent on a broken config.**
  Chosen: the hook prints nothing and exits 0 whenever every trigger is
  off or the config cannot be read, so a damaged file never disturbs
  session start; `config` and `/agy-hp:setup` report the problem instead.
  Rejected: printing the config error into the session, because a session
  hook is the wrong place to surface it and the text would repeat in
  every session until fixed.
- **`review --staged` reviews the staged index.** Chosen: a new `review`
  option that diffs the index only (`git diff --cached`, no untracked
  files) through the same hardened git invocation and exclusions as
  today's review diff, and a commit procedure that stages first, reviews,
  and then commits that unchanged index with a plain `git commit`.
  Rejected: reviewing `git diff HEAD` before a commit, because it
  includes unstaged and untracked changes the commit will not contain;
  rejected: recording and rechecking the reviewed tree's identity before
  committing, because a hook can still change the index during the commit
  and the procedure already reruns the review after any index change
  Claude makes.
- **Settings apply at every session start.** Chosen: the hook rereads the
  config on startup, resume, clear and compact, so a change made in setup
  reaches a session at its next session-start event of any kind.
  Rejected: freezing the settings for the life of a session, because it
  needs per-session state that agy-hp would have to store and clean up.
- **Trigger prompts go in as an argument.** Chosen: the `stuck` and
  `design` procedures pass the prompt after `--` as one single-quoted
  argument, as `/agy-hp:ask` does. Rejected: prompt files under
  `$TMPDIR`, because Claude would have to create them privately and
  delete them on every path, and a draft or an error message can hold
  sensitive project text.
- **agy's findings are advice that Claude verifies.** Chosen: every
  trigger procedure has Claude check each finding against the code before
  acting, then tell the user briefly which findings it acted on and which
  it rejected, and why. Rejected: applying agy's findings as given,
  because agy reviews from a diff or a draft without Claude's context and
  its findings can be wrong.

## Config

### File

The file is `<config dir>/config.json`, where `<config dir>` is
`$XDG_CONFIG_HOME/agy-hp` when `XDG_CONFIG_HOME` is set to a non-empty
absolute path and `~/.config/agy-hp` otherwise. Its content:

```json
{"schema": 1, "triggers": {"change-done": false, "commit": false, "stuck": false, "design": false}}
```

The four trigger names are `change-done`, `commit`, `stuck` and `design`.

Reading:

- A missing file means every trigger is off; `config` reports status `ok`.
- The file must be a regular file opened without following a symlink.
  A symlink or other non-regular file, a file over 64 KiB, content that is
  not a JSON object, a `schema` other than the integer 1, a `triggers`
  value that is not an object, or a known trigger whose value is not a
  boolean makes the config unreadable: `config` reports status `error`,
  exit 5, with a reason naming the problem, and every trigger reads as
  off.
- A known trigger absent from `triggers` is off. Unknown keys, at the top
  level or inside `triggers`, are ignored on read and dropped on the next
  write.

Writing:

- The config directory is created private (mode 0700) with
  `fsafe.ensure_private_dir`, as run directories are. An existing config
  directory that is a symlink or not a directory is refused.
- The new content goes to a temporary file in the config directory,
  created with `O_EXCL | O_NOFOLLOW`, mode 0600, flushed and fsynced,
  then renamed over `config.json`, and the config directory is fsynced
  after the rename. A crash leaves either the old file or the new one.
  The rename is the commit point.
- An existing `config.json` that is a symlink or not a regular file is
  refused, never followed or replaced, with a reason naming the entry and
  telling the user to remove it. A malformed regular file is replaced.
- A failure before the rename reports status `error`, exit 5, with a
  reason, removes the temporary file when it exists, and leaves the old
  file in place.
- A failure of the directory fsync after the rename reports status
  `error`, exit 5, with the reason
  `the new settings are in place but may not survive a crash: <cause>`,
  and `triggers` holding the settings that were written, because they are
  now the settings every reader sees.

### `agy-hp config`

`agy-hp config [--triggers LIST] [--format json]` prints one JSON line on
every exit path, whatever `--format`, as the job commands do:

```json
{"status": "ok", "exitCode": 0, "reason": null, "path": "<config file>", "triggers": {"change-done": false, "commit": false, "stuck": false, "design": false}}
```

- Without `--triggers` it reads the file and prints the settings.
- `--triggers LIST`, where `LIST` is a comma-separated list of trigger
  names or the single word `none`, writes a file with exactly those
  triggers on and the rest off, then prints the settings it wrote. An
  unknown name, an empty element, a repeated name, or `none` combined
  with names is status `usage-error`, exit 2, and writes nothing.
- On every error status, `path` holds the config path and `triggers`
  holds four `false` values, except after a directory fsync failure
  following the rename, where it holds the settings written (see
  Writing).

`config` is added to the commands that always print JSON, alongside
`preflight`, `validate` and the job commands.

## Session context

### The hook

`plugins/agy-hp/hooks/hooks.json` registers one SessionStart hook with no
matcher (it runs on startup, resume, clear and compact), a 5 s timeout,
and the command `"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" session-context`.
Running after compaction re-adds the text a compaction summary would
otherwise drop. Because the hook rereads the config each time, a settings
change reaches a running session at its next resume, clear or compaction,
and a new session at startup.

### `agy-hp session-context`

`session-context` reads the config and nothing else: it starts no agy
process, runs no preflight, makes no network call and does not touch the
run cache. `main` dispatches it first, before the run-directory pruning
and the normal argument parsing and error output that every other
command goes through, inside its own catch-all handler.

- When every trigger is off, or the config cannot be read, it prints
  nothing and exits 0.
- Otherwise it prints one JSON object,
  `{"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "<text>"}}`,
  and exits 0. The text is the common rules below followed by one
  paragraph for each enabled trigger, in the order `change-done`,
  `commit`, `stuck`, `design`. Disabled triggers do not appear.
- Any unexpected exception is caught at the top level: it prints nothing
  and exits 0.

The text names the shim by its literal absolute path, from
`locate.shim_path()`, so every call it describes matches the user's
`Bash(<shimPath>:*)` permission entry and `<shimPath> *` sandbox
exclusion, which cannot see through `${CLAUDE_PLUGIN_ROOT}`.

### Common rules

The text tells Claude:

- The user turned these agy-hp triggers on in the agy-hp config, usually
  through `/agy-hp:setup`. agy runs read-only.
- Every shim call is one Bash call to the literal shim path, with
  `dangerouslyDisableSandbox: true`, no `cd`, no environment prefix, no
  chaining, and a Bash tool timeout of 600000 ms.
- agy's findings are advice. Check each one against the code or the
  draft before acting on it. Afterwards, tell the user in a line or two
  which findings were acted on and which were rejected, and why.
- When a call fails (any status other than `ok`, `denied` or `started`),
  mention it to the user once, do not retry, and leave that trigger off
  for the rest of the session. Two exceptions: a review with status
  `usage-error` because the change is too large (its reason mentions the
  prompt cap or the 100 KiB limit) skips only that moment; tell the user
  the change was too large for an agy review and keep the trigger on.
  (Added after manual acceptance, 2026-11-17: a large change in another
  project turned change-done off for its whole session.)
  And the first wait of a stuck diagnosis that reports `running` is not a
  failure; the stuck procedure says what follows. (Added 2026-11-18,
  docs/hyperpowers/specs/2026-11-18-agy-hp-followups-design.md.)
- When the user says to skip agy, skip it for that moment; when they say
  to stop using agy, stop for the rest of the session.
- Never run a trigger twice on unchanged code or an unchanged draft.
- The three rules above depend on what happened earlier in the session,
  which a compaction summary can drop. When it is unclear whether the user
  stopped agy, a trigger failed, or a review already covered the current
  code, skip the run.
- When a result's `text` is null, read the answer from the file named by
  `resultPath` with the Read tool.

### Trigger procedures

- **change-done.** When a non-trivial code change is written, before
  reporting it as done. A change is non-trivial when it changes behaviour;
  documentation-only, comment-only, formatting-only and mechanical edits
  of a few lines do not count. As soon as the code is written, start
  `<shim> review --background --schema builtin:review`, adding
  `--base <commit before the work started>` when the work is already
  committed. Run the final checks and tests while it runs, then
  `<shim> wait --timeout 540 <jobId>` and `<shim> result <jobId>`. If
  `wait` reports the job still running, run `<shim> cancel <jobId>` and
  treat the review as a failed call. Check
  the findings, fix the ones that hold, rerun the affected checks, and
  include agy's outcome in the report.
- **commit.** Before each commit Claude makes, stage the final content
  first (`git add`), then run
  `<shim> review --staged --schema builtin:review` in the foreground, then
  commit that index with a plain `git commit` (no `-a`, no pathspec). Any
  change to the index after the review, including a fix for one of its
  findings, means staging again and reviewing again before committing. For
  `git commit --amend`, the review covers only the newly staged changes.
  Skip the review when a change-done review already covered exactly the
  staged changes and nothing changed since. If a high-severity finding
  holds up, fix it or ask the user before committing; mention the others.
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
  (Changed 2026-11-18 from a foreground `ask`;
  docs/hyperpowers/specs/2026-11-18-agy-hp-followups-design.md.)
- **design.** Before presenting a design, plan or comparison of
  approaches that has real alternatives, compose a prompt holding the
  draft and asking for its weaknesses, missed alternatives and risks. Run
  `<shim> ask --sealed -- '<prompt>'` in the foreground. Fold in the
  points that hold up and tell the user which came from agy.
- **ui.** (Added 2026-12-22 as a fifth trigger, last in the order.)
  Before presenting a UI plan with real alternatives, a sealed `ask`
  critiques it for usability, missing loading, empty and error states,
  accessibility gaps and missed layout alternatives; with `design` also
  on, that one call covers design's questions too. After a UI code change
  (including style and layout edits, not wording alone), the change-done
  review runs with `--focus` set to `session_context.UI_FOCUS`; with
  `change-done` also on, it replaces that review. The commit trigger also
  skips a review a ui review already covered. Setup asks for triggers in
  two multi-select questions, because one question holds at most four
  options.

In both, the prompt is one single-quoted shell argument, with each `'`
inside it written as `'\''`. No prompt file is written.

## `review --staged`

`agy-hp review --staged` builds the review diff from the index only:
`git diff --cached` through the same hardened invocation as today's
review diff (the v1 decision "Hardened git invocation for the review
diff"), with paths matching a Claude Read rule excluded and submodule
changes ignored (`--ignore-submodules=all`), as in today's review diff.
Untracked files are not added. The review therefore covers the staged
index minus those exclusions; it is not a guarantee about the commit
that follows, which the commit procedure keeps equal to the reviewed
index by committing it unchanged. Everything after the diff (the prompt, the profile, the
diff size limits, `--focus`, `--input`, `--schema`, `--background`) works
as it does without `--staged`.

- `--staged` with `--base` is status `usage-error`, exit 2.
- An empty staged diff is status `usage-error`, exit 2, with the reason
  `no staged changes to review`, as an empty diff is today.
- `/agy-hp:review` adds `--staged` to its known options and its
  argument hint.

## Setup

`/agy-hp:setup` keeps its preflight report and settings entries, then:

1. Runs `<shim> config` and shows the current trigger settings. If it
   reports `error` for a malformed regular file, shows the reason and says
   that writing new settings replaces the file. If the entry is a symlink
   or not a regular file, shows the reason, tells the user to remove the
   entry at the named path, and stops without asking or writing.
2. Asks the user one multi-select question listing the four triggers,
   each with a one-line description, with the currently enabled ones
   named in the question.
3. Runs `<shim> config --triggers <chosen,names>`, or
   `--triggers none` when nothing was chosen, and reports the result.
4. Says the settings take effect at the next session start: a new
   session, `/clear`, a resume or a compaction.

The command file's "exactly one Bash call" rule becomes: these Bash calls
in this order (preflight, config, config `--triggers`), each with
`dangerouslyDisableSandbox: true`, no `cd`, no environment prefix and no
chaining. Setup still never edits a Claude Code settings file.

The plugin and marketplace descriptions mention the triggers.

## Testing

- **Config read:** missing file; valid file; each unreadable case
  (symlink, non-regular file, over 64 KiB, invalid JSON, non-object,
  wrong schema, non-object `triggers`, non-boolean value); a missing
  known trigger; unknown keys ignored; `XDG_CONFIG_HOME` set, empty and
  relative.
- **Config write:** each `--triggers` form; refusal of unknown, empty,
  repeated and mixed-`none` lists with nothing written; file mode 0600
  and directory mode 0700; a symlinked `config.json` or config directory
  refused; unknown keys dropped; the rename leaves no temporary file
  behind; a failed write keeps the old file.
- **`config` output:** one JSON line with every key on every exit path,
  whatever `--format`.
- **`session-context`:** no output and exit 0 with every trigger off,
  with no file, and with each unreadable case; valid hook JSON naming
  exactly the enabled triggers, in order, with the literal shim path and
  the common rules; no output and exit 0 when an error is injected before
  and during the config read; the run cache is neither read nor pruned
  (an expired run directory survives a `session-context` call).
- **Config write durability:** the file and the config directory are
  fsynced (checked by patching `os.fsync`); a failure before the rename
  removes the temporary file and keeps the old file; a directory fsync
  failure after the rename reports `error` with the written settings in
  `triggers`, and a following `config` read shows them.
- **`review --staged`:** in a temporary repository, staged changes are
  in the diff and unstaged and untracked changes are not; a staged path
  matching a Read rule is excluded; an empty index is a usage error;
  `--staged --base` is a usage error.
- **Content tests:** `hooks/hooks.json` runs the shim's
  `session-context` with a timeout; `setup.md` covers the config read,
  the question and the write in order; `review.md` lists `--staged`; the
  manifest descriptions mention the triggers.
- **Manual acceptance**, after a plugin update, recorded in the
  hand-back:
  - Turn all four triggers on through `/agy-hp:setup`. In a new session,
    confirm the context names all four; then run `/clear`, resume the
    session, and force a compaction, confirming the context is present
    after each.
  - `change-done`: make a small behaviour change and watch the background
    review run, its findings get checked, and the outcome reach the
    report.
  - `commit`: ask for a commit and watch the staged review run before it;
    stage one more change after the review and confirm a second review.
  - `stuck`: plant a bug whose first two fixes fail and watch the
    diagnosis request after the second failure.
  - `design`: ask for a design with alternatives and watch the critique
    request before it is presented.
  - Say "skip agy" once and confirm the next trigger moment is skipped.
  - Turn every trigger off and confirm a new session carries no agy-hp
    context.

  The same pass validates the v1 assumption that Claude Code expands
  `${CLAUDE_PLUGIN_ROOT}` in command files.

## Assumptions

- Assumption: Claude Code adds a plugin SessionStart hook's
  `hookSpecificOutput.additionalContext` to the session on startup,
  resume, clear and compact, validate via the manual acceptance check.
- Assumption: Claude follows the injected trigger procedures at the
  moments they name, validate via the manual acceptance check; if it does
  not, the procedure wording is revised before release.

## Out of scope

Everything out of scope for v1 and the companion spec, plus: per-project
trigger settings, triggers beyond the four named here, a skill or
subagent, editing Claude Code settings, freezing settings for the life
of a session, and storing per-session state such as which triggers
failed or were stopped.
