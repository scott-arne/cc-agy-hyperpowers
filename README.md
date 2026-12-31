# agy-hp

agy-hp is a Claude Code plugin that lets Claude consult Google's Antigravity CLI
(`agy`) for a second opinion: a code review, an answer to a question, or a bug
diagnosis. agy runs read-only by default. The plugin builds the agy settings
for each run so that the deny and ask rules you already have in Claude Code
apply to agy too, and it keeps agy's work out of Claude's context except for
the answer.

Version 0.8.2. macOS and Linux.

## Contents

- [What you can do](#what-you-can-do)
- [Requirements](#requirements)
- [Install](#install)
- [Set up](#set-up)
- [Usage](#usage)
- [What agy can reach](#what-agy-can-reach)
- [Automatic triggers](#automatic-triggers)
- [Results and statuses](#results-and-statuses)
- [Limits you should know about](#limits-you-should-know-about)
- [Files agy-hp keeps](#files-agy-hp-keeps)
- [Troubleshooting](#troubleshooting)
- [Uninstall](#uninstall)
- [Development](#development)

## What you can do

| Command | What it does |
|---|---|
| `/agy-hp:setup` | Checks that agy is installed, signed in and supported, validates a new agy version, prints the two Claude Code settings entries agy-hp needs, and lets you choose ad hoc use only or automatic triggers. |
| `/agy-hp:ask <prompt>` | Asks agy a question. agy can read files in your project, but cannot run commands or write anything. |
| `/agy-hp:ask --sealed <prompt>` | Asks agy with no file access at all: it sees only your prompt. |
| `/agy-hp:ask --commands <prompt>` | Lets agy run shell commands, such as your test suite, in a throwaway copy of the repository. |
| `/agy-hp:review [focus]` | Has agy review your uncommitted git changes. agy sees only the diff. |
| `/agy-hp:status`, `/agy-hp:result`, `/agy-hp:cancel` | Check, fetch or stop a job started with `--background`. |

You can also ask in plain words ("ask agy whether this migration is safe"),
and Claude picks the matching command.

## Requirements

- macOS or Linux. Windows is not supported.
- Python 3.9 or newer, available as `python3`. agy-hp uses only the standard
  library, so there is nothing else to install.
- `git` and `ps`. The `--commands` mode also uses `lsof`.
- The Antigravity CLI, signed in. If you don't have it:

  ```sh
  curl -fsSL https://antigravity.google/cli/install.sh | bash
  ```

- agy 1.5.8, 1.5.9 or 1.5.10 work out of the box. A later 1.5.x release, or
  any 1.6.x release, works after a one-time check on each machine, which
  `/agy-hp:setup` runs for you (see [Set up](#set-up)). Other versions,
  including 1.5.7 and 1.7 or later, need a new agy-hp release.

agy-hp looks for agy in this order: the `AGY_BIN` environment variable, `agy`
on your `PATH`, `~/.local/bin/agy`, `/opt/antigravity/bin/agy`, and
`/usr/local/bin/agy`. When `AGY_BIN` is set, agy-hp uses only that path and
never falls back to the others.

## Install

The repository is a Claude Code plugin marketplace named `cc-agy-hyperpowers`.
In Claude Code, add it and install the plugin:

```text
/plugin marketplace add scott-arne/cc-agy-hyperpowers
/plugin install agy-hp@cc-agy-hyperpowers
```

To install from a local clone instead, give `/plugin marketplace add` the
path to the clone.

Then restart Claude Code and run `/agy-hp:setup`.

If `/plugin` then shows an older version than the one at the top of this
README, Claude Code is installing from a `cc-agy-hyperpowers` marketplace added
earlier, for example from an old local clone. Remove it and add it again from
GitHub:

```text
/plugin marketplace remove cc-agy-hyperpowers
/plugin marketplace add scott-arne/cc-agy-hyperpowers
/plugin install agy-hp@cc-agy-hyperpowers
```

### Update

Refresh the marketplace, then update the plugin, from a terminal:

```sh
claude plugin marketplace update cc-agy-hyperpowers
claude plugin update agy-hp@cc-agy-hyperpowers
```

Restart Claude Code and run `/agy-hp:setup` again. The plugin's path changes
with each version, so your settings entries can name an old path. Setup shows
the stale entries it found and offers to replace them. Claude Code removes old
plugin version directories itself.

## Set up

Run `/agy-hp:setup` once after installing, and again after each plugin update.
It does four things.

First, it runs a readiness check and reports what it found: the agy path and
version, whether `agy models` lists at least one model (which shows that agy
is signed in), and whether the `--commands` mode is available.

Second, it checks the two entries agy-hp needs in your Claude Code settings,
with the real path of the plugin's `agy-hp` script filled in. They look like
this:

```json
{
  "permissions": {
    "allow": ["Bash(<path to agy-hp>:*)"]
  },
  "sandbox": {
    "excludedCommands": ["<path to agy-hp> *"]
  }
}
```

If an entry is missing or names an old path, setup shows the change it would
make and asks first. Choose *Update settings* to let it add or replace the
entries, or *Leave settings* to get both entries printed so you can edit your
settings yourself.

agy-hp changes only these two entries, only in `~/.claude/settings.json` and
the project's `.claude/settings.local.json`, and only after you agree. It
replaces stale entries in `~/.claude/settings.json`, removes them from the
project's `.claude/settings.local.json`, and adds missing entries to
`~/.claude/settings.json`. It never changes a project's shared
`.claude/settings.json` or managed settings: setup lists their stale entries
for you to remove. When a file is not already in agy-hp's formatting
(two-space indented JSON with a trailing newline), setup warns you first that
the update also rewrites the rest of that file that way. If an agy-hp call
still asks for permission after the update, restart Claude Code.

The first entry lets Claude run agy-hp without asking each time. The second
runs agy-hp outside Claude's Bash sandbox, which agy needs: inside the sandbox
it cannot reach Google's sign-in servers or write its own state under
`~/.gemini/antigravity-cli`. Every call still goes through Claude's permission
check.

Third, if your agy binary has not been validated, for example after an agy
update, setup runs the validation itself. It runs with the same environment as
Claude's other agy calls, so it checks the same binary, including the one
`AGY_BIN` names. To run it yourself in a terminal instead, set `AGY_BIN` the
same way Claude sees it:

```sh
AGY_BIN="<path to agy>" "<path to agy-hp>" validate
```

Validation makes a series of real agy runs that try to read, write and run
commands where the rules forbid it, and passes only if agy refuses each one.
It takes several minutes. A validation applies to the exact agy binary it
tested, and agy updates itself, so expect to run it again after an agy update.
It also decides whether `--commands` is available: that mode needs a passing
validation even on the built-in versions.

Fourth, it asks whether Claude should call agy on its own. If any trigger is
already on, the first option is *Keep previous trigger settings*, which leaves
your choices as they are. Choose *Ad hoc only* to turn every trigger off, so
agy runs only when you invoke an agy-hp command. Choose *Automatic triggers*
to pick the [automatic triggers](#automatic-triggers) you want. All are off
until you choose them.

## Usage

### Ask a question

```text
/agy-hp:ask Is the retry loop in sync/worker.py safe if the server returns 429 forever?
```

In the default read-only mode, agy reads the files it needs from your project.
In practice it reads paths that you name in the prompt, or that appear in
files it has already read, because agy has no tool for listing directories or
searching. Name the files you want it to look at.

Options go before the prompt:

- `--sealed`: no file access. Useful for critiquing text you paste in.
- `--commands`: agy can run commands in a copy of the repository (see below).
- `--input FILE`: adds a file's contents to the prompt. Repeatable. A file
  covered by your Claude Code `Read` rules is refused.
- `--model M`, `--effort E`: passed to agy unchanged.
- `--timeout N`: seconds agy may run, 1 to 86400. The default is 540, which
  fits within Claude's 10-minute limit for a single command. For anything
  longer, use `--background`.
- `--schema FILE`: asks for an answer as JSON matching the schema in FILE.
  `--schema builtin:review` uses agy-hp's own review format: a verdict
  (`approve` or `needs-attention`), a summary, and a list of findings, each
  with a severity (critical, high, medium or low), a title, the issue and a
  recommendation, plus the file and line where known.
- `--background`: runs agy as a job and returns right away (see below).

The prompt, the `--input` files and, for a review, the diff together must fit
in 100 KiB.

### Review your changes

```text
/agy-hp:review
/agy-hp:review --base main
/agy-hp:review --staged check the error handling
```

With no options, agy reviews everything not yet committed, including new files
that git does not ignore. `--base REF` adds everything committed since your
branch split from REF. `--staged` reviews only what you have staged, and
cannot be combined with `--base`. Any words after the options tell agy what to
focus on.

agy-hp builds the diff itself and sends it straight to agy, so the diff never
passes through Claude's context. Files covered by your Claude Code `Read` deny
or ask rules are left out of the diff. agy sees only the diff and any
`--input` files.

### Let agy run commands

```text
/agy-hp:ask --commands Run python3 -m unittest and explain the failures.
```

agy-hp copies the repository to a temporary directory and agy runs commands
there under its own sandbox. The copy contains your tracked files as they are
in your working tree, plus untracked files that git does not ignore. It leaves
out the `.git` directory, submodules, symlinks that point outside the
repository, and files covered by your `Read` deny or ask rules. Nothing agy
changes in the copy comes back to your repository. The copy is deleted when
the run ends, and any processes agy left running in it are stopped first.

In this mode, commands:

- can write only inside the copy;
- can read the copy and system directories such as `/usr` and `/etc`
  (and `/opt/homebrew` on macOS), and nothing else;
- have no network access;
- cannot use tools installed under your home directory, such as `uv`,
  `micromamba` or anything in `~/.local/bin`. Homebrew on macOS and system
  tools work. On Linux, Homebrew under `/home/linuxbrew`, Nix and snaps do
  not. A project whose tests need a virtual environment under your home
  directory cannot run them here; agy can still read the code.

The repository must be a git repository of at most 25,000 files and 256 MiB.
`--commands` works only with `/agy-hp:ask`, and only after a passing
validation (see [Set up](#set-up)).

### Run in the background

Add `--background` to `ask` or `review` for a long run:

```text
/agy-hp:ask --background --timeout 1800 Audit the auth module for injection risks.
```

Claude replies with a job id. Then:

- `/agy-hp:status <job>` shows whether it is still running;
- `/agy-hp:result <job>` fetches the answer;
- `/agy-hp:cancel <job>` stops it.

You can leave out the job id. `status` then checks every job started earlier
in the conversation, `result` fetches the most recent one, and `cancel` stops
the job if there is exactly one; otherwise Claude asks which job you mean.

## What agy can reach

| Mode | Read files | Run commands | Write files | URLs and network |
|---|---|---|---|---|
| read-only (default for `ask`) | Your project, except files your Claude `Read` rules cover | No | No | URL reads are denied only by your Claude `WebFetch` rules, but agy offers no URL reader in this mode on the supported versions |
| sealed (`--sealed`, default for `review`) | No | No | No | URL reads denied |
| commands (`--commands`) | The copy and system directories | Yes, in the copy | Only in the copy | URL reads denied; commands have no network |

In every mode, agy itself can still use web search, subagents and image
generation, which no deny rule can block (see
[Limits](#limits-you-should-know-about)).

agy-hp reads the deny and ask rules from all your Claude Code settings files:
managed settings, `~/.claude/settings.json`, and the project's
`.claude/settings.json` and `.claude/settings.local.json`. It turns the `Read`
and `WebFetch` rules, and the `sandbox.filesystem.denyRead` entries, into agy
deny rules. An ask rule becomes a deny, because agy runs without anyone to
ask. If agy-hp cannot translate a rule exactly, for example a rule with braces
such as `Read(**/*.{pem,key})`, it denies all file reads (or all URLs) for the
run, so a read-only run behaves like a sealed one. If a settings file is
malformed or unreadable, agy-hp refuses to run.

Your project is the top level of the git repository you are in, or the
current directory outside a repository.

## Automatic triggers

Triggers let Claude call agy on its own at set moments. Choose them in
`/agy-hp:setup`, or choose *Ad hoc only* there to turn them all off. They take
effect at the next session start: a new session, `/clear`, a resume or a
compaction.

| Trigger | When | What Claude does |
|---|---|---|
| `change-done` | After finishing a non-trivial change | Starts a background review and reads the result when it is done |
| `commit` | Before each commit Claude makes | Stages the changes and reviews the staged diff before committing |
| `stuck` | After two failed attempts to fix the same bug | Starts a background diagnosis in `--commands` mode, with a budget of 990 seconds |
| `design` | Before presenting a design | Asks agy, sealed, to critique the draft |
| `ui` | Before presenting a UI plan, and after finishing a UI code change | Asks agy, sealed, to critique the plan; starts a background review of the change focused on accessibility, loading, empty and error states, layout and consistency |

When `design` or `change-done` is also on, `ui` takes their place for UI work, so
a UI plan or UI change gets one agy run, not two.

`stuck` needs `--commands`, so it works only after a passing validation. On an
agy binary without one, its first call fails and the trigger turns itself off
for the session.

Claude treats agy's findings as advice. It checks each one against the code
before acting, and tells you which findings it acted on and which it rejected.

You stay in control during a session:

- say "skip agy" to skip it this once;
- say "stop using agy" to stop it for the rest of the session.

If a trigger's call fails, Claude tells you once and leaves that trigger off
for the rest of the session. A change too large to review skips only that
review.

## Results and statuses

A successful run prints agy's answer followed by a line such as:

```text
[agy-hp] status=ok profile=read-only run=/Users/you/.cache/agy-hp/runs/20261123T173333Z-f0973067
```

Any other status prints one line, `[agy-hp] status=<status>: <reason>`.

| Status | Meaning |
|---|---|
| `ok` | agy answered and agy-hp detected no denied tool call. |
| `denied` | agy tried something the rules forbid, and was refused. The answer may be incomplete. |
| `blocked-by-claude` | A Claude Code rule forbids the run or a file it needs, a settings file could not be read, or agy read something it should not have. In the last case agy-hp withholds the answer and deletes the answer, log and event files from the run directory. |
| `not-installed` | agy was not found, or `AGY_BIN` does not point to an executable. |
| `not-ready` | agy is too old or not validated, agy reported a sign-in or model problem, or Python is older than 3.9. Run `/agy-hp:setup`. |
| `usage-error` | Bad options, an unknown job id, a missing input file, a prompt over 100 KiB, nothing to review, `review` or `--commands` outside a git repository, or a repository too large for `--commands`. |
| `timeout` | agy ran out of time. Try a longer `--timeout` with `--background`. |
| `error` | agy failed or returned no usable answer. |
| `interrupted` | The run was stopped, or the job was cancelled. |
| `started`, `running` | A background job has started, or is still running. |

`/agy-hp:status` can also report a job as `lost`: the process running it
exited without leaving a result.

For scripts, `--format json` prints one JSON object with the status, the
answer and details such as `toolsUsed`. An answer over 8 KiB is not inlined:
`text` is `null` and the answer is in the file named by `resultPath`.

## Limits you should know about

- Everything agy reads is sent to Google's model.
- agy has tools that its deny rules cannot block: web search, subagents
  (`invoke_subagent`, and `swarm` on newer versions), and image generation.
  agy-hp cannot prevent their use. It records them in `toolsUsed`, in
  `--format json` output and in `result.json` in the run directory; the slash
  commands do not display it.
- Subagents obey the deny rules, but agy can give one its own git worktree.
  That adds a branch and a worktree entry to your repository, even in the
  read-only and sealed modes. It does not change your files. `git worktree
  list` shows any that were left behind.
- `ok` means agy-hp detected no denial. It is not proof that agy never tried
  something forbidden.
- agy-hp checks after each run that agy read nothing it was denied. If the
  check fails, agy-hp withholds the answer, but by then the content has already
  gone to Google. This can happen on case-insensitive file systems (the macOS
  default) with unusual spellings of a denied path.
- A hard link elsewhere in your project to a file inside a denied directory is
  not detected, and the answer is not withheld.
- In `--commands` mode, agy receives only a short list of environment
  variables: `HOME`, `PATH`, user and locale settings, proxy and CA-bundle
  settings, Google credential settings, and `LC_*` and `XDG_*`. Commands can
  see those, plus anything agy sets. Command output goes back to agy and on to
  Google.
- In `--commands` mode, processes left running in the copy are not stopped if
  your home directory path contains a control character or `^`.
- On Linux, `--commands` has not been validated yet. It stays unavailable until
  the validation that `/agy-hp:setup` runs passes on that machine.
- agy-hp may fail to delete a `--commands` copy in which a command set macOS's
  immutable file flags, or that a command made unreadable on Linux systems with
  glibc older than 2.32.

## Files agy-hp keeps

| Path | Contents |
|---|---|
| `~/.cache/agy-hp/runs/` | One private directory per run or background job: the prompt, agy's settings, its log and the answer. Directories older than 7 days are deleted the next time agy-hp runs. |
| `~/.cache/agy-hp/probes/` | Scratch directories from `validate`, deleted on the same 7-day rule. |
| `~/.cache/agy-hp/validated-versions.json` | The agy binaries you have validated. |
| `~/.cache/agy-hp/preflight-*.json` | Readiness results, reused for 10 minutes. |
| `~/.config/agy-hp/config.json` | Which triggers are on. `$XDG_CONFIG_HOME/agy-hp/config.json` when that variable is set. |

Run directories hold your prompts and agy's answers, and agy's log in each one
records your Google account. The directories are readable only by you.

## Troubleshooting

| Symptom | What to do |
|---|---|
| `not-ready` naming an unvalidated version | Run `/agy-hp:setup`, which validates the binary. |
| `not-ready` naming models or sign-in | Sign in to agy, then check that `agy models` works in a terminal. |
| Claude asks for permission on every call, or agy cannot sign in | The settings entries from `/agy-hp:setup` are missing or name an old path. Re-run `/agy-hp:setup` and choose *Update settings*. |
| `blocked-by-claude` naming a Bash rule | One of your Bash deny or ask rules matches the command that starts agy. Narrow the rule, or move an ask rule onto `Bash(<path to agy-hp>:*)`. |
| `blocked-by-claude` naming a Read rule that is malformed or uses braces | Rewrite the rule without braces, as one rule per pattern. Until then agy-hp refuses reviews and `--input` files. |
| `blocked-by-claude` naming a file that matches a Read rule | The file you passed with `--input`, `--schema` or `--prompt-file` is covered by your Claude Code `Read` rules. Leave it out. |
| `blocked-by-claude: Claude settings cannot be read` | Fix the JSON in the settings file the message names. |
| `usage-error: there is nothing to review: the diff is empty`, or `no staged changes to review` | Make changes, stage them for `--staged`, or use `--base`. If you did make changes, check whether your Claude `Read` rules cover every changed file. |
| The answer is cut off or agy timed out | Use `--background` with a longer `--timeout`. |
| Triggers don't fire | They start at the next session start. Run `/clear` or start a new session. |

## Uninstall

1. `/plugin uninstall agy-hp@cc-agy-hyperpowers`
2. Remove the two entries that `/agy-hp:setup` gave you from your Claude Code
   settings.
3. Delete `~/.cache/agy-hp` and `~/.config/agy-hp` if you no longer want the
   run history and trigger settings.

## Development

The plugin lives in `plugins/agy-hp`: the `bin/agy-hp` launcher script, the
slash commands in `commands/`, the session-start hook in `hooks/`, and the
Python package in `lib/agy_hp/`. Design specs and decision records are under
`docs/hyperpowers/`.

```sh
uv venv
uv pip install 'pytest>=8' 'hypothesis>=6.100'
.venv/bin/pytest
```

The offline suite uses a fake agy and needs no network. The live suite runs
real agy, so it needs network access and a signed-in agy; run it outside
Claude's sandbox with `AGY_BIN` set:

```sh
scripts/live-tests
```

Code style is checked with `ruff` and `mypy --strict`, and version numbers
are kept in step with `vrzn`.
