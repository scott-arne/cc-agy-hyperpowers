# agy-hp settings update: setup offers to fix the shim's settings entries

## Goal

agy-hp needs two entries in Claude Code settings, both holding the shim's
absolute path:

- `permissions.allow`: `"Bash(<shimPath>:*)"`
- `sandbox.excludedCommands`: `"<shimPath> *"`

`/agy-hp:setup` prints them and the user pastes them in by hand. A
marketplace install puts the plugin version in the path
(`~/.claude/plugins/cache/cc-agy-hyperpowers/agy-hp/<version>/bin/agy-hp`),
so after every plugin update the old entries no longer match: Claude asks
for permission on every agy-hp call, and the calls run inside Claude's Bash
sandbox, where agy cannot sign in. The user has to find the old entries,
delete them, and paste the new ones.

This spec makes setup work out which agy-hp entries are stale or missing,
show the change, and, when the user agrees, make it. Old plugin version
directories stay as they are: Claude Code marks a superseded version with
`.orphaned_at` and deletes it itself.

Every earlier spec states "agy-hp never edits Claude Code settings files."
This spec replaces that rule with the one under Global Constraints and
changes nothing else in the earlier specs.

## Global Constraints

Every v1, companion, triggers, follow-ups, commands, removal and sweep
global constraint applies unchanged, except the rule that agy-hp never
edits Claude Code settings files: Python 3.9+ standard library only at
runtime behind the `bin/agy-hp` shim, the dev tooling (pytest, Hypothesis,
ruff with `ruff format`, `mypy --strict` over `lib/` and `tests/`,
shellcheck), reST docstrings, no secrets in the repository, the leak scan
before every commit, and never `--dangerously-skip-permissions` or
caller-supplied agy flags.

The replacement rule: agy-hp changes a Claude Code settings file only
through `agy-hp settings --apply`, only the two entry forms above, only in
`~/.claude/settings.json` and the project's `.claude/settings.local.json`,
and setup runs `--apply` only after the user agrees to the plan it showed.
Claude never edits a settings file itself.

## Decisions

- **Setup edits settings through the shim, after consent.** Chosen: a new
  `agy-hp settings` subcommand prints a plan, setup shows it and asks, and
  `agy-hp settings --apply` rewrites the files. Rejected: the shim reports
  and Claude makes the edits with its Edit tool, because correctness would
  rest on Claude following instructions and the edit could not be
  unit-tested, though it would keep hand formatting exactly; rejected: a
  standard-library JSON tokenizer that patches only the changed array
  elements, checks file hashes and rolls back across files, because it is
  much more code and testing than the feature needs. Claude Code writes its
  settings as 2-space-indented JSON, and a `json.loads` then
  `json.dumps(indent=2, ensure_ascii=False)` round trip of a 526-line user
  settings file was byte-identical, so a rewrite does not reformat files
  Claude Code maintains; the plan flags any file that would change format.
- **The current entries live in the user file.** Chosen: missing entries
  are added to `~/.claude/settings.json`; a stale entry there is replaced in
  place; a stale entry in the project's `.claude/settings.local.json` is
  removed. Rejected: replacing stale entries in place in every file,
  because a project file only covers that project, so the user file would
  need the entries anyway and the user would end up with copies to keep in
  step.
- **The shared project file is reported, never edited.** Chosen: stale
  agy-hp entries in the project's `.claude/settings.json` appear in the
  plan as not changed, unless that file is also the user's
  `~/.claude/settings.json` (see "Entries and plan"). Rejected: removing
  them, because that file is
  usually committed and shared, and an entry naming another person's shim
  path looks stale from here. Managed settings are reported the same way,
  because only an administrator can change them.
- **Old plugin versions are left to Claude Code.** Chosen: agy-hp deletes
  nothing in `~/.claude/plugins/cache`. Rejected: deleting old agy-hp
  version directories during setup, because Claude Code already marks and
  removes them, and the cache is Claude Code's to manage.
- **Only the exact forms setup prints are recognised.** Chosen: an entry is
  agy-hp's when it is `Bash(<path>:*)` in `permissions.allow` or
  `<path> *` in `sandbox.excludedCommands`, with `<path>` an absolute path
  ending in `/bin/agy-hp`. That covers a marketplace install
  (`…/agy-hp/<version>/bin/agy-hp`) and a local clone
  (`…/plugins/agy-hp/bin/agy-hp`); the executable name `agy-hp` is this
  plugin's. Rejected: matching any entry that mentions agy-hp, because a
  hand-written variant may be deliberate and its intent cannot be told from
  the text.

## Entries and plan

An entry is an **agy-hp entry** under the last decision above. It is
**current** when `<path>` equals `str(locate.shim_path())`, the same value
preflight reports as `shimPath`, and **stale** otherwise. Comparison is
exact string equality; no path is resolved, so a symlinked install path and
its target count as different paths.

The files come from `claude_rules.settings_files` with the project from
`cli._project()` (the git top level of `CLAUDE_PROJECT_DIR` or the working
directory, plus the launch directory when it differs). Each file is one of:

| Role | Files | What the plan does |
|---|---|---|
| managed | `managed-settings.json`, `managed-settings.d/*.json` | Reports stale entries; never changed |
| user | `~/.claude/settings.json` | Replaces stale entries in place; adds missing current entries |
| shared | `<root>/.claude/settings.json` | Reports stale entries; never changed |
| local | `<root>/.claude/settings.local.json` | Removes stale entries |

Two candidate paths can name the same file: launched from the home
directory outside a git repository, the project root is the home directory,
so `~/.claude/settings.json` is both the user file and the shared file; and
any settings path can be a symlink to another. Each candidate path is
resolved (`Path.resolve()`, following symlinks; a missing file resolves to
its own path), and paths with the same resolved target are planned once,
under the first role in the order managed, user, shared, local, and under
the first candidate path in `settings_files` order. A local file that links
to the shared file is therefore only reported, and the home-directory case
plans `~/.claude/settings.json` as the user file. The user role comes before
shared on purpose: the file Claude Code loads as `~/.claude/settings.json`
is the user's own settings whatever other path names it, so when
`~/.claude/settings.json` links to a project's `.claude/settings.json` (a
dotfiles repository opened as the project, say), that file is planned as
the user file and can be changed. "Shared" in this spec means a project
settings file that is not also the user file.

The plan, for each of the two keys:

1. In the user file, the first stale entry of that key is replaced at its
   position by the current entry, unless the user file already holds the
   current entry, in which case it is removed. Every further stale entry of
   that key in the user file is removed.
2. In each local file, every stale entry of that key is removed.
3. If, after step 1, neither the user file nor a managed file holds the
   current entry, it is appended to the end of the key's list in the user
   file, creating `permissions`, `permissions.allow`, `sandbox` or
   `sandbox.excludedCommands` as needed, and creating the user file with
   `{}` as its starting content if it does not exist.

Current entries anywhere, and every other entry, are left alone. Duplicate
current entries are left alone too: they are harmless and not stale.

A file is **malformed** when it cannot be read, is not valid JSON, its top
level is not an object, `permissions` or `sandbox` is present and not an
object, or `permissions.allow` or `sandbox.excludedCommands` is present and
not a list. Non-string items in those lists are skipped. A malformed user,
local or managed file makes the whole command return `error`, and
`settings` then writes nothing: the plan needs the user and local files to
change them and the managed files to know whether they already hold the
current entries (agy-hp runs fail closed on a malformed managed file
anyway). A malformed shared file is skipped, because the plan never changes
it; its stale entries are then not reported. A missing file is empty. When
the user file does not exist and `~/.claude` does not exist either, the
command returns `error` rather than create Claude Code's directory.

A file to be changed **reformats** when its current bytes differ from
`json.dumps(json.loads(raw), indent=2, ensure_ascii=False) + "\n"`. A user
file the plan creates has `reformats` false.

The **plan id** is the first 16 hex digits of the SHA-256 of a canonical
JSON array: `shimPath`, then for every planned file in `settings_files`
order its resolved path and the SHA-256 hex of its bytes (`null` for a
missing or skipped file). Any change to an input file, or a different shim,
gives a different plan id.

## Interface

```
agy-hp settings [--apply <plan id>]
```

`settings` joins the commands that always print one JSON line
(`_ALWAYS_JSON`); like `config`, it accepts and ignores `--format` and
answers `-h` and `--help` with a `usage-error` line. The line:

```json
{
  "status": "ok",
  "exitCode": 0,
  "reason": null,
  "shimPath": "/…/agy-hp/0.7.0/bin/agy-hp",
  "planId": "3f9a0c1d7e2b4a65",
  "applied": false,
  "written": [],
  "changes": [
    {
      "path": "/Users/you/.claude/settings.json",
      "role": "user",
      "remove": [{"key": "permissions.allow", "entry": "Bash(/…/0.6.1/bin/agy-hp:*)"}],
      "add": [{"key": "permissions.allow", "entry": "Bash(/…/0.7.0/bin/agy-hp:*)"}],
      "reformats": false
    }
  ],
  "unchanged": [
    {"path": "/repo/.claude/settings.json", "role": "shared", "key": "sandbox.excludedCommands", "entry": "/…/0.6.1/bin/agy-hp *"}
  ]
}
```

- `changes` lists only files the plan changes. It is empty when the user
  and local files hold no stale entry and the user file or a managed file
  holds both current entries; current entries only in a shared or local
  file do not count, so the plan still adds them to the user file. An
  in-place replacement shows as one `remove` and one `add`.
- `unchanged` lists stale entries in shared and managed files.
- `planId` is the plan id above; it is `null` when the plan could not be
  made.
- `written` lists, in write order, the resolved path of every file whose
  rename `--apply` completed; it is empty without `--apply`.
- `applied` is true only when `--apply` wrote every file in `changes` and
  the directory fsync after each rename succeeded.
- `status` is `ok` or `error` with `exitCode` from `contract.STATUS_EXIT`
  (0 or 5); on `error`, `reason` names the file and the problem, and
  `changes` and `unchanged` are empty when the plan could not be made.

Without `--apply` the command reads only. `--apply` takes the `planId` of
the plan setup showed. It works the plan out again from the files; when
the new plan id differs, it returns `error` with the reason that the
settings changed since the plan was shown, writes nothing, and reports the
new plan in `changes`, so setup can show it and ask again. When the ids
match, it writes each file in `changes`, user file first:

- The new content is the planned object serialized as
  `json.dumps(obj, indent=2, ensure_ascii=False) + "\n"`, which keeps key
  order.
- When the settings path is a symlink, the write goes to its resolved
  target, so the link stays a link.
- Just before writing a file, `--apply` reads it again and compares its
  SHA-256 with the hash that went into the plan id; on a mismatch it stops
  with `error` (settings changed since the plan was shown) and writes no
  further file. As with a plan-id mismatch, it then works the plan out
  again from the files as they now are, including those it already wrote,
  and returns that plan in `changes` with its `planId`, alongside
  `written`; setup handles both cases the same way.
  A write by another program in the moment between that check and the
  rename can still be lost; the check narrows that window to one file
  operation, which is as far as plain-file JSON settings without locking
  allow.
- The write goes to a temporary file in the target's directory, is fsynced,
  gets the existing file's permission bits (0600 for a new user file), and
  is renamed over the target; the rename is the commit point, after which
  the file is listed in `written`. The directory is then fsynced. The
  signal handling follows `_config`: SIGINT and SIGTERM are held from
  before the first write until the line is printed.
- A failure before a file's rename returns `error` naming the file; the
  file is unchanged, earlier files stay written and listed in `written`,
  and `applied` is false. A directory fsync that fails after a rename
  returns `error` naming the file as written but possibly not durable; the
  file is in `written`, `--apply` writes no further file, and `applied` is
  false. Running setup again finishes the change, because the plan comes
  from the files each time.

Setup reports `written` to the user, so the report matches what is on disk
even after a partial failure.

## Setup

`commands/setup.md` changes:

1. Step 1 (preflight) reports `status`, `reason`, the agy binary and
   `commands` as now, and no longer prints the two entries.
2. A new step 2 runs `"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" settings`, with
   `dangerouslyDisableSandbox: true` like every other setup call.
   - `status` `error`: show `reason`, print the two entries with
     `<shimPath>` filled in for hand editing, and go on.
   - `changes` empty: say the entries are current. Show `unchanged`, if
     any, as entries only the user or an administrator can remove.
   - Otherwise show, per file in `changes`, the entries removed and added,
     and say so for each file whose `reformats` is true; show `unchanged`
     as above. Ask one single-select question (AskUserQuestion,
     `multiSelect: false`): `Update settings` (agy-hp makes the change
     shown) or `Leave settings` (setup prints the entries for hand
     editing). A dismissed question counts as `Leave settings`.
   - On `Update settings`, run `"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" settings
     --apply <planId>` with the `planId` from the plan shown, and report the
     files in `written`. When it returns `error` because the settings
     changed since the plan was shown, show the new plan from its `changes`
     and ask the same question once more, applying with the new `planId`;
     if that also fails the same way, or on any other `error`, show
     `reason` and print the entries for hand editing.
3. The current steps 2 to 7 become steps 3 to 8 with their cross-references
   renumbered.
4. The closing line keeps "Do not edit any settings file yourself" and adds
   that only `agy-hp settings --apply` changes one, after the user agreed.

Assumption: Claude Code reloads `permissions.allow` and
`sandbox.excludedCommands` when a settings file changes, so the new entries
apply in the running session; validate via manual acceptance step 2. If
they do not apply until a restart, setup tells the user to restart Claude
Code after an update.

## Docs

`README.md`:

- "Update": after updating, run `/agy-hp:setup`, which offers to replace
  the old entries; Claude Code removes old version directories itself.
- "Set up": the second thing setup does is offer to add or update the
  entries, showing the change first; "agy-hp never edits Claude Code
  settings" becomes the replacement rule in plain words, including that the
  shared project file and managed settings are never changed.
- The troubleshooting row for permission prompts says to re-run setup and
  accept the update.

## Testing

`tests/test_settings.py` (new), with temporary home and project
directories and an explicit `managed_root`:

- a stale entry in the user file is replaced at its position, for each key,
  both for an old marketplace path (`…/agy-hp/<version>/bin/agy-hp`) and
  for a local-clone path (`…/plugins/agy-hp/bin/agy-hp`);
- missing entries are appended to the user file, creating the keys, and a
  missing user file is created with mode 0600 and `reformats` false;
- with the project root equal to the home directory,
  `~/.claude/settings.json` is planned once, as the user file; a local file
  that is a symlink to the shared file is only reported; a local file that
  is a symlink to the user file is planned once, as the user file;
- `--apply` with a plan id that no longer matches (a settings file changed
  after the plan) returns `error`, writes nothing, and reports the new
  plan;
- a file changed between the plan-id check and its own write (simulated by
  changing it in a hook between files) stops `--apply` with `error`; the
  files before it are in `written`, `applied` is false, and `changes` and
  `planId` describe a fresh plan from the files as they now are;
- a user file that is a symlink to the project's `.claude/settings.json`
  is planned once, as the user file, and changed through the link;
- a write failure on the second of two files leaves the first in `written`,
  the second unchanged, and `applied` false;
- current entries and entries of other forms are untouched;
- a stale entry next to the current one in the user file is removed;
- stale entries in a local file are removed and the current entries go to
  the user file;
- stale entries in the shared file and in a managed file appear in
  `unchanged`, and those files are byte-identical afterwards;
- current entries in a managed file mean nothing is added to the user file;
- a malformed user, local or managed file (each malformed case above)
  gives `error` and no file changes; a malformed shared file is skipped;
- a missing `~/.claude` directory gives `error`;
- `reformats` is false for a 2-space file and true for a 4-space file;
- `--apply` keeps the file's mode and writes through a symlink, leaving the
  link in place;
- a second `--apply` after a successful one reports empty `changes`.

`tests/test_cli.py`: `settings` and `settings --apply <planId>` print one
JSON line with the keys above and exit 0; `--apply` without a plan id and
`--help` give `usage-error`.

`tests/test_commands.py`: setup runs preflight, then `settings`, then
validation and the trigger steps, in that order; it asks the update
question only when `changes` is non-empty; it runs `settings --apply
<planId>` only after `Update settings`; it asks again once when the plan
changed; it reports `written`; the closing line still contains "Do not
edit any settings file yourself".

## Release

A minor release, 0.7.0, because `settings` is a new interface. The version
moves only through `vrzn bump minor -y`; afterwards `vrzn get` shows 0.7.0
in every configured location, including the README's version line. The
bump comes after the full suite, mypy and ruff pass.

## Manual acceptance

1. In a copy of `~/.claude/settings.json` holding entries for a previous
   version's shim path, `agy-hp settings` lists one remove and one add per
   key, with `reformats` false, and `settings --apply <planId>` leaves
   exactly those two lines changed (`diff` of before and after).
2. After a plugin update, `/agy-hp:setup` shows the plan, `Update settings`
   applies it, and an agy-hp call Claude makes in the same session runs
   without a permission prompt. If it prompts, the assumption under Setup
   is false: setup tells the user to restart.
