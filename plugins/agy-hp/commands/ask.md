---
description: Ask Antigravity (agy) a read-only question; add --sealed to give it no tools
argument-hint: "[--sealed] [--model M] <prompt>"
---

Raw arguments:

```
$ARGUMENTS
```

If no prompt was given, ask the user what to ask agy and stop. Otherwise make exactly one Bash call, with `dangerouslyDisableSandbox: true`, no `cd`, no environment prefix and no chaining:

```
"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" ask [--sealed] [--model M] -- '<prompt>'
```

- Copy `--sealed` and `--model M` from the arguments, if present, before `--`, unchanged.
- Everything else is the prompt. Pass it after `--` as one single-quoted shell argument, writing each `'` inside it as `'\''`.

Return the command's stdout exactly as printed (agy's answer and the `[agy-hp]` footer), with no commentary before or after. If it exits non-zero, return its stderr line verbatim.
