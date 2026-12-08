---
name: project_robot_driver_one_foundation_many_vendors
description: "Owner requirement: the robot driver and protocol need one vendor-neutral foundation; Delta SCARA is only the first implementation, KUKA/Fanuc and others may follow / универсальный драйвер робота, один фундамент для разных роботов"
module: [services/robot_comm, services/device_hub]
mechanism: [architecture, protocol]
role: developer
metadata:
  type: project
---

Владелец (2026-12-08): «робот драйвер должен быть универсальным а роботы могут быть разные это драйвер
для delta scara. а могут быть другие Kuka fanuc и тп. Но надо чтоб был один фундамент».

**Why:** система не должна переписываться при смене производителя робота; совпадает с принципом
«framework универсален, прототип расходный».

**How to apply:** в контракте «ПК ↔ робот» (состояния, задания, события, стоп, правила безопасности) не
писать номера регистров и особенности Delta; они живут в адаптере Delta. Перед тем как закрепить в ядре
«4 оси», X,Y,Z,RZ или устройство Modbus-карты, спросить, переживёт ли это 6-осевого робота другой фирмы.
Чужие драйверы заранее не проектировать. См. [[feedback_robot_firmware_decides_by_robot_feedback_not_memory]].
