---
description: Check the agy-hp wrapper, print the Claude Code settings entries it needs, and choose which agy triggers Claude runs on its own
---

Make at most these three Bash calls, in this order (step 3 is a question, not a Bash call), each with `dangerouslyDisableSandbox: true`, no `cd`, no environment prefix and no chaining. Make no other Bash calls.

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

   Tell them the entries hold the shim's absolute path, so they must be re-added whenever that path changes, for example after a plugin update when the plugin is installed from a versioned marketplace cache. If `status` is `not-ready` and the reason names `agy-hp validate`, or `commands` is `false`, tell them to run validate once in their own terminal, outside Claude's sandbox, against the binary preflight found: `AGY_BIN="<agyPath>" "<shimPath>" validate` when `source` is `AGY_BIN` (a terminal without it may resolve a different agy), otherwise `"<shimPath>" validate`. Tell them to check that the `agyPath` validate prints matches the one above.

2. Read the trigger settings:

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" config
   ```

   It prints one JSON line with `status`, `reason`, `path` and `triggers`, which maps each of `change-done`, `commit`, `stuck` and `design` to true or false. Tell the user which triggers are on now.

   - If `status` is `error` and `reason` says to remove it, show the reason, tell the user to remove the entry at `path`, and stop here: ask nothing and make no further call.
   - If `status` is `error` otherwise, show the reason and say that choosing settings below replaces the file.

3. Ask the user one multi-select question (AskUserQuestion with `multiSelect: true`) that names the triggers on now and says every trigger is off by default. Offer these four options:

   - `change-done`: when Claude finishes a non-trivial code change, agy reviews the diff in the background before Claude reports the work as done.
   - `commit`: before each commit Claude makes, agy reviews the staged changes.
   - `stuck`: after two failed fixes for the same bug, Claude asks agy for a diagnosis.
   - `design`: before Claude presents a design or plan with real alternatives, agy critiques the draft.

   If the user dismisses the question without answering, leave the settings unchanged and skip the next call.

4. Write the answer:

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" config --triggers <names>
   ```

   with `<names>` the chosen trigger names joined by commas and no spaces, for example `--triggers commit,stuck`, or `--triggers none` when nothing was chosen. Report `status`, `reason` when it is not null, and which triggers are now on.

Finally, tell the user that trigger settings take effect at the next session start: a new session, `/clear`, a resume or a compaction. Do not edit any settings file yourself.
