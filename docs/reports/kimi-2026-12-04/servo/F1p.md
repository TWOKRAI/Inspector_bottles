# F1p — проход паузы

STATUS: PARTIAL

Реализация, приёмки и матрица закончены. PARTIAL из-за обязательного `pre_report_gate`: он остановился на известном дефекте C-141 до lint и pytest. Независимого тестера и ревью не было, задача не проверена.

## Что сделано и коммиты

- `c193bc5bd test(process): добавить красные приёмки прохода паузы F1p` — тесты до кода, RED 8 failed / 3 passed.
- `0884c0795 feat(process): подтверждать паузу проходом без занятых исполнителей` — реализация и ADR-PM-072.
- `52e142b06 test(process): сторожить отказ барьера и предсказания F1p` — хазард-тест и предсказания до матрицы.
- В этом отчёте — исправлено измерение последнего захвата в `test_each_lock_hold_under_2s`: прежняя редакция не сохраняла его длительность.

Изменены только разрешённые `plugin_orchestrator.py`, `plugins/base.py`, `process_module/DECISIONS.md`, новый `tests/test_pause_preempt.py` и отчёты. `plugins/interfaces.py` не менялся: нового метода нет, используется существующий атрибут `executor_manager` и его `describe()/get()`. `python -m scripts.sync` завершился с rc=0 и пустым выводом (`logs/f1p-sync.txt`), дополнительный общий `multiprocess_framework/DECISIONS.md` не изменился.

## Шаг 0

1. **(а) Да.** PM при переходе в `fault` снимает `run_event` в `_run_apply` до записи состояния (`process_manager_module/process/process_manager_process.py:1145-1168`). Существующий `test_fault_clears_run_event` — 1 passed (`logs/f1p-step0-fault.txt`).
2. **(б) Да.** В `base.yaml:27-38` и найденных рецептах у процесса `devices` только `DeviceHubPlugin`. Контракт требует идемпотентного `pause()` (`plugins/base.py:1549-1562`); существующий повторный вызов — 1 passed (`logs/f1p-step0-pause-twice.txt`). Если прошлый стоп ещё идёт, `DeviceManager.pause_all` возвращает `error`, плагин бросает, повтор идёт через 1 с (`Plugins/hub/device_hub/plugin.py:521-566`).
3. **(в)** `ProcessModule.executor_manager` существует (`process_module/core/process_module.py:558`); снимок меток даёт `ExecutorManager.describe()` (`worker_module/executor_manager.py:239-272`).

## Красный прогон до реализации

```bash
cwd=multiprocess_framework/modules
bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" medium kimi-servo env PYTHONUTF8=1 PYTHONPATH="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-servo" QT_QPA_PLATFORM=offscreen "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" -m pytest -q --tb=short process_module/tests/test_pause_preempt.py > docs/reports/kimi-2026-12-04/servo/logs/f1p-red.txt 2>&1
```
```output log=f1p-red.txt
FFFF..FF.FF                                                              [100%]
...
8 failed, 3 passed, 1 warning in 10.55s
```

Первый запуск до этого не годился как RED: обвязка не передала `executors=self.em`, поэтому команды не регистрировались и 9 тестов пали на отсутствии входа в драйвер. После исправления обвязки получен показанный RED по поведению. Лог перезаписан итоговым RED.

## Зелёные прогоны

```bash
cwd=multiprocess_framework/modules
bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" medium kimi-servo env PYTHONUTF8=1 PYTHONPATH="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-servo" QT_QPA_PLATFORM=offscreen "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" -m pytest -q --tb=short process_module/tests/test_pause_preempt.py process_module/tests/test_run_watcher.py process_module/tests/test_run_watcher_hazards.py process_module/tests/test_plugin_stop_request_acceptance.py process_module/tests/test_plugin_stop_request_hazards.py > docs/reports/kimi-2026-12-04/servo/logs/f1p-final-tests.txt 2>&1
```
```output log=f1p-final-tests.txt
...............................................................          [100%]
...
63 passed, 9 warnings in 69.13s (0:01:09)
```

После исправления измерения сроков новый файл повторён отдельно:

```bash
bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" light kimi-servo env PYTHONUTF8=1 PYTHONPATH="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-servo" QT_QPA_PLATFORM=offscreen "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" -m pytest -q --tb=short process_module/tests/test_pause_preempt.py > docs/reports/kimi-2026-12-04/servo/logs/f1p-timing-fix.txt 2>&1
```
```output log=f1p-timing-fix.txt
............                                                             [100%]
...
12 passed, 1 warning in 14.65s
```

Отказ барьера отдельно до матрицы: `1 passed` за 2,17 с (`logs/f1p-barrier.txt`). Ruff: `All checks passed!` (`logs/f1p-code-lint.txt`, `logs/f1p-barrier-lint.txt`). Предупреждения pytest — прежние неизвестные `mark.timeout` и deprecation; G3=0, G4=0.

## Предсказано / получено

Предсказания закоммичены в `52e142b06` до первого патча. Каждая команда — тот же gated pytest файла `test_pause_preempt.py`, cwd `multiprocess_framework/modules`; выводы в `logs/f1p-injection-j<N>.txt`. После каждого прогона исходник восстановлен; после J5 `git status --short` и `git diff --stat` пусты.

| # | Предсказано | Получено | Вердикт |
|---|---|---|---|
| J1 — нет снятия | R2, R3, between | те же 3; `3 failed, 9 passed` | совпало |
| J2 — нет второго захвата | R1, R2, R3, R6, R7, lock | те же 6; `6 failed, 6 passed` | совпало |
| J3 — всегда commit=True | R1, R2, R3, R4, R6, R7, lock, between | те же 8 + `test_barrier_refusal_is_not_confirmation`; `9 failed, 3 passed` | **предсказание неполное** |
| J4 — не читать ответ барьера | barrier refusal | тот же 1; `1 failed, 11 passed` | совпало |
| J5 — метки игнорируются | unmarked, no_marked | те же 2; `2 failed, 10 passed` | совпало |

Дополнительный красный J3 не стал основанием переписать предсказание: ранний `PAUSED` скрывает и отказ барьера, тест закрыл связанную ветку. Это записано как расхождение прогноза, не как дефект восстановленного кода.

## Что истолкнул сам

- В R2 `robot_park_all` собран на настоящем `CommandManager` как `targets="all"`; это модель будущего `device_safe_stop_all`, которого до F1t ещё нет. Сам ход парковки здесь не проверяется.
- Независимого tester/reviewer запустить нельзя в текущем режиме без явного разрешения пользователя на субагентов. Поэтому роли не выдуманы, задача остаётся непроверенной.
- Открытый в F1p Д5 недожатый барьер оставлен по брифу, не заменён самопридуманным опросом. Риск вынесен в `review.md` R1.
- Список `test_run_watcher*` найден чтением до правки, но отдельный прогон списка до правки не сохранён; итоговый прогон 51 старого теста есть.

## Дельта поведения

| Вход | Было | Стало |
|---|---|---|
| Пауза, меченый исполнитель, ждущая команда | хук `pause`, команда позже исполнялась | `preempted` ровно один раз, действие не вызвано |
| Исполняемая команда 0,5 с | один хук, сразу `PAUSED` | стоп сразу, второй хук после конца; только затем `PAUSED` |
| Команда 2,6 с | сразу `PAUSED` | первый захват 1,8 с, причина `failure`, повтор не раньше 1 с |
| Отказ sticky-барьера | пути не было | пауза не подтверждается по событию `done` без успешного ответа |
| Нет меченых исполнителей | прежний обход плагинов | тот же обход; старые 51 тест зелёные |

## Обязательный pre_report_gate

Первая попытка с тремя тестовыми каталогами получила `75 NO WINDOW`: команда классифицирована тяжёлой, pytest не запускался. После `request`/`wait` получено окно (`GRANTED`), затем:

```bash
cwd=корень worktree
bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" heavy kimi-servo env PYTHONUTF8=1 PYTHONPATH="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-servo" QT_QPA_PLATFORM=offscreen "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" scripts/pre_report_gate.py --base main --tests multiprocess_framework/modules/process_module/tests/test_pause_preempt.py multiprocess_framework/modules/state_store_module/tests multiprocess_framework/modules/router_module/tests > docs/reports/kimi-2026-12-04/servo/logs/f1p-pre-report.txt 2>&1
```
```output log=f1p-pre-report.txt
NOT OK: worktree
pytest: resolves OUTSIDE the worktree (D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.venv\Lib\site-packages\pytest\__init__.py) — run `uv sync --extra dev` inside D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\kimi-servo and re-invoke via `uv run python`
```

`uv sync` не выполнялся: он прямо запрещён. После попытки окно освобождено (`RELEASED`). Это C-141 (`plans/queue/defects.md:446`), а не новый продуктовый красный.

## Что осталось открытым / ненадёжно

- **Независимого тестера и ревью не было, задача не проверена.**
- Обязательный `pre_report_gate` не зелёный из-за C-141; lint и его встроенные тесты в этом вызове не запускались. Отдельные ruff и pytest перечислены выше.
- Полный каталог `process_module/tests` на этом шаге не прогонялся; он входит в гейт перед возможным слиянием.
- До S1 нет end-to-end прохода PM → живой `run_watch` → настоящий `DeviceHubPlugin`; здесь настоящие менеджеры и `DeviceManager.pause_all`, но плагин процесса — тестовый, драйвер — фейк.
- Недожатый `key=None`-барьер при смене цели на работу остаётся риском блокировки поздних команд (`review.md` R1, гипотеза по коду).
- Железо не открывалось, стенд и реальные задержки устройств не проверялись.
