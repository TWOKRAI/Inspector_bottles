# 1.5i, часть C — поток уборки документов во фреймворке (отчёт teamlead)

Дерево: `.claude/worktrees/journal-t15i`, ветка `feat/journal-sweeper`, HEAD `9d8038a0c`. Правки НЕ закоммичены
(коммитит лид). Путь импорта из того же cwd, что pytest:
`D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\journal-t15i\multiprocess_framework\__init__.py`.

Вторая итерация — по сообщению лида: при расхождении брифа и контракта прав контракт.

## Изменения по файлам

| Файл | Что |
|---|---|
| `multiprocess_framework/modules/process_module/managers/observability_wiring.py` | `import math`; константы `MAX_PURGE_INTERVAL_SEC = 604_800.0`, `SWEEPER_THREAD_PREFIX`, `SWEEPER_STOP_TIMEOUT_SEC = 0.5`, `_SWEEPER_ATTR`, `_SWEEPER_MIN_WAIT_SEC = 0.05`, `_SWEEPER_LOCK`; `_sane_interval`; `_purge_interval` зовёт его; `sweep_process_documents` — отсев периода, `purge_periodic(интервал)` или `purge_expired()`, новый докстринг; `_Sweeper` (поле `after`), `_sweeper_say`, `_sweeper_loop`, `start_document_sweeper`, `_await_sweeper`, `_stop_document_sweeper`; вызов остановки в `unwire_document_sink` между `remove_observer` и `close()` |
| `multiprocess_framework/modules/process_module/core/process_module.py` (+4/-0) | импорт и вызов `start_document_sweeper(self)` сразу после `wire_document_sink(self)` (L793). `unwire_document_sink(self)` — последний шаг `_flush_observability` (L1646) |
| `multiprocess_framework/modules/process_module/heartbeat/process_heartbeat.py` (+5/-6) | вызов `self._sweep_documents()` и его комментарий из `_loop` убраны; `_sweep_documents` заморожен (докстринг «ЗАМОРОЖЕН (1.5i)»), не удалён |
| `multiprocess_framework/modules/process_module/tests/test_document_sweeper_hazards.py` | новый, 28 тестов (с параметрами) |

Чужие тесты не правились: ни один существующий тест не покраснел.

## Устройство (по контракту `retention.md` L162–175)

- `start_document_sweeper(svc) -> bool`. Под `_SWEEPER_LOCK`: прежний поток этого `svc` получает событие остановки.
  У `svc.document_sink` есть `purge_expired` → заводится daemon `documents-sweep-<имя>`, возврат `True`; нет →
  потока нет, ручка снимается, возврат `False`. Вне замка — ожидание выхода прежнего до 0,5 с; не вышел → WARNING
  `[observability] поток уборки документов не остановился за 0.5 с` (текст контракта, без добавок).
- Нет окна с двумя убирающими потоками одного `svc`: новый поток получает `after` — события выхода прежних потоков,
  ещё не вышедших (цепочка переносится, если прежний сам ждал своего прежнего). Первый проход — только после выхода
  всех; остановка прерывает это ожидание. Повторный старт срок уборки не обходит: первый проход нового потока идёт
  через `sweep_process_documents(svc, now=due)` и учитывает срок прежнего прохода. После `wire_document_sink` срок
  сброшен, проход сразу.
- `_sweeper_loop`: ожидание `after` → `due = monotonic()`; проход `sweep_process_documents(svc, now=due)` в
  `try/except Exception` (WARNING `[observability] поток уборки документов: <класс>`, поток живёт); `due += интервал`;
  срок в прошлом → `monotonic()`; `stop.wait(max(0.05, due − monotonic()))`. `done.set()` в `finally`.
- `_stop_document_sweeper` (из `unwire_document_sink`): ручка снимается под замком, событие остановки,
  `_await_sweeper` — общий срок 0,5 с на `done` потока и на его `after`; не дождались → тот же WARNING.
- Ожидание выхода — `done.wait(0.5)`, не `Thread.join(0.5)`: на CPython 3.12 `join`/`is_alive` из двух потоков
  может бросить. Лид принял, запись в DECISIONS — часть D.
- `_sane_interval`: число — только `int`/`float`, не `bool`, конечное, `> 0`, `≤ 604 800`; иначе `3600.0`.
  Строка `"60"` → `3600.0`. Строковых значений `purge_interval_sec` в тестах и конфигах нет (`git grep` пусто), старые
  тесты документов зелёные.

## Прогоны (команда → итог)

Все через `machine_gate.sh … inspector-bottles-journal`, python — main `.venv`, `PYTHONPATH=<дерево>`, cwd = корень дерева.

1. `light`: `test_document_sweeper_thread.py`, `test_document_sweeper_hazards.py`,
   `test_observability_documents_hazards.py`, `test_observability_document_wiring.py` → `61 passed, 1 warning in 11.32s`.
   Три слепых теста зелёные.
2. `light`: 39 файлов по радиусу правки (шов документов, корень процесса, журнал, бортовой самописец, широкие события,
   все `test_*heartbeat*`, `process_manager_module/tests/test_process_root_pm_acceptance.py`,
   `test_stop_summary_hazards.py`) → `519 passed, 23 warnings in 139.53s`.
3. `medium`: `Services/journal/tests` → `717 passed, 1 warning in 76.05s` (как на HEAD).
4. `ruff check -q` + `ruff format --check` на 4 файла → `rc=0`, `4 files already formatted`.
5. `sentrux check .` → `1 violation(s)`: `no_god_files` в `Services/journal/tests/test_command_origin.py`,
   `Services/device_hub/...` — не мои файлы. В изменённых файлах нарушений нет.
6. `git grep -nE "^\s*(from|import)\s+Services" -- multiprocess_framework ':!*.md'` → пусто.

Не запускалось: `process_module/tests` целиком (в первой итерации `medium` → `NO WINDOW`; во второй не повторял,
прогнан тот же список из 39 файлов). Красных нет, имён из `plans/queue/defects.md` не нужно.

## Бюджет остановки

Контракт (L176–178) уже даёт плоскости документов 2,5 с с 1.5i; бюджеты не менялись. Арифметика худшего случая
(`shutdown_timeout` 5,0; `stop_budget.py` L107–114): `infra_s = min(1.0, 0.8 × 5.0 / 4) = 1.0` — доля сегмента
`transport`, где идёт `_flush_observability` → `unwire_document_sink`; `work_s = 3.0`. Плоскость документов:
`0.5` (ожидание потока) `+ 2.0` (`Journal.close(timeout=2.0)`) `= 2.5` с, в 2,5 раза больше доли (до 1.5i — 2,0 с).
`work` израсходовал 3,0 с → `transport` начинается на 3,0 с → плоскость кончается на `3.0 + 2.5 = 5.5` с, после
`terminate` на 5,0 с (до 1.5i — `3.0 + 2.0 = 5.0` с, ровно на границе).

## Предлагаемые инъекции (гарантия → файл → ожидаемые красные)

`W` = `managers/observability_wiring.py`, `PM` = `core/process_module.py`, `HB` = `heartbeat/process_heartbeat.py`;
`T` = `test_document_sweeper_thread.py` (слепые), `H` = `test_document_sweeper_hazards.py`.

| # | Гарантия | Патч | Ожидаемые красные |
|---|---|---|---|
| C1 | шов процесса заводит поток | `PM`: удалить `start_document_sweeper(self)` | `T::test_process_wiring_starts_the_sweeper` |
| C2 | пульс не убирает | `HB`: вернуть `self._sweep_documents()` в `_loop` | `T::test_heartbeat_never_runs_document_sweep`, `H::test_heartbeat_does_not_sweep_on_any_thread` |
| C3 | стоп ждёт 0,5 с | `W` `_await_sweeper`: `event.wait(...)` → `True` | `T::test_sweeper_thread_lifecycle` (плечо 2), `H::test_stop_while_a_pass_runs`, `H::test_concurrent_unwire_during_a_pass`, `H::test_restart_during_a_stuck_pass…` |
| C4 | `unwire` останавливает поток | `W`: удалить `_stop_document_sweeper(svc)` в `unwire_document_sink` | `T::test_sweeper_thread_lifecycle`, `H::test_idle_stop_is_immediate_and_quiet` |
| C5 | отсев не конечного и > недели | `W` `_sane_interval`: убрать `not math.isfinite(value)` и `value > MAX_PURGE_INTERVAL_SEC` | `T::test_sweeper_thread_lifecycle` (плечо 4), `H::test_interval_is_sanitised…[nan/inf/-inf/604800.5/1e10]`, `H::test_poisoned_interval_attribute_is_sanitised_too` |
| C6 | `bool` и строка — не число | `W` `_sane_interval`: первое условие → `if False:` | `H::test_interval_is_sanitised…[True]`, `[60-str]` (`"60"`); `"часто"` даст `ValueError` в `float()` — тоже красный |
| C7 | `purge_periodic` с периодом | `W` `sweep_process_documents`: всегда `purge()` | `T::test_sweeper_thread_lifecycle` (плечо 1), `H::test_interval_is_sanitised…`, `H::test_repeat_and_concurrent…`, `H::test_real_sweep_is_not_skipped…` |
| C8 | исключение тела не убивает поток | `W` `_sweeper_loop`: убрать `try/except` вокруг прохода | `H::test_body_exception_is_heard…`, `H::test_throwing_logger_does_not_kill_the_loop` |
| C9 | бросающий логгер не убивает поток | `W` `_sweeper_say`: убрать `try/except` | `H::test_throwing_logger_does_not_kill_the_loop` |
| C10 | без догоняющей пачки | `W` `_sweeper_loop`: убрать `if due < moment: due = moment` | `H::test_slow_pass_does_not_trigger_catch_up_burst` |
| C11 | расписание по `due` | `W` `_sweeper_loop`: `due = time.monotonic() + interval` после прохода | `H::test_schedule_steps_by_interval_from_due`, `H::test_body_exception_is_heard…` |
| C12 | новый поток ждёт выхода прежнего | `W` `start_document_sweeper`: `after = ()` всегда | `H::test_restart_during_a_stuck_pass_never_sweeps_twice_at_once` |
| C13 | стоп прерывает ожидание | `W` `_sweeper_loop`: `stop.wait(x)` → `time.sleep(x); stop.is_set()` | `H::test_idle_stop_is_immediate_and_quiet`, `T::test_sweeper_thread_lifecycle` (плечо 1) |
| C14 | старт останавливает прежний | `W` `start_document_sweeper`: удалить `previous.stop.set()` | `H::test_repeat_and_concurrent…` (два живых потока), `H::test_start_without_purge_stops_the_previous_thread` |
| C15 | старт ждёт прежний до 0,5 с | `W` `start_document_sweeper`: удалить `_await_sweeper(svc, previous)` | `H::test_restart_during_a_stuck_pass…` (`elapsed ≥ 0.45`, WARNING) |

## Что я оставил открытым / ненадёжным

1. **Замок старта под инъекцией не проверяется надёжно.** Восемь одновременных стартов с барьером могут пройти и без
   `_SWEEPER_LOCK`: окно гонки мало. Инъекцию на замок не предлагаю.
2. **`start_document_sweeper` теперь держит зовущего** до 0,5 с, если прежний поток висит в проходе (по контракту).
   Первый старт в `_wire_observability_hub` не ждёт: прежнего потока нет.
3. **Проход, не вернувшийся за 0,5 с, продолжает на закрывающемся стоке.** Это держится на семантике части B
   (`Journal.close` ждёт идущий шаг). Двойники в моих тестах это не проверяют.
4. **Поток, не вышедший из прохода, остаётся daemon'ом** с тем же именем до возврата прохода. Слепой тест и мои
   тесты это учитывают; в проде он выйдет вместе с процессом.
5. Красный до правки я не перезапускал. Что слепые тесты красные на HEAD — по брифу и по чтению кода
   (`start_document_sweeper` на HEAD нет; пульс звал уборку на своём потоке).
6. `process_module/tests` целиком не прогнан, только 39 файлов по радиусу правки.
7. qex, serena, codegraph не использовались (точечные `grep`/`Read`). Поиск по памяти не запускался:
   memory hits — не проверено.
8. `DECISIONS.md` и `STATUS.md` (отмена «свой поток не заводится», `done.wait` вместо `join`) — часть D, не трогал.
