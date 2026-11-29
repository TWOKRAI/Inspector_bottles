---
name: feedback_a_missing_pretooluse_hook_script_blocks_every_call
description: "A PreToolUse hook `python <script>` whose script is missing exits 2 and Claude Code treats 2 as a block — every matched tool call is refused; end the command with `; exit 0` (хук без файла блокирует все вызовы)"
mechanism: [hooks]
metadata:
  type: feedback
---

`python missing.py` exits with code 2. For `PreToolUse`, exit code 2 means "block the call". A hint-only hook that
lives in a plugin directory therefore blocks every `Bash`/`Edit` call on a branch, worktree or checkout where the
settings entry exists and the file does not.

Probe (2026-11-28, Claude Code 2.1.332, project path with a space): command without `; exit 0` and no script →
`echo hello` BLOCKED; the same command with `2>/dev/null; exit 0` → call executed, 0 refusals.

**Why:** the failure is silent until the file is absent, and then it stops all work, not one feature.

**How to apply:** a hook that must never block ends with `; exit 0` in the settings command itself, not only inside
the script; test it with the script removed. A guard that must block does the opposite on purpose.

Related: [[feedback_a_hook_dead_on_windows_by_a_trailing_cr]] — a hook also dies silently the other way round.
