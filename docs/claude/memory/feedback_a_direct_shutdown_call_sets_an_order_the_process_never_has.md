---
name: a-direct-shutdown-call-sets-an-order-the-process-never-has
description: "Тест зовёт plugin.shutdown при висящем запросе воркера, а живой процесс сначала join-ит воркеры и только потом зовёт shutdown плагина: ветка обычным остановом не достигается / direct plugin shutdown in test, worker join precedes plugin shutdown, unreachable branch on live stop"
module: [process_module]
mechanism: [lifecycle, test-doubles]
metadata:
  type: feedback
  last-verified: 2026-12-06
---

В `ProcessModule` при закрытии сегмент `work` сначала останавливает и ждёт воркеры
(`process_lifecycle._WorkersStop.join_until` → `stop_all_workers`), и только потом
идёт `shutdown` плагинов. Прямой вызов `plugin.shutdown(ctx)` в тесте при висящем
запросе форвардера строит порядок, который в живом процессе возможен только если
воркер не уложился в срок. Замер (1.5m-race, стенд 2026-12-06, два прогона,
таймаут запроса 1 с): `All workers stopped` раньше строки shutdown плагина, записи
`robot_io.forward.in_flight_at_stop` нет ни одной, хотя слепой тест S7 зелёный.
Пока идёт `pre_stop`, форвардер берёт новые задания.

**Why:** предсказание стенда было выведено из теста, а не из порядка останова.

**How to apply:** перед предсказанием стенда про останов читать порядок закрытия
процесса; ветку «воркер ещё занят» называть страховкой, пока она не получена на
живом процессе.

Related: [[do-shutdown-on-unbooted-plugin-is-a-silent-noop]]
