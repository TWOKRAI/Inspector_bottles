---
name: feedback-probe-programs-move-to-the-start-pose-themselves
description: "Owner does not want to JOG the simulator arm by hand before a probe: the probe program brings the arm to its start pose itself. / проба на VRC сама выводит руку в стартовую позу, без ручного JOG"
module: [services/robot_comm, prototype/robot]
mechanism: [process]
metadata:
  node_type: memory
  type: feedback
---

On a Virtual Robot probe, put the move to the required start pose into the program the owner runs; do not ask the owner to JOG.

**Why:** 2026-12-08 the owner was asked to set J1 = 0, J2 = 0 by hand; the arm never moved (run 2 had the pose of run 1), and the owner asked for code that moves there. With `MovJ(2, 0)`, `MovJ(1, 0)` in front of the probe the next run answered the question.

**How to apply:** the move block refuses to move outside joint limits, goes at low speed, says what it did, and is reviewed before the run. Simulator only: the program cannot tell the VRC from the real controller. Pressing Run is the owner's consent for that one run — say so before they press it.
