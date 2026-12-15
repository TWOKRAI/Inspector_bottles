# Task F7a · C-136 · применение настроек и миграция активных заданий

> Редакция 14.12.2026 по решению 40. [Протокол миграции](F7a.migration.md) заменяет прежнюю схему остановки и пересоздания как основной способ смены на ходу. Ниже сохранились исходные требования к синхронизации, транспорту и отказам. Одного rebuild_driver для приёмки недостаточно.

- **Статус:** [IN PROGRESS] · проект APPROVED, версия `e01e9060d443d8e44903e173c7029c6b3171b230`. Д1 сравнивает с действующим драйвером, повторный upsert не скрывает изменение. Д2 и Д3 применяются только после подтверждения границы исполнения и сохранения учёта по протоколу.
- **Level:** Senior · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** public-api-change (новые `DeviceManager.would_change`, `rebuild_driver`; `upsert` не меняется)
- **Dependencies:** N7, 2.15d (хаб и драйвер). Дефекты C-136 (`plans/queue/defects.md:427` основной папки), R-10 (B2 `device-tree-recipe`)
- **Gate:** `pre_report_gate.py`
- **Решение владельца:** 2026-11-29 «Записать дефект, чинить отдельно до 1.0» (`decisions.md:192-195`)

TASK: F7a — `device_sync_set` применяет изменённые `params`: драйвер пересоздаётся; шлёт бэкенд после `topology.apply`     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> tester(RED слепо) -> you(шаг 0, GREEN, break-injection) -> reviewer

DESIGN (decided by the lead — you type it, you do not derive it):
  Шаг 0 (отчёт лиду ≤ 10 строк): мост берёт носителя через `_resolve_device` на каждой команде (`vfd_driver.py:357-364`),
  но транспорт регистров моста может держать объект транспорта носителя (докстринг базы: «у зависимого на мосте транспорт
  общий с носителем»). Проверить по `transports.py`, что держит мост после пересоздания носителя; держит старый — стоп, лиду.
  Д1. `manager.py`: новый `would_change(raw) -> bool` — изменятся ли `params` или `transport` записи (зовётся ДО `upsert`).
      `upsert` (`:554`) и его возврат (запись) НЕ меняются: `test_manager.py` читает возврат в 5 местах (`:71`, `:81`,
      `:88`, `:322`, `:332`).
  Д2. Пересоздание: переподключение драйвер НЕ пересоздаёт (`_get_or_create_driver` `:1058` отдаёт кэш; выбрасывает только
      `remove` `:646`). Новый метод `DeviceManager.rebuild_driver(dev_id)`: `disconnect` -> `self._drivers.pop(dev_id)` под
      `_registry_lock` -> `connect` (драйвер строится фабрикой заново и читает новые `params` в `__init__`). Носитель:
      зависимые мосты уходят в деградацию прежним каскадом (`:698`) и подключаются после носителя (Д3).
  Д2а. (вердикт `cto` 2026-12-05 §7: дыра в брифе) Описать отказ `connect` в `rebuild_driver` ПОСЛЕ того, как старый
      драйвер уже снят: что видит оператор, в каком состоянии прибор и зависимые мосты, кто повторяет подключение.
      Вердикт поведение не задаёт — лид задаёт его и литерал до RED; тест обязателен.
  Д3. `plugin.py::cmd_device_sync_set` (`:1013` main) идёт на потоке приёма — пересоздание там НЕ делать (гонка с тактом
      прибора вне `_conn_queue`). Записям с `would_change -> True` и связью — `self._conn_queue.put(("rebuild", dev_id))`;
      `_process_conn_queue` (`:567`) на потоке супервизора связи зовёт `rebuild_driver` (новая ветка рядом с `"connect"`).
      Без изменений — не трогать. Порядок постановки — по рецепту, мосты в конец (B2, R-10).
  Д4. Для смены в паузе отправитель — бэкенд: `multiprocess_prototype/backend/orchestrator_hooks.py` после УСПЕХА `topology.apply` шлёт
      `device_sync_set` с `devices` нового рецепта. Предварительную мутацию из GUI до решения PM исключить. Подтверждённая ревизия обязательна.
  Д5. В running обычный topology.apply запрещён. PM и хаб проверяют право смены по протоколу F7a.migration.md, включая прямые вызовы и старые очереди.

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `Services/device_hub/manager.py` — Д1, Д2
  2. `Plugins/hub/device_hub/plugin.py` — Д3
  3. `multiprocess_prototype/backend/orchestrator_hooks.py` — Д4
  4. `Plugins/hub/device_hub/tests/test_sync_applies_params.py` — новый
  5. `multiprocess_prototype/backend/tests/test_orchestrator_hooks.py` — тест Д4
  6. `Services/device_hub/README.md` — строка C-136 снимается

REDS (predicted red tests, <= 10, `path::test_name`):
  - Plugins/hub/device_hub/tests/test_sync_applies_params.py::test_changed_params_factory_called_twice
  - ::test_new_driver_sees_new_value · ::test_unchanged_not_touched · ::test_carriers_before_bridges
  - ::test_bridge_works_after_carrier_rebuild · ::test_rebuild_runs_on_supervisor_thread
  - multiprocess_prototype/backend/tests/test_orchestrator_hooks.py::test_apply_success_sends_device_sync · ::test_apply_rollback_sends_nothing

ACCEPTANCE: рецепт A (`servo_off_running: warning`) -> `device_sync_set` рецепта B (`stop`) -> фабрика драйвера
  `robot_main` вызвана 2 раза (до и после), `conditions()` нового драйвера в `RUNNING` даёт `on_run == "stop"`, у старого
  объекта — `"warning"`; ПЧ без изменений — фабрика 1 раз; мост `vfd_b` на носителе `robot_main` подключён после него и
  команда `vfd_get_status` проходит; успешный `topology.apply` из `backend_ctl` -> одна `device_sync_set`; откат -> 0.
  `rebuild_driver` зовётся на потоке супервизора (имя потока в фейке), не на потоке команды.
  Инъекции: `rebuild_driver` без `pop` -> `test_changed_params_factory_called_twice`; порядок из `set` -> `test_carriers_before_bridges`;
  `rebuild_driver` прямо в `cmd_device_sync_set` -> `test_rebuild_runs_on_supervisor_thread`.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh medium <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short Plugins/hub/device_hub/tests multiprocess_prototype/backend/tests/test_orchestrator_hooks.py`

OUT OF SCOPE: схемы настроек (F7b); остальные функции GUI; `recipe.activate` во framework
TRAPS: переподключение робота пишет SERVO 0 (R2-S1): после смены рецепта оператор снова жмёт «Серво ВКЛ» — вопрос 8б
  плана; ручные приборы (origin не `recipe:*`) не трогать
HANDOFF IN: none
