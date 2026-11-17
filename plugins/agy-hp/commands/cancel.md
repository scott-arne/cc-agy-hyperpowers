---
description: Cancel a background agy job started with --background
argument-hint: "[job-id]"
---

Raw arguments:

```
$ARGUMENTS
```

The job id is the argument. If more than one was given, ask the user which one to cancel and stop. If none was given, use the job started earlier in this conversation by `/agy-hp:ask --background` or `/agy-hp:review --background` when there is exactly one such job; when there are none or several, ask the user which job id to cancel and stop.

Make exactly one Bash call, with `dangerouslyDisableSandbox: true`, no `cd`, no environment prefix and no chaining:

```
"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" cancel '<job-id>'
```

Write the job id as one single-quoted shell argument, with each `'` inside it written as `'\''`.

The command waits up to 15 s for the job to stop, then prints one JSON line whatever its exit code. Reply from it in one line, with no other commentary.

- Status `interrupted` with the reason `the job was cancelled`: `agy job <job-id> was cancelled.`
- If it exits 7 (status `running`): `Cancel requested for agy job <job-id>; it is still stopping. Check with /agy-hp:status <job-id>.`
- Status `ok` or `denied`: `agy job <job-id> had already finished; fetch it with /agy-hp:result <job-id>.`
- Otherwise: `[agy-hp] status=<status>: <reason>` from the JSON. If stdout is empty, return the stderr line verbatim.
