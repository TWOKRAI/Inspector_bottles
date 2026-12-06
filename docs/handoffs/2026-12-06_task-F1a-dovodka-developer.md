# Передача: F1a-доводка (пп. 1-8), developer claude-servo, 2026-12-06

Дерево `kimi-servo`, ветка `feat/kimi-servo`, HEAD на момент передачи `0e242503d` (слияние F1p-R). Кода доводки НЕТ: сделано
только чтение и один вопрос лиду. Тесты — только light через гейт, сессия `claude-servo-f1a2`; окно, полные наборы и
матрицу запросит лид после отчёта (request/wait/release не вызывать). Предсказания инъекций — в файл ДО любого прогона
инъекций, путь прислать лиду; без них матрицу не запускать. Задание: `.claude/worktrees/review-servo-f1/plans/2026-11-30_device-signal-foundation/tasks/F1a.md`,
раздел «Доводка» (пп. 1-8). Деревья `f1pr-dev`, `kimi-journal` не трогать. `SubagentHandback` отклоняется: итог — обычным текстом.

## Что выяснено (по коду, проверено чтением)

- API F1p-R: `ExecutorManager.preempt_on_pause() -> list[OrderedExecutor]` (объекты, не имена; `executor_manager.py:276`),
  `executor.held` (свойство), `ExecutorManager.get(name)`. Имя в списке проверять через идентичность: `em.get("device_io") in em.preempt_on_pause()`.
- Порядок в базе: `ProcessModulePlugin._do_configure` = `configure()` + `_auto_register_commands` -> READY (`plugins/base.py:1649`);
  `_do_start` -> `start()` (`:1666`). К `start()` реестр команд полон: условие «стоп и вопрос лиду» п.1 не наступило.
- Тестовые стенды грузят плагин через `Rig.boot()`: `_do_configure` затем `_do_start` (`test_spi_commands_acceptance.py:290`), значит
  проверка защиты, перенесённая в начало `start()`, в тестах сработает.
- Шаг 0 п.7: `immediate` без `preempts` ровно три — `robot_jog_hold` (отказ), `robot_jog_release` (проходит, `passes_hold`),
  `robot_set_servo` v1 (отказ). Всего `immediate` 11 = 8 стоп-класса + 3. Движущей оборудование команды вне описания нет
  (`hik_enum`, `hik_release` — собственные команды хаба, не закрываются). Вопросов к лиду по п.7 нет.

## Сделать (порядок)

1. **п.1** `plugin.py`: убрать переопределение `_do_configure` (стр. ~218-224); вызвать `self._check_stop_protection(ctx)` в начале
   `start()` (стр. ~312), до `_update_counters()` (там нужен `_device_io_max_workers`).
2. **п.2** в `_check_stop_protection` метку читать из `executor_manager.preempt_on_pause()` (сравнение идентичности с `get("device_io")`),
   не из `describe()["executors"]["device_io"]["preempt_on_pause"]`; `max_workers` по-прежнему из `describe()`.
3. **п.3** две константы модуля `_DEVICE_IO = "device_io"`, `_DEVICE_STOP = "device_stop"`, заменить строки в `plugin.py`.
4. **п.4 — ЛИД УТВЕРДИЛ ДОСЛОВНО (2026-12-06), можно править.** Литерал: `device_hub: device_io.max_workers=<n> меньше числа приборов (<m>) — команды приборов могут ждать друг друга`,
   условие `total > workers`. Тесты: `test_workers_warning` было `(5)` с «приборов+1» -> стало `меньше числа приборов (5)`;
   `test_workers_warning_registry_before_start` было `(6)` -> `(5)`. В отчёте — вход/было/стало. Литералы в тестах — числа и строка, не из кода; одна WARNING за жизнь плагина.
5. **п.5** `test_pause_scenarios_r1_r3` (`test_stop_not_blocked.py`): после F1p-R два вызова `reconcile_run_event` PAUSED не подтверждают
   (такт неблокирующий; единственный красный на слитом дереве). Срок PAUSED — литералом: R1 не позже 0,8 с (значения не из кода).
   Образец тактов и ожиданий — `multiprocess_framework/modules/process_module/tests/test_pause_preempt.py`.
6. **п.7** `Services/device_hub/spi.py`: `OpSpec.passes_hold: bool = False`; `robot_jog_release` -> `passes_hold=True`; дополнить докстринг.
   `plugin.py::_op_command`: если `spec.immediate and not spec.preempts and not spec.passes_hold` и `any(e.held for e in em.preempt_on_pause())`
   — ответ `{"success": False, "error": "preempted"}`, прибор не вызывается. Собственные команды хаба не закрывать. Остаток в ADR:
   команда, прошедшая проверку прямо перед закрытием приёма, исполнится. Новый тест `Plugins/hub/device_hub/tests/test_hold_immediate.py`,
   J1-J5 литералами из задания (прибор `p1` занят `vfd_get_status` 1,0 с; один такт паузы; стенд — `_Rig` из `test_stop_not_blocked.py`).
7. **п.8** в `_check_stop_protection`: у команды с `preempts` и своим `executor` (сейчас `robot_park_all` на `device_stop`) исполнитель в
   `preempt_on_pause()` -> одна причина `failure`, START заблокирован, одна ERROR, текст
   `СТОП не защищён: исполнитель стоп-команд закрывается паузой (<имена исполнителей через ", ">)`. Тест J6 в `test_hold_immediate.py`:
   у `device_stop` `preempt_on_pause: true` -> ровно одна такая причина с `(device_stop)`, одна ERROR, START отказан.
8. **п.6** пять шагов ревью: (1) ADR-DH взамен ADR-DH-016 с остатками `robot_park_all` и замером приёмки 6 (ADR-PH-005 уже есть; дополнить п.7/п.8
   и остаток п.7); (2) предсказания и матрица инъекций на доводку (файл предсказаний ДО прогона; инъекции: убрать проверку п.8 -> J6; убрать проверку
   `held` п.7 -> J1, J4; убрать `passes_hold` у `jog_release` -> J2; вернуть чтение `describe()` — см. п.2); (3) A1/A2 в отчёт; (4) полные наборы
   в окне лида; (5) отчёт в `docs/reports/kimi-2026-12-04/servo/F1a.md`, свой раздел.

## Побочные правки, которые вызовет работа (проверить light-прогонами файлов)

- `Services/device_hub/tests/test_no_private_driver_state.py`: `_SCANNED_FILES` 93 -> 94 с `test_hold_immediate.py` (файл в `Plugins/hub/device_hub/tests`).
- `Services/device_hub/tests/test_spi_contract.py`: точный кортеж полей `OpSpec` — добавить `passes_hold`.
- `test_op_commands.py`, `test_robot_v2_commands*.py`: проверить, что `passes_hold` не ломает литералы; `command_table` сравнивает `OpSpec` по всем полям.
- Правила: значения тестов литералами; предсказания не подгонять; не больше 2 итераций на красный; коммиты Conventional + Why/Layer/Refs + Co-Authored-By
  одним абзацем без пустых строк, без push; стейдж только явных путей.

## Light-прогон (образец)

`bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" light claude-servo-f1a2 env PYTHONUTF8=1 PYTHONPATH="<корень kimi-servo>" QT_QPA_PLATFORM=offscreen "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" -m pytest -q --tb=short -p no:cacheprovider <файл>`
