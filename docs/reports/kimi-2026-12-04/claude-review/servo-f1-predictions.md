# Predictions (written BEFORE runs), reviewer claude-review-servo, 2026-12-05

P1 (R1 repro): device_io max_workers=2; get_status p1 = 3.0 s; event.clear; reconcile (unconfirmed, barrier key=None stays);
   event.set; one reconcile; vfd_run p2 -> completes only after p1 get_status ends: latency >= 0.8 s.
   Control (same, no pause pass): vfd_run p2 latency < 0.3 s.
P2 (flip during first capture): get_status p1 = 1.0 s; event.clear; reconcile in thread; set event at +0.2 s;
   then 5 ticks -> pause_calls == 1, resume_calls == 0, plugin RUNNING (hook paused, never resumed).
P3 (describe() raises): event.clear; 2 ticks 1.1 s apart -> wire == [] (no stop), pause_calls == 0, failure reason present.
I2 (ignore `second` in _pause_marked; second capture with busy goes to barrier again): test_pause_preempt.py all 12 green
   (no test covers "busy at 2nd capture -> refusal").
I3 (F1g: common command number assigned at handler run time instead of acceptance): T2 red (wire ['stop','park']),
   test_bad_or_spoofed red; T1 red.
F1a two-pass: test_pause_scenarios_r1_r3 with exactly two reconcile calls (as committed RED) -> green.
