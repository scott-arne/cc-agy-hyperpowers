---
description: Check the agy-hp wrapper and print the Claude Code settings entries it needs
---

Make exactly one Bash call, with `dangerouslyDisableSandbox: true`, no `cd`, no environment prefix and no chaining:

```
"${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" preflight
```

It prints one JSON line. Report to the user, briefly:

- `status` and `reason`;
- the agy binary (`agyPath`, `agyVersion`) and whether it came from `AGY_BIN` (`source`);
- with `<shimPath>` replaced by the `shimPath` value, the exact entries to add to their Claude Code settings:
  - `permissions.allow`: `"Bash(<shimPath>:*)"`
  - `sandbox.excludedCommands`: `"<shimPath> *"`

Tell them the entries hold the shim's absolute path, so they must be re-added whenever that path changes, for example after a plugin update when the plugin is installed from a versioned marketplace cache. If `status` is `not-ready` and the reason names `agy-hp validate`, tell them to run `"<shimPath>" validate` once, outside Claude's sandbox. Do not edit any settings file yourself.
