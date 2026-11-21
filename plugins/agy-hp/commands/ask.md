---
description: Ask Antigravity (agy) a question, read-only by default; add --sealed to give it no tools, --commands to let it run commands in a sandboxed copy of the repository, --background to run it as a job
argument-hint: "[--sealed | --commands] [--background] [--input FILE]... [--schema S] [--model M] [--effort E] [--timeout N] <prompt>"
---

Raw arguments:

```
$ARGUMENTS
```

Read options only from the start of the arguments. Take the known options in turn: `--sealed`, `--commands`, `--background`, `--input FILE` (any number of times), `--schema S`, `--model M`, `--effort E`, `--timeout N`. Stop at the first word that is not one of them, or at `--`, which is dropped. Everything after that point is the prompt, even if it mentions an option. If the first word after the options starts with `--`, tell the user it is not a known option and stop.

If no prompt was given, ask the user what to ask agy and stop. Otherwise make exactly one Bash call, with `dangerouslyDisableSandbox: true`, no `cd`, no environment prefix and no chaining:

```
"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" ask [options] -- '<prompt>'
```

- Pass the options before `--` in their original order. Write each option value (`FILE`, `S`, `M`, `E`, `N`) as one single-quoted shell argument, for example `--input 'notes/a b.md'`.
- Pass the prompt after `--` as one single-quoted shell argument.
- Pass `--commands` as `--profile commands`: agy then works in a sandboxed copy of the repository and can run commands there, such as the tests.
- In every single-quoted argument, write each `'` as `'\''`.

Without `--background`: return the command's stdout exactly as printed (agy's answer and the `[agy-hp]` footer), with no commentary before or after. If it exits non-zero, return its stderr line verbatim.

With `--background`, the command prints one JSON line instead. Reply from it with no other commentary:

- Exit 0 with status `started`: reply with these two lines.
  `agy job <jobId> started.`
  `Check it with /agy-hp:status <jobId>, fetch the answer with /agy-hp:result <jobId>, or stop it with /agy-hp:cancel <jobId>.`
- Otherwise: `[agy-hp] status=<status>: <reason>` from the JSON. If stdout is empty, return the stderr line verbatim.
