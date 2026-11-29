# Plugin `project-hooks`

Declares the hooks that exist only in this project, so that the settings composer keeps them.

| Hook | Event, matcher | Script |
|---|---|---|
| machine-load gate guard | `PreToolUse`, `Bash` | `.claude/plugins/dev/hooks/machine-gate-guard.sh` |
| result-form lint | `PostToolUse`, `Edit\|Write` | `.claude/plugins/dev/hooks/lint-result.sh` |

Why a separate plugin (defect C-133): the composer builds `settings.json` hooks from the `plugin.json` files.
These two entries were only in `settings.json`, so a rebuild dropped them. `claude-kit upgrade/sync --apply`
overwrites `dev/.claude-plugin/plugin.json` with the seed copy, so declaring them there would not survive.
A plugin that the seed does not ship is left untouched.

The scripts stay in `dev/hooks/`: running sessions and `scripts/machine_gate_tests` use those paths.
`sync --apply --prune-orphans` deletes files the seed does not ship, these two scripts included: do not pass it.

Rule: a hook written by hand into `settings.json` must also be declared in a plugin, or the next rebuild drops it.
