---
description: Run the reviewer agent on the finished implementation, its model never below the author's tier. Call after every task or wave.
---

Launch the **reviewer** agent (subagent_type: "reviewer", `run_in_background: false` — the result is needed in this same turn). Model by the author of the code: `.claude/CLAUDE.md` «Model by class» (Sonnet author → `sonnet`, `opus` for a complex task; Opus author → `opus` or `cto`).

Pass to it:
1. What to review: git diff, specific files, or a Task X.Y number
2. The task's original spec (acceptance criteria)
3. Context: "Read CLAUDE.md for the architectural rules"

If $ARGUMENTS is empty — review the latest changes (`git diff` from the last commit).

After getting the result:
- If APPROVED — inform the user
- If CHANGES REQUESTED — show the list of fixes and send it to the task's author (re-summon by agentId; `project-rules` §5 «One executor per task»). The iteration limit is `project-rules` §7
- If Reviewer raises security questions — run `/dev:security-review`

What to review: $ARGUMENTS
