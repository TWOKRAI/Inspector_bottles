# F1p — проход паузы

STATUS: IN PROGRESS

## Шаг 0

- (а) Да: `ProcessManagerProcess._run_apply` переводит `fault` и снимает `run_event` до записи состояния (`process_manager_process.py:1145-1168`). Тест `test_fault_clears_run_event`: 1 passed (`logs/f1p-step0-fault.txt`).
- (б) Да: во всех найденных рецептах процесс `devices` содержит только `DeviceHubPlugin`; контракт `pause()` требует идемпотентности, повторный вызов хаба проверен: 1 passed (`logs/f1p-step0-pause-twice.txt`). Если прошлый стоп ещё идёт, `pause_all` возвращает `error`, плагин бросает `RuntimeError`, оркестратор повторяет через 1 с.
- (в) `ProcessModule.executor_manager` существует; оркестратор получает его из `IProcessServices`-совместимого объекта. Менять `plugins/interfaces.py` не потребовалось: нового метода нет, используется существующий публичный атрибут ADR-PM-055 и `describe()/get()`.

## Файлы вне FILES, если потребует синхронизация ADR

`multiprocess_framework/DECISIONS.md` может быть изменён только командой `python -m scripts.sync`: это обязательный автоматически собираемый индекс после правки `process_module/DECISIONS.md`, ручной правки и расширения поведения там нет.

## Предсказания инъекций (закоммичены до матрицы)

Каждый прогон: `bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" medium kimi-servo env PYTHONUTF8=1 PYTHONPATH="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-servo" QT_QPA_PLATFORM=offscreen "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" -m pytest -q --tb=short process_module/tests/test_pause_preempt.py`, cwd `multiprocess_framework/modules`.

| # | Патч | Предсказанные красные |
|---|---|---|
| J1 | В `KeyedExecutor.cancel_pending` условие снятия заменено на `if False` | R2, R3, `test_between_passes_cancelled_by_second` |
| J2 | После успешного барьера плагин сразу помечен PAUSED, без следующего захвата и хука | R1, R2, R3, R6, R7, `test_each_lock_hold_under_2s` |
| J3 | Вызов хука всегда с `commit=True` | R1, R2, R3, R4, R6, R7, `test_each_lock_hold_under_2s`, `test_between_passes_cancelled_by_second` |
| J4 | Барьер проверяет только `done`, но не ответ | `test_barrier_refusal_is_not_confirmation` |
| J5 | `_pause_executors` выбирает исполнители независимо от `preempt_on_pause` | `test_unmarked_executor_untouched`, `test_no_marked_executor_unchanged` |

Любой дополнительный красный сверх таблицы — находка, а не подгонка предсказания после прогона.

## Проверка

Заполняется после инъекций и полного прогона задачи. Независимого тестера и ревью не было, задача не проверена.
