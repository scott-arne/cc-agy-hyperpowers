---
description: Have Antigravity (agy) review the current git changes (sealed: agy sees only the diff)
argument-hint: "[--base REF] [focus]"
---

Raw arguments:

```
$ARGUMENTS
```

Make exactly one Bash call, with `dangerouslyDisableSandbox: true`, no `cd`, no environment prefix and no chaining:

```
"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" review [--base REF] [--focus '<focus>']
```

- Copy `--base REF` from the arguments, if present.
- Any remaining text is the focus. Pass it as one single-quoted argument to `--focus`, writing each `'` inside it as `'\''`. Omit `--focus` when there is none.

Return the command's stdout exactly as printed (agy's review and the `[agy-hp]` footer), with no commentary before or after. If it exits non-zero, return its stderr line verbatim. For an empty diff, also suggest making or staging changes, or passing `--base`.
