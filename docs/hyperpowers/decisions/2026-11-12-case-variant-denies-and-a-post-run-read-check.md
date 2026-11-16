# Case-variant denies and a post-run read check

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 13)
- Recorded: 2026-11-15; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-13-agy-hp.md removed at finish

## Decision

**Case-variant denies and a post-run read check.** Chosen: where file
names are case-insensitive (darwin), the `read-only` profile also denies
every ASCII case spelling of each in-workspace exact-path deny, below the
workspace root; and after every run the wrapper checks each completed
read step by device and inode and withholds the answer when agy reached a
denied file or left the workspace (see "Case variants" and "Post-run read
check"). Rejected: denying every agy read on case-insensitive volumes,
which makes `read-only` unusable on macOS; enumerating spellings of
absolute paths outside the workspace, which grows as 2^n in the path
length; and wrapping agy in a Seatbelt profile, which needs its own
design and is deferred.

## What implementation changed

The plan's 2026-11-14 correction (Task 8 Step 6b) added the pieces this decision describes. `expand.case_variants` emits every ASCII case spelling of in-workspace exact-path denies when `globmatch.CASE_INSENSITIVE` is set. The variants count toward the shared 200000-entry cap, and exceeding it fails `read_file` closed. `readcheck.violations` runs after `run_agy` and before any output. It checks each `DONE` read step by `(st_dev, st_ino)` and by workspace containment, and any violation makes the result `blocked-by-claude`, exit 6, with the answer withheld. Live tests such as `test_outside_sibling_case_variant_is_withheld` cover it, and the shared `_denied_read_probe` helper now requires a `read_file` denial on the requested path.
