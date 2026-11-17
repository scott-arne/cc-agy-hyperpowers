# Schema answers come from `structured_output`

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-12-agy-hp-design.md (decision 19)
- Recorded: 2026-11-17

## Decision

**Schema answers come from `structured_output`.** Chosen: with
`--json-schema`, the answer that the JSON check sees and that `text` and
`result.md` carry is the `result` event's `structured_output` object
when present, and `result.response` otherwise. Rejected: extracting a
trailing JSON object from `response`, which guesses at agy's prose; and
validating `response` alone, which failed a conforming review on agy
1.5.10 when the model put prose about a denied read before the JSON.

## What implementation changed

Nothing recorded.
