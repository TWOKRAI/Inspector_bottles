---
name: feedback_rc0_without_pytest_summary_is_not_green
description: "A test run with rc=0 but no pytest summary line (N passed ... in ...) is not green; a runner agent killed a silent nested-suite test and the run still returned 0 (rc=0 без итоговой строки pytest — не зелёный прогон; тишина в логе, снятый по PID процесс, внешние тесты framework)"
mechanism: [test-infra, agents]
metadata:
  type: feedback
---

**Trap.** A run is read as green by its exit code alone. The exit code does not prove that pytest
finished.

Measured 2026-12-08: the `test-runner` agent saw 8 minutes of silence and killed the processes by PID
on its own. The run of the external framework tests then returned rc=0. The log stopped at 79% and had
no summary line.

The silence was normal. `multiprocess_framework/modules/tests/test_declarations_leak_order_independence.py`
starts nested test sets and prints nothing for more than 8 minutes. The full set of external framework
tests took 1184 s.

**How to apply.**

1. Green means both: rc=0 **and** the final pytest line `N passed ... in ...`. No line → the run is not
   finished. Report it as «not run to the end», never as green.
2. Before you call a run green, quote that line in the report.
3. Do not kill the external framework test run for silence. Give it at least 1184 s plus a margin.
4. A runner brief says: do not kill processes; report the silence and the last log line to the caller.
