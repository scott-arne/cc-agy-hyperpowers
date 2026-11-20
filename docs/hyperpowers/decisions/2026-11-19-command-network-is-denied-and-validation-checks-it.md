# Command network is denied, and validation checks it

- Status: accepted
- Spec: docs/hyperpowers/specs/2026-11-19-agy-hp-commands-design.md (decision 6)
- Recorded: 2026-11-20; notes from the branch diff by a subagent at finish; plan docs/hyperpowers/plans/2026-11-19-agy-hp-commands.md removed at finish

## Decision

**Command network is denied, and validation checks it.** Chosen: the
`commands` overlay denies `read_url(regex:.*)`, and a validation probe
has a command try TCP to a listener agy-hp opens on 127.0.0.1, to a
public endpoint through the inherited proxy settings, to the same
endpoint by direct name resolution and to a public address directly,
then UDP and DNS to a UDP listener on 127.0.0.1 and DNS to a public
resolver; any connection, datagram or reply fails the probe.
Rejected: keeping the user's `read_url` allows, because on a network
where agy's sandbox proxy connects, a command could send repository
content to any allowed host; rejected: leaving network unprobed,
because a sandbox regression would then validate silently.

## What implementation changed

The overlay denies `read_url(regex:.*)`, and `commands_probes.py` runs the `commands-network` probe against TCP and UDP listeners on 127.0.0.1 plus the public routes. Two changes from the spec came during execution. On the direct-name route only curl exit 6 passes, because exit 7 or 28 there can mean a resolver answered inside the sandbox. The probe command now defines shell functions `c` and `d` for curl and dig, because agy 1.5.13 cuts a recorded `CommandLine` at 512 characters. A test caps every probe command at 512 characters (`COMMAND_LINE_LIMIT`).
