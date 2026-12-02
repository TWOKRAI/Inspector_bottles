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

## Итерация ревью этапа 5 (CHANGES REQUESTED, 1 из 2)

Сделаны пункты 1–3. Пункт 4 ждёт решения лида. Пункт 5 не сделан: остановился на пределе контекста.
Передача: `docs/handoffs/2026-12-02_task-1.5i-teamlead-c3.md`.

Изменения:
- `test_document_sweeper_hazards.py`: порог `seen[1] - seen[0] >= 0.39` → `>= 0.3`. Остальные временные проверки
  имеют запас ≥ 50 мс (`0.45 ≤ elapsed` при ожидании 0,5 с; `elapsed ≤ 0.2` при мгновенном стопе); `approx(…, abs=1e-6)`
  сравнивает вычисленные `due`, а не часы. Новые тесты: `test_stop_then_start_with_a_hung_pass_never_overlaps`
  (пик одновременных проходов `== 1`), `test_unwire_waits_for_a_hung_pass_of_a_replaced_thread`.
- `observability_wiring.py`: механика `after` удалена. Вместо неё — один замок прохода на процесс
  (`_SWEEP_PASS_LOCK_ATTR = "_document_sweep_pass_lock"`). `_take_pass` берёт его порциями по 0,05 с и
  выходит при остановке. `_sweeper_loop` держит его только на время прохода. `_await_sweeper(svc, handle, pass_lock)`:
  при снятии плоскости в тот же срок 0,5 с ждёт и конец идущего прохода любого потока процесса. При перезапуске
  ждёт только выхода прежнего потока: иначе проход нового потока дал бы ложный WARNING. Замок остаётся на процессе
  после `unwire`, и это закрывает дыру ревьюера «стоп, потом старт».
- `Services/documents/store.py` `_stamp_lets`: `OverflowError` в перехвате. Новый
  `Services/documents/tests/test_sweep_stamp_unreadable.py`: 7 нечитаемых отметок (`int-1e400`, `float-inf`, `str`,
  `bool`, `list`, `null`, `broken`) → `claim_pass` = `True`.

Пункт 4 — решение лида. `IJournal.close` (`Services/journal/interfaces.py` L790–796): `close(self, timeout: float = 2.0)`,
Pre: «Фреймворк зовёт без аргументов». Шов фреймворка структурный, `Services` не импортирует, а сток старой формы
(`close(self)`) аргумента не примет. По сигнатуре шов не знает, можно ли передать `timeout`. Варианты — в передаче.

Прогоны (гейт, `inspector-bottles-journal`):
- `light`: слепые + `test_document_sweeper_hazards.py` + `test_observability_documents_hazards.py` +
  `test_observability_document_wiring.py` + `test_sweep_stamp_unreadable.py` → `70 passed in 16.06s`;
- `light`: 39 файлов радиуса → `521 passed in 152.73s`;
- `medium`: `Services/journal/tests` → `717 passed in 122.55s`;
- `medium`: `Services/documents/tests` → см. итоговое сообщение;
- `ruff check` + `ruff format --check` на 5 изменённых файлов → `0`; `git grep` импорта `Services` во фреймворке → пусто.

Новые инъекции (гарантия → файл → ожидаемые красные):

| # | Гарантия | Патч | Ожидаемые красные |
|---|---|---|---|
| R1 | новый поток ждёт замка прохода | `W` `_sweeper_loop`: `while _take_pass(...)` → `while not stop.is_set()` и убрать `pass_lock.release()` | `H::test_stop_then_start_with_a_hung_pass_never_overlaps` (пик 2), `H::test_restart_during_a_stuck_pass_never_sweeps_twice_at_once` |
| R2 | остановленный поток не висит на замке | `W` `_take_pass`: `acquire(timeout=…)` → `acquire()` | надёжного красного нет (см. «Ненадёжно») — в матрицу не включать |
| R3 | снятие ждёт идущий проход заменённого потока | `W` `_stop_document_sweeper`: третий аргумент `_await_sweeper` → `None` | `H::test_unwire_waits_for_a_hung_pass_of_a_replaced_thread` (elapsed < 0.4, WARNING 1 вместо 2) |
| R4 | замок прохода переживает `unwire` | `W` `start_document_sweeper`: всегда новый `threading.Lock()` | `H::test_stop_then_start_with_a_hung_pass_never_overlaps` |
| R5 | нечитаемая отметка пускает | `Services/documents/store.py`: убрать `OverflowError` из перехвата | `test_sweep_stamp_unreadable.py::…[int-1e400]` |

Ненадёжно в этой итерации:
- R2 слабая: остановленный поток, ждущий замка без срока, получит замок, когда застрявший проход вернётся, и выйдет
  по проверке `stop` — тесты это не различат. Красного от R2 не обещаю.
- Красный до правки для `int-1e400` я не запускал: опираюсь на `repro1.py` ревьюера (C).
- Пункт 5 (тесты с настоящим `Journal`, закрытое хранилище, смена периода) не сделан.

## Итерация ревью 1, продолжение (пункты 4 и 5)

Решение по п. 4 — лида (бриф c4). Правки не закоммичены, коммитит лид.

### Изменения

- `observability_wiring.py`: константа `DOCUMENT_STOP_BUDGET_SEC = 2.0`; `unwire_document_sink` засекает вход
  (`time.monotonic()`), после `_stop_document_sweeper` считает остаток `2.0 − прошло` и зовёт `_close_within(close, остаток)`.
  `_close_within`: `inspect.signature(close).bind(timeout=…)` без вызова; связалось → `close(timeout=остаток)`,
  `TypeError`/`ValueError` связывания → `close()`. Вызов `close` всегда один. Отклонение от брифа: остаток снизу
  ограничен `0.05` (`_SWEEPER_MIN_WAIT_SEC`), чтобы Pre `timeout > 0` держался и при логгере, вставшем дольше 2 с.
  На обычном пути ограничение не действует.
- `Services/journal/interfaces.py`: Pre `IJournal.close` — фреймворк передаёт остаток общего срока, если `close`
  принимает `timeout`; иначе зовёт без аргументов.
- `test_document_sweeper_hazards.py`: 4 теста — `test_unwire_passes_remaining_budget_to_close` (висящий проход →
  `1.5 ± 0.05`), `test_quick_stop_leaves_close_almost_the_whole_budget` (`1.7 ≤ t ≤ 2.0`),
  `test_old_form_close_is_called_without_argument`, `test_type_error_inside_close_is_not_retried` (вызов один).
- Новый `Services/journal/tests/test_sweeper_unwire_real_journal.py` (п. 5а): настоящий `Journal`
  (`make_journal_sink`, SQLite в `tmp_path`, политика опубликована, `cap_rows: 0`), вызывающий — шов фреймворка.
  Проход растянут настройкой хранилища (`PURGE_CHUNK_ROWS` 100, `PURGE_CHUNK_PAUSE_SEC` 0,3; 2000 строк ≈ 6 с).
  Долгий проход: `1.9 ≤ elapsed ≤ 2.3`, WARNING один, `at_close − final ≤ 100` (не больше куска), `final > 0`.
  Короткий (300 строк, пауза 0,03): WARNING нет, строк 0, `elapsed ≤ 0.8`.
- Новый `Services/documents/tests/test_store_closed_and_interval_change.py` (п. 5б, 5в). Закрытое хранилище:
  `claim_pass` → `StorageFailure("DocumentStore закрыто: отметка прохода не берётся", action="claim_pass",
  failure_cause="StoreClosed")`, `now()` не зван, отметка в файле прежняя (`mono` 1000.0); пустой `rev`, `min_age`
  `-1`/`nan` на закрытом → `ValueError` (проверка аргументов раньше «закрыто»). `write_batch_sync` → `StorageFailure`
  `action="write_batch"` (не `write_batch_sync`), `StoreClosed`, и для пустой пачки; `wait_sec=inf` → `ValueError`;
  строк не прибавилось; повторный `close` — не ошибка. Смена периода (`r1`): 3540 при 1000 → `True`; 3540 при 1539 →
  `False`; 540 при 1539 → `False`, при 1540 → `True`; 540 при 2079 → `False`, при 2080 → `True`; 3540 при 2620 и
  5619 → `False`, при 5620 → `True`; отметка `("r1", 5620.0)`.

### Прогоны

Красный до правки (команда — гейт `light`, `-k "budget or old_form or type_error"`):
`FAILED …::test_unwire_passes_remaining_budget_to_close` — `AssertionError: [2.0]` (ожидалось `1.5 ± 0.05`);
`1 failed, 3 passed`. После правки зелёный.

Замер долгого прохода с настоящим `Journal` (зонд в scratchpad, 3 повтора): `elapsed` 2.005 / 2.005 / 1.999,
`at_close = final = 1300`, WARNING 1. До правки ожидается ~2,5 с (0,5 + `Journal.close(timeout=2.0)`).

Прогоны (гейт, `inspector-bottles-journal`, python — main `.venv`, `PYTHONPATH` = дерево; `multiprocess_framework`
→ `…\worktrees\journal-t15i\multiprocess_framework\__init__.py`):
- `light`: 4 новых теста до правки → `1 failed, 3 passed`;
- `light`: `test_document_sweeper_hazards.py` + `test_document_sweeper_thread.py` → `37 passed in 12.93s`;
- `light`: `test_sweeper_unwire_real_journal.py` → `2 passed in 5.46s`;
- `light`: `test_store_closed_and_interval_change.py` → `3 passed in 2.97s`;
- `medium`: `Services/journal/tests` → `719 passed in 83.98s` (717 + 2);
- `medium`: `Services/documents/tests` → `294 passed in 138.15s` (291 + 3);
- `light`: 10 файлов фреймворка, которые зовут `unwire_document_sink`/`_flush_observability` (`git grep -l`):
  sweeper hazards/thread, `test_observability_documents_hazards.py`, `test_observability_document_wiring.py`,
  `test_observability_documents_real_wiring.py`, `test_command_observer_seam.py`, `test_process_root_acceptance.py`,
  `test_wide_event_real_wiring.py`, `process_manager_module/tests/test_process_root_pm_acceptance.py`,
  `test_stop_summary_hazards.py` → `109 passed in 20.25s`;
- `ruff check -q` + `ruff format --check` на 5 файлов → `rc=0`, `5 files already formatted`; `bandit -ll` → `rc=0`;
- `git grep -nE "^\s*(from|import)\s+Services" -- multiprocess_framework ':!*.md' ':!**/tests/**'` → пусто.

### Новые инъекции

Гарантия → патч → ожидаемые красные. `J` = `Services/journal/tests/test_sweeper_unwire_real_journal.py`,
`D` = `Services/documents/tests/test_store_closed_and_interval_change.py`, `S` = `Services/documents/store.py`:

| # | Гарантия | Патч | Ожидаемые красные |
|---|---|---|---|
| R6 | `close` получает остаток срока | `W` `unwire_document_sink`: `_close_within(close, budget)` → `close()` | `H::test_unwire_passes_remaining_budget_to_close` (`[2.0]`), `J::test_unwire_during_a_long_pass_keeps_the_shared_deadline` (`elapsed` ≈ 2,5 > 2,3) |
| R7 | срок считается от входа | `W` `unwire_document_sink`: `budget = DOCUMENT_STOP_BUDGET_SEC` | те же два, что R6 |
| R8 | `close` зовётся один раз | `W` `_close_within`: `try: close(timeout=budget)` / `except TypeError: close()` вместо `bind` | `H::test_type_error_inside_close_is_not_retried` (`len == 2`) |
| R9 | старая форма — без аргумента | `W` `_close_within`: всегда `close(timeout=budget)` | `H::test_old_form_close_is_called_without_argument` (`closed_at is None`); вероятно, и другие двойники `close(self)` во фреймворке |
| R10 | после `close` не больше куска | `S` `_purge_rows`: удалить `if self._closed and not was_closed: return removed` | `J::test_unwire_during_a_long_pass…` (`final > 0` или `at_close − final ≤ 100`), `test_sync_wait.py::test_hazard_store_closed_between_chunks_stops_purge` |
| R11 | `claim_pass` на закрытом отказывает | `S` `claim_pass`: удалить проверку `self._closed` | `D::test_claim_pass_on_a_closed_store` |
| R12 | аргументы проверяются раньше «закрыто» | `S` `claim_pass`: перенести `if self._closed` выше проверки `rev` | `D::test_claim_pass_on_a_closed_store` (`StorageFailure` вместо `ValueError`) |
| R13 | `write_batch_sync` на закрытом отказывает и для пустой пачки | `S` `write_batch_sync`: `if not rows: return 0` выше проверки `self._closed` | `D::test_write_batch_sync_on_a_closed_store` |
| R14 | граница `min_age` включительно | `S` `_stamp_lets`: `moment - mono >= min_age` → `>` | `D::test_interval_change_between_passes` (1540 → `False`), тесты `test_sweep_stamp.py` с границей |

### Предлагаемая строка для ADR-PM-070

Не вносил, решает лид:
«Общий срок плоскости документов в `unwire_document_sink` — 2,0 с от входа (`DOCUMENT_STOP_BUDGET_SEC`): ожидание потока
уборки (до 0,5 с) входит в него, `close` стока получает остаток аргументом `timeout`, если его сигнатура такой аргумент
принимает (`inspect.signature(...).bind`, без вызова); иначе `close()`. Плоскость снова укладывается в 2,0 с, как до 1.5i.
Отвергнуто: повтор `close()` по `TypeError` (второй вызов при `TypeError` изнутри `close`); признак на стоке
(`close_accepts_timeout`) — новая поверхность протокола.»

### Что я оставил открытым / ненадёжным

1. Нижняя граница остатка (`0.05`) тестом не покрыта: для этого нужен логгер или `remove_observer`, вставший дольше
   2 с до `close`. Инъекция на неё не предлагается.
2. Короткий проход в `J::test_unwire_during_a_short_pass…` может закончиться раньше вызова `unwire` (≈ 0,1 с). Тогда тест
   проверяет тихий стоп без идущего прохода: он остаётся зелёным, но слабее. Строгий вариант — зацепка за паузу
   хранилища (`_PauseHook` из `test_sync_wait.py`).
3. Долгий проход держится на реальных паузах 0,3 с и реальном `Journal.close`. На сильно нагруженной машине
   `elapsed` может выйти за 2,3 с; запас до старых 2,5 с — 0,2 с.
4. `J` подменяет константы хранилища через `monkeypatch` (`PURGE_CHUNK_ROWS`, `PURGE_CHUNK_PAUSE_SEC`). Код прохода
   настоящий, но размер куска не боевой (2000).
5. Список из 39 файлов радиуса части C буквально в отчёте не записан. Вместо него прогнаны 10 файлов фреймворка,
   которые зовут `unwire_document_sink`/`_flush_observability`, и две папки `Services` (`medium`).
6. R9 предсказан не полностью: какие ещё тесты фреймворка покраснеют, не проверял (инъекции не запускал — по брифу).
7. `sentrux check .`, qex, serena не запускались. Поиск по памяти: `scripts/memory/search.py sweeper close timeout
   journal unwire` → 8 попаданий, ни одно не о сроке `close`.
