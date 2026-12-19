---
description: Check the agy-hp wrapper, validate a new agy version, print the Claude Code settings entries it needs, and choose whether Claude runs agy on its own or only when asked
---

Make only the Bash calls below, in this order (steps 5 and 6 are questions, not Bash calls), each with `dangerouslyDisableSandbox: true`, no `cd`, no environment prefix and no chaining. Make no other Bash calls. Steps 2 and 3 run only when step 1 calls for them, and step 2 makes at most two validate calls.

1. Run the preflight:

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" preflight
   ```

   It prints one JSON line. Report to the user, briefly:

   - `status` and `reason`;
   - the agy binary (`agyPath`, `agyVersion`) and whether it came from `AGY_BIN` (`source`);
   - `commands`: whether this binary is validated for the commands profile, in which agy runs shell commands in a sandboxed copy of the repository (`true`, `false`, or `null` when the binary could not be checked);
   - with `<shimPath>` replaced by the `shimPath` value, the exact entries to add to their Claude Code settings:
     - `permissions.allow`: `"Bash(<shimPath>:*)"`
     - `sandbox.excludedCommands`: `"<shimPath> *"`

   Tell them the entries hold the shim's absolute path, so they must be re-added whenever that path changes, for example after a plugin update when the plugin is installed from a versioned marketplace cache.

   If `status` is `not-ready` and the reason says `has not been validated`, or `commands` is `false`, the binary is not validated, usually because agy was updated: go on to step 2. Otherwise skip to step 4.

2. Validate the binary yourself. Tell the user that validation makes a series of real agy runs that try to read, write and run commands where the rules forbid it, and that it can take several minutes. Then run, as a background Bash command (`run_in_background: true`, because validation can outlast the 600 s foreground limit):

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" validate
   ```

   Do not set `AGY_BIN` or any other variable: the call inherits this session's environment, so it resolves the same binary preflight found. Wait for the completion notification; do not poll. Validate prints one JSON line with `status`, `agyPath`, `agyVersion`, `source`, `commands` and `probes`.

   - If its `agyPath` or `source` differs from preflight's, tell the user validation checked a different binary than Claude's runs use, show both paths, and skip to step 4.
   - If the only probe whose `passed` is false is `fingerprint`, agy most likely updated itself during validation: tell the user so and run the same validate call once more, the same way. Do this at most once.
   - Report `status` and each probe whose `passed` is false, with its `note`. If `status` is not `ok`, tell the user agy runs stay blocked on this binary until a validation passes, do not retry further, and skip to step 4.

3. When validation passed, run the preflight again (the call in step 1) and report its `status` and `commands`. If `commands` is still `false`, tell the user the commands profile, and with it the `stuck` trigger, is unavailable on this binary.

4. Read the trigger settings:

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" config
   ```

   It prints one JSON line with `status`, `reason`, `path` and `triggers`, which maps each of `change-done`, `commit`, `stuck` and `design` to true or false. Tell the user which triggers are on now.

   - If `status` is `error` and `reason` says to remove it, show the reason, tell the user to remove the entry at `path`, and stop here: ask nothing and make no further call.
   - If `status` is `error` otherwise, show the reason and say that choosing settings below replaces the file.

5. Ask the user one single-select question (AskUserQuestion with `multiSelect: false`) about how Claude should use agy. Name the triggers on now and say every trigger is off by default. Offer these two options:

   - `Ad hoc only`: Claude never calls agy on its own; agy runs only when the user invokes an agy-hp command such as `/agy-hp:ask` or `/agy-hp:review`. This turns every trigger off.
   - `Automatic triggers`: choose the moments at which Claude calls agy on its own.

   If the user dismisses the question without answering, leave the settings unchanged and skip steps 6 and 7. If they choose `Ad hoc only`, skip step 6 and write `--triggers none` in step 7.

6. Ask the user one multi-select question (AskUserQuestion with `multiSelect: true`) that names the triggers on now. Offer these four options:

   - `change-done`: when Claude finishes a non-trivial code change, agy reviews the diff in the background before Claude reports the work as done.
   - `commit`: before each commit Claude makes, agy reviews the staged changes.
   - `stuck`: after two failed fixes for the same bug, Claude asks agy for a diagnosis.
   - `design`: before Claude presents a design or plan with real alternatives, agy critiques the draft.

   If the user dismisses the question without answering, leave the settings unchanged and skip the next call.

7. Write the answer:

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" config --triggers <names>
   ```

   with `<names>` the chosen trigger names joined by commas and no spaces, for example `--triggers commit,stuck`, or `--triggers none` for `Ad hoc only` or when no trigger was chosen. Report `status`, `reason` when it is not null, and which triggers are now on.

Finally, tell the user that trigger settings take effect at the next session start: a new session, `/clear`, a resume or a compaction. Do not edit any settings file yourself.
