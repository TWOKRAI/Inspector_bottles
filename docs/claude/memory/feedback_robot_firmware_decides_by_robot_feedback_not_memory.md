---
name: feedback-robot-firmware-decides-by-robot-feedback-not-memory
description: "Owner's rule for robot firmware design: act on what the robot reports now (feedback, messages), not on what the program remembers it did / прошивка робота решает по тому, что робот сообщает сейчас, а не по памяти программы"
metadata:
  type: feedback
  module: services/robot_comm
  mechanism: architecture
---

Owner, 2026-12-08, on the stop-rule hole in `plans/robot-protocol-v2/fw-fable/design.md`: it matters
that there is feedback from the robot and its messages; that is how to understand what is happening
with it and how to act.

**Why:** the hole was a command treated as "already executed" from the program's own memory while the
real servo state had changed.

**How to apply:** first list what can really be read (pose: yes; servo state: no reading found, only
`RobotServoOn/Off`; controller alarm: not caught). Where a reading exists, decide by it. Where none
exists, do not rely on memory: send the safe command again (servo off, belt stop) on every request.
Untested sources to probe: `registerErrorHandleFile` (RL manual p.177, 11.5), `SafetyStatus()`
(p.148, functional pause only). The second point is my derivation, not the owner's words.

**Приоритет владельца (2026-12-08):** «главное чтоб потом с реальными роботами работало всё».
**How to apply:** факт, проверенный только на Virtual Robot, называть так; опору прошивки на него
проверять на настоящем роботе до кода фазы, а прошивка при отказе не двигается и говорит причину.
