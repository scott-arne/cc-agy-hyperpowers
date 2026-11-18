# Every review mode reads one private copy of the index

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-18-agy-hp-followups-design.md (decision 3)
- Recorded: 2026-11-18; plan docs/hyperpowers/plans/2026-11-18-agy-hp-followups.md removed at finish

## Decision

**Every review mode reads one private copy of the index.** Chosen:
`agy-hp review` reads the index through one private copy in every
mode, not only with `--staged`; the copy is streamed in chunks and
keeps the index's modification time. Rejected: reading the live index
outside staged mode, because a file staged after the scans that would
exclude it then joins `git diff HEAD`; rejected: a copy with a fresh
modification time, because git's racy-clean check compares each
entry's time with the index file's, so a same-size edit made in the
second of the last index write would vanish from the diff; rejected:
reading the whole index into memory before writing the copy, because
an index near the 1 GiB cap is then held whole.

## What implementation changed

Nothing recorded.
