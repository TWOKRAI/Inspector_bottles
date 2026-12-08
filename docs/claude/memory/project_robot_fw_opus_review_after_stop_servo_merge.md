---
name: project_robot_fw_opus_review_after_stop_servo_merge
description: "Owner decision 2026-12-08: the Opus review of the robot firmware stop/servo rules (plans/robot-protocol-v2/fw-fable) is postponed until it is merged together with the stop-and-servo lane / ревью прошивки робота отложено до слияния с полосой стоп и серво"
module: [services/robot_comm, services/device_hub]
mechanism: [spec-scope, architecture]
role: developer
metadata:
  type: project
---

Владелец (2026-12-08) на предложение запустить независимое ревью Opus правил стопа и серво: «давай
потом, когда будет слито вместе с полосой стоп и серво. Пока что запомни». Тогда же пробы и проект
прошивки влиты в `main` без прогона тестов.

**Why:** правила стопа и серво прошивки должны проверяться вместе с тем, что сделала полоса «стоп и
серво», а не отдельно.

**How to apply:** ревью не запускать, пока работа не сведена с полосой «стоп и серво»; код прошивки (фаза B)
до этого ревью не писать. Во вход ревью: `RobotServoOn` занимает программу 1,1–1,2 с (замер только на VRC,
`docs/reports/2026-12-08_vrc-probe-f13.md`), и HALT в это время не исполнится; правки проекта после
второго круга ревью (`docs/reviews/2026-12-08_fw-fable-design-review-r3.md`) никто не перепроверял.
Правило «то, что двигает железо, ревьюит Opus» было предложено и **не принято и не отклонено**.
