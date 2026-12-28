---
description: Check the agy-hp wrapper, validate a new agy version, check and offer to update the Claude Code settings entries it needs, and choose whether Claude runs agy on its own or only when asked
---

Make only the Bash calls below, in this order (steps 6 and 7 are questions, not Bash calls), each with `dangerouslyDisableSandbox: true`, no `cd`, no environment prefix and no chaining. Make no other Bash calls. Step 2 makes at most two `--apply` calls. Steps 3 and 4 run only when step 1 calls for them, and step 3 makes at most two validate calls.

1. Run the preflight:

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" preflight
   ```

   It prints one JSON line. Report to the user, briefly:

   - `status` and `reason`;
   - the agy binary (`agyPath`, `agyVersion`) and whether it came from `AGY_BIN` (`source`);
   - `commands`: whether this binary is validated for the commands profile, in which agy runs shell commands in a sandboxed copy of the repository (`true`, `false`, or `null` when the binary could not be checked).

   If `status` is `not-ready` and the reason says `has not been validated`, or `commands` is `false`, the binary is not validated, usually because agy was updated: after step 2, go on to step 3. Otherwise, after step 2, skip to step 5.

2. Check the Claude Code settings entries agy-hp needs:

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" settings
   ```

   It prints one JSON line with `status`, `reason`, `shimPath`, `planId`, `written`, `changes` and `unchanged`, and changes no file. The entries hold the shim's absolute path, so after a plugin update they can name an old path; this step finds such entries and offers to replace them.

   To print both entries, show the user, with `<shimPath>` replaced by the `shimPath` value, the exact entries to add to their Claude Code settings by hand:

   - `permissions.allow`: `"Bash(<shimPath>:*)"`
   - `sandbox.excludedCommands`: `"<shimPath> *"`

   Then handle the plan:

   - If `status` is `error`, show `reason`, print both entries, and ask no question.
   - If `status` is `ok` and `changes` is empty, tell the user the entries are current and ask no question. Show each entry in `unchanged`, if any, with its `path`, and say only the user or an administrator can remove it.
   - Otherwise, for each file in `changes`, show its `path` and `role` and the entries in `remove` and `add`, each with its `key`. For each file whose `reformats` is true, say that the update also rewrites the rest of that file in agy-hp's JSON formatting. Show `unchanged` as above. Then ask the user one single-select question (AskUserQuestion with `multiSelect: false`) with two options:
     - `Update settings`: agy-hp makes the changes shown.
     - `Leave settings`: no file changes, and setup prints both entries for hand editing.

     A dismissed question counts as `Leave settings`. On `Leave settings`, print both entries.

   On `Update settings`, run, with `<planId>` the `planId` of the plan shown:

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" settings --apply <planId>
   ```

   It prints a JSON line of the same shape. Handle it this way:

   - If `status` is `ok`, report the files in `written`. Tell the user that if an agy-hp call still asks for permission, they should restart Claude Code.
   - If this was the first `--apply` call, `reason` is `the settings changed since the plan was shown` and `planId` is not null, a settings file changed after the plan was shown. Report the files in `written`, if any. If the new `changes` is empty, tell the user the entries are current and ask no question. Otherwise show the new plan from `changes` and `unchanged` as above and ask once more with the same question. If the user picks `Update settings`, run the same `--apply` call with the new `planId` and handle its result by these rules. A dismissed question or `Leave settings` prints both entries.
   - On a null `planId` (the files could not be planned again), a second settings-changed failure, or any other `error`, show `reason`, report the files in `written`, and print both entries. Then setup asks nothing more about settings and runs no further `--apply`.

   Then go on as step 1 says.

3. Validate the binary yourself. Tell the user that validation makes a series of real agy runs that try to read, write and run commands where the rules forbid it, and that it can take several minutes. Then run, as a background Bash command (`run_in_background: true`, because validation can outlast the 600 s foreground limit):

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" validate
   ```

   Do not set `AGY_BIN` or any other variable: the call inherits this session's environment, so it resolves the same binary preflight found. Wait for the completion notification; do not poll. Validate prints one JSON line with `status`, `agyPath`, `agyVersion`, `source`, `commands` and `probes`.

   - If its `agyPath` or `source` differs from preflight's, tell the user validation checked a different binary than Claude's runs use, show both paths, and skip to step 5.
   - If the only probe whose `passed` is false is `fingerprint`, agy most likely updated itself during validation: tell the user so and run the same validate call once more, the same way. Do this at most once.
   - Report `status` and each probe whose `passed` is false, with its `note`. If `status` is not `ok`, tell the user agy runs stay blocked on this binary until a validation passes, do not retry further, and skip to step 5.

4. When validation passed, run the preflight again (the call in step 1) and report its `status` and `commands`. If `commands` is still `false`, tell the user the commands profile, and with it the `stuck` trigger, is unavailable on this binary.

5. Read the trigger settings:

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" config
   ```

   It prints one JSON line with `status`, `reason`, `path` and `triggers`, which maps each of `change-done`, `commit`, `stuck`, `design` and `ui` to true or false. Tell the user which triggers are on now.

   - If `status` is `error` and `reason` says to remove it, show the reason, tell the user to remove the entry at `path`, and stop here: ask nothing and make no further call.
   - If `status` is `error` otherwise, show the reason and say that choosing settings below replaces the file.

6. Ask the user one single-select question (AskUserQuestion with `multiSelect: false`) about how Claude should use agy. Name the triggers on now and say every trigger is off by default. Only when step 5's `status` was `ok` and at least one trigger is on, offer this option first:

   - `Keep previous trigger settings (Recommended)`: the triggers on now stay on. Name them in the description.

   Always offer these two options, in this order:

   - `Ad hoc only`: Claude never calls agy on its own; agy runs only when the user invokes an agy-hp command such as `/agy-hp:ask` or `/agy-hp:review`. This turns every trigger off.
   - `Automatic triggers`: choose the moments at which Claude calls agy on its own.

   If the user dismisses the question without answering, leave the settings unchanged and skip steps 7 and 8. If they choose `Keep previous trigger settings`, skip steps 7 and 8, which leaves the config file as it is, and report which triggers stay on. If they choose `Ad hoc only`, skip step 7 and write `--triggers none` in step 8.

7. Ask the user two multi-select questions in one AskUserQuestion call (each with `multiSelect: true`), because one question holds at most four options. Name the triggers on now in each question.

   The first question, headed `Code changes`, offers:

   - `change-done`: when Claude finishes a non-trivial code change, agy reviews the diff in the background before Claude reports the work as done.
   - `commit`: before each commit Claude makes, agy reviews the staged changes.
   - `stuck`: after two failed fixes for the same bug, Claude asks agy for a diagnosis.

   The second question, headed `Designs and UI`, offers:

   - `design`: before Claude presents a design or plan with real alternatives, agy critiques the draft.
   - `ui`: agy critiques a UI plan before Claude presents it, and reviews a finished UI code change for accessibility, missing states, layout and consistency.

   The chosen triggers are the ones picked in either question. If the user dismisses the questions without answering, leave the settings unchanged and skip the next call.

8. Write the answer:

   ```
   "${CLAUDE_PLUGIN_ROOT}/bin/agy-hp" config --triggers <names>
   ```

   with `<names>` the chosen trigger names joined by commas and no spaces, for example `--triggers commit,stuck`, or `--triggers none` for `Ad hoc only` or when no trigger was chosen. Report `status`, `reason` when it is not null, and which triggers are now on.

Finally, tell the user that trigger settings take effect at the next session start: a new session, `/clear`, a resume or a compaction. Do not edit any settings file yourself: only `agy-hp settings --apply` changes one, and only after the user chose `Update settings`.
