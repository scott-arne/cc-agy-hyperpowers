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
  plan as not changed. Rejected: removing them, because that file is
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
  ending in `/agy-hp/bin/agy-hp`. Rejected: matching any entry that
  mentions agy-hp, because a hand-written variant may be deliberate and its
  intent cannot be told from the text.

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
`json.dumps(json.loads(raw), indent=2, ensure_ascii=False) + "\n"`.

## Interface

```
agy-hp settings [--apply]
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
  "applied": false,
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

- `changes` lists only files the plan changes; it is empty when every entry
  is current. An in-place replacement shows as one `remove` and one `add`.
- `unchanged` lists stale entries in shared and managed files.
- `applied` is true only when `--apply` wrote every file in `changes`.
- `status` is `ok` or `error` with `exitCode` from `contract.STATUS_EXIT`
  (0 or 5); on `error`, `reason` names the file and the problem, and
  `changes` and `unchanged` are empty when the plan could not be made.

Without `--apply` the command reads only. With `--apply` it works the plan
out again from the files, then writes each file in `changes`, user file
first:

- The new content is the planned object serialized as
  `json.dumps(obj, indent=2, ensure_ascii=False) + "\n"`, which keeps key
  order.
- When the settings path is a symlink, the write goes to its resolved
  target, so the link stays a link.
- The write goes to a temporary file in the target's directory, is fsynced,
  gets the existing file's permission bits (0600 for a new user file), and
  is renamed over the target. The signal handling follows `_config`:
  SIGINT and SIGTERM are held from before the first write until the line is
  printed.
- A write that fails returns `error` naming the file; files written before
  it stay written, and `applied` is false. Running `settings --apply` again
  finishes the change, because the plan comes from the files each time.

The plan the user agreed to and the plan `--apply` works out can differ
only if a settings file changed in the seconds between the two calls;
`--apply` reports what it actually wrote, and setup shows that.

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
     --apply` and report what it wrote. On `error`, show `reason` and print
     the entries for hand editing.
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

- a stale entry in the user file is replaced at its position, for each key;
- missing entries are appended to the user file, creating the keys, and a
  missing user file is created with mode 0600;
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

`tests/test_cli.py`: `settings` and `settings --apply` print one JSON line
with the keys above and exit 0; `--help` gives `usage-error`.

`tests/test_commands.py`: setup runs preflight, then `settings`, then
validation and the trigger steps, in that order; it asks the update
question only when `changes` is non-empty; it runs `settings --apply` only
after `Update settings`; the closing line still contains "Do not edit any
settings file yourself".

## Release

A minor release, 0.7.0, because `settings` is a new interface. The version
moves only through `vrzn bump minor -y`; afterwards `vrzn get` shows 0.7.0
in every configured location, including the README's version line. The bump comes after the full suite, mypy and
ruff pass.

## Manual acceptance

1. In a copy of `~/.claude/settings.json` holding entries for a previous
   version's shim path, `agy-hp settings` lists one remove and one add per
   key, with `reformats` false, and `settings --apply` leaves exactly those
   two lines changed (`diff` of before and after).
2. After a plugin update, `/agy-hp:setup` shows the plan, `Update settings`
   applies it, and an agy-hp call Claude makes in the same session runs
   without a permission prompt. If it prompts, the assumption under Setup
   is false: setup tells the user to restart.
