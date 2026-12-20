# 2026-12-19: Test entry rules when managed settings hold one key

`settings_update` has no test for managed settings that hold only one of the two current entries, or for a stale user entry replaced in place while managed settings already hold the current one. The code handles each key separately and is correct today; a test would pin that.

Source: [docs/hyperpowers/specs/2026-12-19-agy-hp-settings-update-design.md](docs/hyperpowers/specs/2026-12-19-agy-hp-settings-update-design.md), docs/hyperpowers/plans/2026-12-19-agy-hp-settings-update.md, Task 1

# 2026-12-19: Test the symlink-loop fallback in settings discovery

The `_resolve` fallback to `os.path.abspath` when a settings path is a symlink loop is untested. Reading such a path fails with ELOOP afterwards (an error for user, local and managed files, a skip for the shared file), so it fails closed.

Source: [docs/hyperpowers/specs/2026-12-19-agy-hp-settings-update-design.md](docs/hyperpowers/specs/2026-12-19-agy-hp-settings-update-design.md), docs/hyperpowers/plans/2026-12-19-agy-hp-settings-update.md, Task 1

# 2026-12-19: Test the OSError paths of settings apply

Two error branches in `settings_update.run` are untested: the re-read before a write failing with an OSError other than FileNotFoundError, and the OSError wrapping when the fresh plan is built after a stop. Both return an error and write nothing.

Source: [docs/hyperpowers/specs/2026-12-19-agy-hp-settings-update-design.md](docs/hyperpowers/specs/2026-12-19-agy-hp-settings-update-design.md), docs/hyperpowers/plans/2026-12-19-agy-hp-settings-update.md, Task 2

# 2026-12-19: Fault-inject write, fchmod and fsync in write_file

The fault-injection tests for `settings_update.write_file` cover only a failed rename. Failures of the write, `fchmod` and file `fsync` go through the same `try`/`finally` but are not tested.

Source: [docs/hyperpowers/specs/2026-12-19-agy-hp-settings-update-design.md](docs/hyperpowers/specs/2026-12-19-agy-hp-settings-update-design.md), docs/hyperpowers/plans/2026-12-19-agy-hp-settings-update.md, Task 2

# 2026-12-19: Test launch_dir selection in the settings subcommand

No test checks how `cli._settings` picks `launch_dir`: `None` when Claude runs at the project root, the launch subdirectory otherwise.

Source: [docs/hyperpowers/specs/2026-12-19-agy-hp-settings-update-design.md](docs/hyperpowers/specs/2026-12-19-agy-hp-settings-update-design.md), docs/hyperpowers/plans/2026-12-19-agy-hp-settings-update.md, Task 3

# 2026-12-19: Pin setup's no-question and retry rules in tests

The guard tests in `tests/test_commands.py` do not check that `setup.md` asks no question when the settings plan is empty or an error, or that it allows at most one retry and only with a non-null `planId`.

Source: [docs/hyperpowers/specs/2026-12-19-agy-hp-settings-update-design.md](docs/hyperpowers/specs/2026-12-19-agy-hp-settings-update-design.md), docs/hyperpowers/plans/2026-12-19-agy-hp-settings-update.md, Task 4
