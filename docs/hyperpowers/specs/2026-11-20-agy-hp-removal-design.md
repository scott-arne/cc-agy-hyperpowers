# agy-hp removal: copies a command made unremovable, probe leftovers, the manifest wording

**Outcome:** implemented 2026-11-20 (2026-11-20-agy-hp-removal.md); 4 decisions under docs/hyperpowers/decisions/.

## Goal

Three follow-ups remained after the 0.5.0 acceptance run:

1. A command in a `commands` run can set a directory in its copy to mode
   000 (or 500). `shutil.rmtree` then fails on it, `remove_copy` ignores
   the failure, and the seven-day prune fails on the same directory and
   skips it, so the run directory keeps its `workspace` until someone
   removes it by hand. The commands spec ("The copy") says the prune
   removes whatever removal leaves; for such a directory it does not.
2. The `commands` probes run in a fresh directory under
   `~/.cache/agy-hp/probes/`, which `validate` removes in a `finally`.
   The directory stays when that removal fails for the reason in item 1,
   or when `validate` is killed before the `finally` runs, and nothing
   prunes the probes root, so it stays forever. (The follow-up was noted
   as "probe directories are never cleaned up"; a successful `validate`
   does clean up, and after the 0.5.0 acceptance run the root was empty.)
3. The manifests and `pyproject.toml` still describe the plugin as
   "Read-only", which has been inaccurate since `/agy-hp:ask --commands`.

This spec makes removal restore owner permissions and retry once, prunes
the probes root like the runs root, and rewords the descriptions. It
extends the commands spec
(`docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md`) and the
v1 spec (`docs/hyperpowers/specs/2026-11-12-agy-hp-design.md`) and changes
nothing in them except where a section below says so.

## Global Constraints

Every v1, companion, triggers, follow-ups and commands global constraint
applies unchanged: Python 3.9+ standard library only at runtime behind
the `bin/agy-hp` shim, the dev tooling (pytest, Hypothesis, ruff with
`ruff format`, `mypy --strict` over `lib/` and `tests/`, shellcheck),
reST docstrings, no secrets in the repository, the leak scan before every
commit, and never `--dangerously-skip-permissions` or caller-supplied agy
flags. agy-hp never edits Claude Code settings files.

## Decisions

- **Removal restores owner permissions and retries once.** Chosen: one
  helper, `fsafe.remove_tree`, tries `shutil.rmtree`; if that raises and
  the tree is still there, it sets owner `rwx` on the tree's root and on
  every directory below it with `os.chmod(name, 0o700, dir_fd=<parent>,
  follow_symlinks=False)`, walking with `os.fwalk(topdown=True,
  follow_symlinks=False)` and changing each level's directories before
  the walk descends into them, then retries rmtree once. Rejected: a
  chmod inside rmtree's error callback, because the callback receives
  paths, and a path through a directory a running process swapped for a
  link would redirect the chmod outside the tree; rejected: a custom
  descriptor-based deleter, because it duplicates rmtree for no gain
  over a permission pass followed by rmtree; rejected: restoring
  permissions before every removal, because the common case then walks
  each tree twice for nothing; rejected: retrying until the tree is gone,
  because a process that keeps resetting modes could then hold removal in
  a loop.
- **Immutable flags stay out of scope.** Chosen: the helper handles mode
  bits only; a file or directory a command marks with macOS `chflags
  uchg` or `uappnd` still blocks removal, and the run or probe directory
  stays. Rejected: clearing the flags with path-based `os.chflags(...,
  follow_symlinks=False)`, because a swapped intermediate directory could
  redirect it; rejected: `fchflags` through ctypes, because it adds
  macOS-only code outside the standard library for a case not seen in
  practice, and whether agy's sandbox lets a command set the flags is
  unmeasured.
- **The probes root is pruned like the runs root.** Chosen: `validate`
  prunes `commands-` directories under `~/.cache/agy-hp/probes/` older
  than seven days, with the run prune's checks and the same helper; the
  run prune's loop becomes a shared `fsafe.prune_dirs`. This extends the
  v1 decision "Private run directories pruned after 7 days"
  (`docs/hyperpowers/decisions/2026-11-12-private-run-directories-pruned-after-7-days.md`)
  to a second root and does not change it. Rejected: removing every
  probe directory at the start of `validate` regardless of age, because
  a concurrent `validate` would lose its live directory; rejected: a
  shorter age for probes, because one age for both roots is one rule to
  remember and leftovers are rare; rejected: pruning the probes root on
  every agy-hp call, because only `validate` creates probe directories.
- **The descriptions say read-only by default.** Chosen: `plugin.json`,
  both descriptions in `.claude-plugin/marketplace.json` and the
  `pyproject.toml` description say "read-only by default", and the
  manifests name `/agy-hp:ask --commands`. Rejected: dropping
  "read-only" entirely, because every mode except `--commands` still
  gives agy no command tools and no writes.

## Removal restores owner permissions and retries once

`fsafe.remove_tree(path: Path) -> bool` removes a directory tree that a
command may have changed and reports whether it is gone.

1. When `shutil.rmtree.avoids_symlink_attacks` is false it returns False
   and touches nothing: the platform condition every caller checks today.
2. It calls `shutil.rmtree(path)`. When that returns, it returns True;
   the common case is unchanged.
3. When rmtree raises `OSError` and `path` still exists as a real
   directory (by `lstat`), it opens the parent directory with
   `O_RDONLY | O_DIRECTORY | O_NOFOLLOW` and calls
   `os.chmod(path.name, 0o700, dir_fd=parent_fd, follow_symlinks=False)`.
   The parent is a directory agy-hp created and owns: the run directory
   for a copy, the runs root or the probes root for a prune, the probe
   base directory for a probe workspace.
4. It walks `os.fwalk(path, topdown=True, follow_symlinks=False,
   onerror=<ignore>)`. For each `(root, dirs, files, rootfd)` it calls
   `os.chmod(name, 0o700, dir_fd=rootfd, follow_symlinks=False)` for each
   name in `dirs`, before fwalk descends into them. An `OSError`,
   `ValueError` or `NotImplementedError` from a chmod is ignored.
5. It retries `shutil.rmtree(path, ignore_errors=True)` once and returns
   whether `path` is gone (by `lstat`).

`remove_tree` never raises `OSError`, `ValueError` or
`NotImplementedError`. In steps 3 and 4, a failure of the `lstat`, of
opening the parent, of the root chmod or of the walk itself ends the
permission pass and goes straight to step 5; a failure of one
directory's chmod skips only that directory. The parent descriptor is
closed on every path. So a pass that changes nothing (for example every
chmod raising `ValueError`) leaves the retry to fail, and the call
returns False with the tree in place.
Callers therefore need no exception handling of their own for removal.

Every chmod goes through a directory descriptor with nofollow, so a link
swapped in anywhere in the tree cannot redirect it to anything outside.
A symlink in `dirs` (Python 3.9's fwalk lists links to directories there;
3.15's lists them with the files) gets at most its own mode changed on
macOS, or a caught error on Linux, and fwalk never descends into it.
On macOS `fchmodat` honours `AT_SYMLINK_NOFOLLOW`; on
Linux, glibc 2.32 and later implement it for non-links and refuse links,
and where nofollow `fchmodat` is unsupported (glibc before 2.32 for
every path, and any glibc for a symlink) CPython raises `ValueError`
because `dir_fd` is set, which the helper catches, leaving the tree as
0.5.0 would.

Callers:

- `workcopy.remove_copy` calls `remove_tree(run_dir / WORKSPACE)` after
  terminating the processes in the copy, in place of its rmtree; errors
  stay ignored. The commands spec's sentence "Removal errors are ignored;
  the seven-day prune removes what is left" now holds for mode bits.
- `commands_probes._workspace` removes its base directory with
  `remove_tree` in its `finally`.
- `probes._workspace` (the base probes under `/tmp`, whose agy run has no
  command tools) keeps plain rmtree.

## The probes root is pruned like the runs root

`fsafe.prune_dirs(root: Path, name_re: re.Pattern[str], max_age_s: float,
now: float) -> int` holds the loop that `runner.prune_runs` has today: it
returns 0 unless `root` is a real directory owned by the user (by
`lstat`), and removes each entry whose name matches `name_re`, that is a
real directory owned by the user, and whose modification time is more
than `max_age_s` before `now`, with `remove_tree`. It returns how many it
removed; an entry that is not removed does not stop the others.

- `runner.prune_runs(now=None)` keeps its rmtree-platform check and its
  cache-root check (`fsafe.ensure_private_dir(fsafe.cache_root())` when
  the cache exists) and then returns `fsafe.prune_dirs(runs_root(),
  RUN_NAME_RE, PRUNE_AGE_S, now)`, with `now` defaulting to
  `time.time()`.
- `commands_probes.prune_probes(now=None) -> int` makes the same checks
  and returns `fsafe.prune_dirs(probes_root(), PROBE_NAME_RE,
  runner.PRUNE_AGE_S, now)`, where `PROBE_NAME_RE` is
  `^commands-[A-Za-z0-9_]{1,64}$`. That covers the names
  `tempfile.mkdtemp(prefix="commands-")` produces without depending on
  the length or alphabet of its suffix, which tempfile does not document;
  the root is private to agy-hp, so the wider pattern matches nothing
  else.
- `cli._dispatch` calls `commands_probes.prune_probes()` in the
  `validate` branch before `probes.validate_binary`, inside
  `contextlib.suppress(OSError, fsafe.UnsafePathError)` like the run
  prune. A concurrent `validate` keeps its directory as long as it has
  been running for less than seven days by the wall clock. Its agy runs
  are bounded by `probes.PROBE_TIMEOUT_S` and the watchdog, so it ends in
  minutes; only a machine suspended for days mid-validate, or a clock
  moved forward by days, could make a live probe directory look old. The
  run prune carries the same residual (`runner.MAX_TIMEOUT_S` is kept
  under `PRUNE_AGE_S` for the same reason), and the cost of hitting it is
  one failed `validate`, which the user reruns.

## The descriptions say read-only by default

- `plugins/agy-hp/.claude-plugin/plugin.json`: "Antigravity CLI (agy) for
  Claude Code and hyperpowers, read-only by default: /agy-hp:setup,
  /agy-hp:ask, /agy-hp:review, and /agy-hp:status, /agy-hp:result,
  /agy-hp:cancel for background jobs. /agy-hp:ask --commands lets agy run
  commands in a sandboxed copy of the repository. Optional triggers, off
  until chosen in /agy-hp:setup, let Claude run agy on its own when a
  change is done, before a commit, when stuck on a bug, or before
  presenting a design. Enforces agy settings and Claude Code permissions
  together."
- `.claude-plugin/marketplace.json`, plugin entry: the same text without
  the final sentence, as today.
- `.claude-plugin/marketplace.json`, top level: "Antigravity CLI
  integration for Claude Code and hyperpowers, read-only by default."
- `pyproject.toml`: "Antigravity CLI plugin for Claude Code, read-only by
  default".

## Testing

Each fixture that changes modes restores owner permissions in its
teardown, so pytest can remove its temporary directories.

- `remove_tree`: a tree with nested directories at mode 000 and 500, and
  a tree whose own root is at mode 000, are removed and the call returns
  True; a tree holding a symlink to a directory outside it is removed and
  the outside directory keeps its mode and contents; with
  `avoids_symlink_attacks` false (monkeypatched) it returns False and the
  tree is untouched; with `os.chmod` raising `ValueError`
  (monkeypatched) it returns False and the tree stays; an ordinary tree is
  removed without any chmod call.
- `prune_dirs`: the existing `prune_runs` cases still pass; an old run
  directory holding a mode-000 directory is removed; an old entry that
  cannot be removed (chmod monkeypatched to fail) does not stop an older
  removable one.
- `remove_copy`: a copy whose `workspace` holds a mode-000 directory is
  removed.
- `prune_probes`: an old `commands-xxxxxxxx` directory is removed; a
  fresh one, a non-matching name, and a symlink with a matching name are
  kept.
- `validate`: the CLI calls `prune_probes` before `validate_binary`.
- The descriptions: the `plugin.json` description and the marketplace
  plugin entry's description each contain `/agy-hp:ask --commands`; those
  two, the marketplace top-level description and the `pyproject.toml`
  description each contain "read-only by default" and none starts with
  "Read-only".

## Release

The slice ships as 0.5.1, a patch release: it fixes behaviour and adds
no interface. The version moves only through `vrzn -y bump patch`, which
updates the four locations configured in `[tool.vrzn]`: `pyproject.toml`,
`plugins/agy-hp/.claude-plugin/plugin.json`, and the metadata and plugin
entry versions in `.claude-plugin/marketplace.json`; afterwards
`vrzn get` shows 0.5.1 in all four. The bump comes after the full
suite, mypy and ruff pass outside the sandbox and a live `validate`
from the repository reports `"commands": true` with the probes root
empty afterwards; the plugin update and a Claude Code restart follow
it, then the manual acceptance below.

## Manual acceptance

1. With the installed shim, `ask --commands` with a prompt that has agy
   run `mkdir -p d/e && chmod 000 d` in its copy returns an answer, and
   the run directory has no `workspace` afterwards.
2. A directory `~/.cache/agy-hp/probes/commands-accept00` holding a
   subdirectory at mode 000, with the directory's modification time set
   more than seven days back (`touch -t` after creating the subdirectory),
   is gone after `validate`, and `validate` still reports `"commands":
   true`.

## Measurements and assumptions

- Measured on macOS with Python 3.9.6 and 3.15.2: plain rmtree fails on
  a tree with directories at mode 000 and 500; the chmod pass above lets
  `os.fwalk(topdown=True)` descend into each of them, including a tree
  root at mode 000; the retry removes the tree; and a link to an outside
  directory leaves that directory's mode unchanged.
- Measured on Linux (aarch64 containers, as a non-root user) after
  0.5.1: with glibc 2.36 and Python 3.12, nofollow `os.chmod` with
  `dir_fd` works on directories and every `remove_tree`, prune and
  probe-workspace test passes; with glibc 2.28 and Python 3.9 it raises
  `ValueError` ("cannot use dir_fd and follow_symlinks together") for a
  plain directory, so `remove_tree` returns False and an unremovable
  copy stays, as in 0.5.0. The tests that need the unlock skip there.
