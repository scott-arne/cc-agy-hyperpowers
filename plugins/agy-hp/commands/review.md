---
description: Have Antigravity (agy) review the current git changes (sealed: agy sees only the diff and any --input files); add --background to run it as a job
argument-hint: "[--base REF | --staged] [--background] [--input FILE]... [--schema S] [--model M] [--effort E] [--timeout N] [focus]"
---

Raw arguments:

```
$ARGUMENTS
```

Read options only from the start of the arguments. Take the known options in turn: `--base REF`, `--staged`, `--background`, `--input FILE` (any number of times), `--schema S`, `--model M`, `--effort E`, `--timeout N`. Stop at the first word that is not one of them, or at `--`, which is dropped. Everything after that point is the focus, even if it mentions an option. If the first word after the options starts with `--`, tell the user it is not a known option and stop. `--staged` reviews only the staged changes and cannot be combined with `--base`.

Make exactly one Bash call, with `dangerouslyDisableSandbox: true`, no `cd`, no environment prefix and no chaining:

```
"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" review [options] [--focus '<focus>']
```

- Pass the options in their original order. Write each option value (`REF`, `FILE`, `S`, `M`, `E`, `N`) as one single-quoted shell argument, for example `--input 'notes/a b.md'`.
- Pass the focus as one single-quoted argument to `--focus`. Omit `--focus` when there is none.
- In every single-quoted argument, write each `'` as `'\''`.

Without `--background`: return the command's stdout exactly as printed (agy's review and the `[agy-hp]` footer), with no commentary before or after. If it exits non-zero, return its stderr line verbatim. For an empty diff, also suggest making or staging changes, or passing `--base`; when the reason is `no staged changes to review`, suggest staging the changes with `git add`.

With `--background`, the command prints one JSON line instead. Reply from it with no other commentary:

- Exit 0 with status `started`: reply with these two lines.
  `agy job <jobId> started.`
  `Check it with /agy-hp:status <jobId>, fetch the review with /agy-hp:result <jobId>, or stop it with /agy-hp:cancel <jobId>.`
- Otherwise: `[agy-hp] status=<status>: <reason>` from the JSON. If stdout is empty, return the stderr line verbatim. For an empty diff, also suggest making or staging changes, or passing `--base`; when the reason is `no staged changes to review`, suggest staging the changes with `git add`.
