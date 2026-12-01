---
name: feedback-taskstop-may-leave-a-gate-waiter-alive
description: "TaskStop фонового скрипта на Windows мог оставить bash в живых: два конвейера стенда шли разом, окно освободил чужой экземпляр / a stopped background waiter may survive; make runner scripts single-instance"
metadata:
  type: feedback
  module: [scripts]
  mechanism: [test-infra]
---

**Trap.** A background script that waits for a gate window was stopped with TaskStop and replaced by a new script. The old one stayed alive. Both got the same window (the gate keys a window by session name, not by script instance), ran on the same ports, and the first to finish released the window under the other.

**Measured (2026-11-27, R2-S1a stand).** Two pipelines from 19:19:44: the second sim failed to bind (`WinError 10048`), its driver talked to the first sim, scenario S0 showed 6 exchanges that belonged to the neighbour, and both wrote the same `log/*.log`. The window was gone at 19:21:50 while the survivor ran until 19:32:30. The harness port check passed because the sim released the port after the check. TaskStop of the survivor later left its orchestrator listening on 8765.

**How to apply.**
- A runner script takes its own single-instance guard (`mkdir` of a lock directory) and exits before it touches the window or a port.
- It releases the window only if this instance got it, and stops at the first `NO WINDOW`.
- Each launch writes into its own log and run directories.
- After TaskStop, verify by effect (ports free, no new files), not by the "stopped" reply.

**Trigger.** Replacing or stopping a background script that waits for a window or starts servers.

**Seen again (2026-11-28).** TaskStop of a pre-merge runner killed the bash script but not the running `pytest` child: its log kept growing and ended with `585 passed` at 15:44:39, seconds after the window was released by hand to the next lane. The directory with the open log could not be renamed (`Permission denied`) until then. After TaskStop, wait until the log stops changing, then release the window.

**Seen again (2026-11-30, found 12-01).** An injection run that hung (`log_under_lock`) was stopped with TaskStop and reported as stopped. `env.exe` → venv `python` → uv `python` of `pytest ... test_classify_hazards.py test_groups.py` stayed alive for 19 hours (2 s CPU in total): a hung run writes nothing, so a quiet log proves nothing. After TaskStop of a hung run, check the process by PID.
