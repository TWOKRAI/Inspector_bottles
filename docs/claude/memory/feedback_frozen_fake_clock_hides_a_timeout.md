---
name: feedback-frozen-fake-clock-hides-a-timeout
description: "A frozen FakeClock never fires timeouts that run on it: a test 'the work outlives the caller's deadline' is green while the work dies on a real clock / стоящий фейковый таймер прячет таймаут, тест зелёный вхолостую"
mechanism: [test-doubles, test-assertions]
role: [reviewer, tester, developer]
module: [services/device_hub]
metadata:
  type: feedback
---

If the code under test hands a timeout to a component that measures it with an injected clock, a test with a frozen
fake clock cannot see that timeout expire. A claim "it keeps running after the caller gave up" needs one run with the
real clock.

**Why:** measured 2026-12-07 (F1s review). `safe_stop(now + 1.0)` answered "park continues"; with the real clock the
park failed "timeout" right after, servo stayed ON, a new jog was accepted. All 90 tests were green. The cause was in
the task design: park got the caller's remaining time as its own timeout.

**How to apply:** when a design passes a deadline down into another mechanism, ask which clock measures it, and pin the
"outlives" property on the real clock.
