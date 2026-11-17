---
description: Check background agy jobs started with --background
argument-hint: "[job-id...]"
---

Raw arguments:

```
$ARGUMENTS
```

The job ids are the arguments. If none were given, use the job ids that `/agy-hp:ask --background` or `/agy-hp:review --background` started earlier in this conversation. If there are none, ask the user for a job id and stop.

Make exactly one Bash call, with `dangerouslyDisableSandbox: true`, no `cd`, no environment prefix and no chaining:

```
"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" status '<job-id>' ['<job-id>'...]
```

Write each job id as its own single-quoted shell argument, with each `'` inside it written as `'\''`.

The command prints one JSON line whatever its exit code. Reply from it with no other commentary:

- When the JSON has a `jobs` list, reply with one line per entry, using that entry's `jobId`:
  - a `running` job: `<jobId>: running`
  - a `done` or `lost` job: `<jobId>: <state> (result: <result>); fetch it with /agy-hp:result <jobId>`
- Otherwise: `[agy-hp] status=<status>: <reason>` from the JSON. If stdout is empty, return the stderr line verbatim.
