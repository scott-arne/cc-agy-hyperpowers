---
description: Fetch the answer of a background agy job started with --background
argument-hint: "[job-id]"
---

Raw arguments:

```
$ARGUMENTS
```

The job id is the argument. If more than one was given, ask the user which one to fetch and stop. If none was given, use the most recent job id that `/agy-hp:ask --background` or `/agy-hp:review --background` started earlier in this conversation; if there is none, ask the user for a job id and stop.

Make exactly one Bash call, with `dangerouslyDisableSandbox: true`, no `cd`, no environment prefix and no chaining:

```
"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" result '<job-id>'
```

Write the job id as one single-quoted shell argument, with each `'` inside it written as `'\''`.

The command prints one JSON line whatever its exit code. Reply from it as follows, with no commentary before or after.

- If it exits 7 (status `running`): `agy job <job-id> is still running. Check again with /agy-hp:result <job-id>, or stop it with /agy-hp:cancel <job-id>.`
- If the status is `ok` or `denied`: return agy's answer exactly as written, then the footer line `[agy-hp] status=<status> profile=<profile> run=<runDir>`. The answer is the JSON's `text`. When `text` is null (an answer over 8 KiB), read the file named by `resultPath` with the Read tool, not another Bash call; read all of it, and return its contents without the line numbers the Read tool adds. If the answer is empty, or `text` and `resultPath` are both null, return only the footer line.
- Otherwise: `[agy-hp] status=<status>: <reason>` from the JSON. If stdout is empty, return the stderr line verbatim.
