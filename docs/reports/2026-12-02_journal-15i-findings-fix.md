# 1.5i-fix: три находки матрицы «названный красный отсутствует»

Дерево: `.claude/worktrees/journal-t15i`, ветка `feat/journal-sweeper`, HEAD `7782b4f2f`. Продуктовый код не менялся; один тест усилен (C-C11, коммит `6c6f16e25`).
Источники: предсказания `git show fd9b2bd80:docs/reports/2026-12-02_journal-15i-injection-predictions-final.md`; отчёт матрицы `journal-t15i-inj/docs/reports/2026-12-02_journal-15i-injections.md`; патчи `inj2.py`.
Метод: тот же текстовый патч (ровно одно совпадение, CRLF учтён: `journal.py` и `process_heartbeat.py` — CRLF, `observability_wiring.py` — LF), копия `.orig`, прогон через `machine_gate.sh light journal-t15i-exec`, восстановление, проверка `git status`. Драйвер — вне дерева (`injfix.py` в scratchpad).

Путь импорта (из того же cwd, что pytest, `PYTHONPATH` = корень дерева, основной `.venv`):

```
D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\journal-t15i\multiprocess_framework\__init__.py
D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\journal-t15i\Services\journal\__init__.py
```

## Итог

Первая порция (B-I13, A-I1=C-C2, C-C3): все три предсказания ошибочны, тесты не слабы, править нечего. Вторая порция (C-C11, C-C12, 23 лишних красных, P-10) — ниже, после раздела «Не закрыто первой порции».

| находка | причина | что изменено | предсказано -> получено |
|---|---|---|---|
| B-I13 | патч `.get(storage_name, True)` — эквивалентный мутант: значение по умолчанию недостижимо | предсказание: патч заменён на B-I13b, тест оставлен | матричный патч: красных нет -> `15 passed`. B-I13b: 1 красный, названный -> `1 failed, 14 passed` |
| A-I1=C-C2 | `test_sweeper_thread_lifecycle` не создаёт `ProcessHeartbeat`, пульс в нём не участвует | предсказание: имя убрано из списка | 2 красных (оба сторожа пульса) -> `2 failed, 35 passed`; lifecycle зелёный |
| C-C3 | после замка прохода (R1) ожидание `pass_lock` дублирует `done.wait` на пути `unwire`; патч половинчатый | предсказание: красные только на пути `start`; пути `unwire` — патч C-C3b | матричный патч: 2 красных (оба на пути `start`) -> `2 failed, 35 passed`. C-C3b: красные все названные тесты -> `7 failed, 30 passed` |

## B-I13 · Services/journal/journal.py

Предсказание до прогона (по чтению кода): красных нет. Строка 1640 `storage = self._storages[storage_name]` стоит выше строки 1668 (`self._stamped.get(storage_name, False)`): имя, которого нет в `_storages`, роняет `KeyError` до проверки. `_stamped` (строка 438) строится из того же отображения `storages`, что и `_storages` (строка 435); записей в `_storages` после сборки нет (`git grep`: записей нет). Значит ключ в `_stamped` есть всегда, умолчание `.get` не читается: поведение патча равно поведению кода.

| вход | команда | результат |
|---|---|---|
| без патча | `injfix.py NONE 400 Services/journal/tests/test_sweep_stamp.py` | `15 passed, 1 warning in 25.97s` |
| B-I13 (матрица) | `injfix.py B-I13 …` | `15 passed, 1 warning in 21.53s`, красных нет |
| B-I13b | `injfix.py B-I13b …` | `1 failed, 14 passed`; красный: `test_sweep_stamp.py::test_hazard_storage_without_sweep_stamp_sweeps_every_tick` |

B-I13b — тот же замысел («хранилище без `ISweepStamp` не должно спрашиваться об отметке»), патч не эквивалентный: `if interval is not None and current and self._stamped.get(storage_name, False):` -> `if interval is not None and current:`. У `_NoStamp` `claim_pass = None`: вызов бросает `TypeError`, шаг ловит его, `sweep_pass == {"main": False}`, тест падает на ожидании `{}`. Строка предсказаний B-I13 -> заменить на B-I13b.

## A-I1=C-C2 · multiprocess_framework/modules/process_module/heartbeat/process_heartbeat.py

Предсказание до прогона (по чтению `test_document_sweeper_thread.py`, строки 127–179): `test_sweeper_thread_lifecycle` зовёт только `wire_document_sink`, `start_document_sweeper`, `unwire_document_sink`; `ProcessHeartbeat` в нём нет. Красные — `test_heartbeat_never_runs_document_sweep` и `test_heartbeat_does_not_sweep_on_any_thread`.

| вход | результат |
|---|---|
| без патча, два файла sweeper (`test_document_sweeper_thread.py`, `test_document_sweeper_hazards.py`) | `37 passed, 1 warning in 12.63s` |
| патч `self._sweep_documents()` после `self._sweep_observability_session()` | `2 failed, 35 passed, 1 warning in 12.76s`; красные: `test_document_sweeper_thread.py::test_heartbeat_never_runs_document_sweep`, `test_document_sweeper_hazards.py::test_heartbeat_does_not_sweep_on_any_thread` |

Совпадает с матрицей (`2 failed, 181 passed` в группе `fw`). Строка предсказаний A-I1=C-C2: убрать `test_sweeper_thread_lifecycle`. Оба сторожа смотрят на наблюдаемый эффект (вызов стока на потоке пульса), не на имя метода.

## C-C3 · multiprocess_framework/modules/process_module/managers/observability_wiring.py

Предсказание до прогона (по чтению `_await_sweeper`, строки 1695–1711): патч `quiet = True` убирает только `handle.done.wait`. На пути `unwire` (`pass_lock` передан) остаётся `pass_lock.acquire(timeout=остаток)`: висящий проход держит замок, ожидание те же 0,5 с и тот же WARNING. Значит `test_sweeper_thread_lifecycle` (плечо 2), `test_stop_while_a_pass_runs`, `test_concurrent_unwire_during_a_pass` зелёные. На пути `start_document_sweeper` (`pass_lock=None`) ожидания нет совсем: красные `test_restart_during_a_stuck_pass_never_sweeps_twice_at_once` (нижняя граница 0,45 с) и `test_unwire_waits_for_a_hung_pass_of_a_replaced_thread` (счёт WARNING). Выход потока (`done`) на пути `unwire` внешне не наблюдается отдельно: `done.set()` ставит сам поток до своего завершения, `is_alive()` остаётся истинным ещё миг.

Для C-C3b (оба ожидания отключены: `quiet = True` и `if False:` вместо `if quiet and pass_lock is not None:`) предсказаны красными: `test_sweeper_thread_lifecycle`, `test_stop_while_a_pass_runs`, `test_concurrent_unwire_during_a_pass`, `test_restart_during_a_stuck_pass_never_sweeps_twice_at_once`, `test_stop_then_start_with_a_hung_pass_never_overlaps`, `test_unwire_waits_for_a_hung_pass_of_a_replaced_thread`; возможен `test_unwire_passes_remaining_budget_to_close`.

| вход | результат |
|---|---|
| без патча (те же два файла) | `37 passed, 1 warning in 12.63s` |
| C-C3 (матрица) | `2 failed, 35 passed, 1 warning in 11.42s`; красные: `test_restart_during_a_stuck_pass_never_sweeps_twice_at_once`, `test_unwire_waits_for_a_hung_pass_of_a_replaced_thread` |
| C-C3b | `7 failed, 30 passed, 1 warning in 7.48s`; красные: `test_sweeper_thread_lifecycle`, `test_restart_during_a_stuck_pass_never_sweeps_twice_at_once`, `test_stop_then_start_with_a_hung_pass_never_overlaps`, `test_unwire_waits_for_a_hung_pass_of_a_replaced_thread`, `test_stop_while_a_pass_runs`, `test_concurrent_unwire_during_a_pass`, `test_unwire_passes_remaining_budget_to_close` |

Совпадение: все шесть названных красных, плюс один возможный (`test_unwire_passes_remaining_budget_to_close`) — предсказан как возможный, расхождения нет. Три теста из находки (`test_sweeper_thread_lifecycle`, `test_stop_while_a_pass_runs`, `test_concurrent_unwire_during_a_pass`) краснеют под C-C3b, то есть сторожа живые. Строка предсказаний C-C3: красные — два теста пути `start`; список из четырёх относится к C-C3b. «Лишний красный» матрицы (`test_unwire_waits_for_a_hung_pass_of_a_replaced_thread`) предсказан в R3, расхождения нет.

## После работы

- `git status --short` после каждого прогона: tracked-изменений нет; `*.orig` в дереве нет.
- Файлы первой порции — только этот отчёт (во второй порции добавлены тест и коммиты).
- Шире двух файлов sweeper и `test_sweep_stamp.py` тесты не гонялись: матрица в фоне грузит машину; группы `svcf` (46 passed) и `fw` (183 passed) — числа матрицы на `bb088fffb`, на `7782b4f2f` не перемерены.

## Не закрыто первой порции

- Предсказания для этого прогона составлены по чтению кода до запуска, но не записаны в файл до запуска (в отличие от матричных): проверяемость — по команде и выводу выше.
- B-I13b закреплён одним тестом; патч «`_has_sweep_stamp` всегда `True`» не прогонялся.
- На пути `unwire` `done.wait` внешне избыточно рядом с ожиданием замка прохода (после R1); код принят ревью, не трогался.

# Вторая порция

Тот же драйвер и порядок. Матрица закончена (RERUN-DONE 13:02): 59 id; совпало 30; лишние красные 23; названный красный отсутствует 4 (B-I13, A-I1=C-C2, C-C3 — разобраны выше; C-C11 — здесь); не применена 1 (C-C12); выжила как предсказано 1 (P-10).

## C-C11 · observability_wiring.py: тест слаб, усилен

Патч: `due += interval` -> `due = time.monotonic() + interval` (расписание от конца прохода, а не от срока). Предсказание до прогона: красные `test_schedule_steps_by_interval_from_due` (проход спит 0,03 с) и, вероятно, `test_slow_pass_does_not_trigger_catch_up_burst`; `test_body_exception_is_heard_and_the_loop_goes_on` зелёный. Причина: `time.get_clock_info('monotonic')` на этом Python 3.12.12 — `GetTickCount64()`, разрешение 0,015625 с; отказавший проход длится микросекунды, и оба расписания дают один и тот же отсчёт. Допуск теста 1e-6 с не помогает.

| вход | команда | результат |
|---|---|---|
| патч C-C11, тест до правки | `injfix.py C-C11 400 …/test_document_sweeper_hazards.py` | `2 failed, 32 passed`; красные: `test_schedule_steps_by_interval_from_due`, `test_slow_pass_does_not_trigger_catch_up_burst`; названный отсутствует (как в матрице) |
| правка теста | отказавший проход `time.sleep(0.03)` перед `raise`, период 0,2 с, ожидание `seen[1] - seen[0] == approx(0.2, abs=1e-6)` | — |
| без патча, hazards | `injfix.py NONE 400 …/test_document_sweeper_hazards.py` | `34 passed, 1 warning in 8.88s` |
| патч C-C11, тест после правки | `injfix.py C-C11 …` | `3 failed, 31 passed`; красные: `test_body_exception_is_heard_and_the_loop_goes_on`, `test_schedule_steps_by_interval_from_due`, `test_slow_pass_does_not_trigger_catch_up_burst` |
| без патча, одиночный тест, 5 повторов | `injfix.py NONE 200 …::test_body_exception_is_heard_and_the_loop_goes_on` | `1 passed` в каждом из 5 запусков (1,22–1,28 с) |

Предсказано до правки: после правки 3 красных под патчем и 34 passed без него — получено то же. Запас от нагрузки: проход 0,03 с против периода 0,2 с (у соседнего теста та же форма). `ruff check` и `ruff format --check` — чисто. Тест остаётся с ожиданием-литералом 0,2 с и без шпиона на имя API. C-C8 (убран `except` в цикле) после правки не перепрогонялся: правка только удлиняет первый проход.

## C-C12 · не пройдена

«НЕ ПРИМЕНЕНА: текст «было» найден 0 раз» — причина не CRLF (`observability_wiring.py` в LF, драйвер переводит строки сам), а удалённый механизм. Якорь `after = () if previous is None else (*previous.after, previous.done)` был в `108d0d978` (стр. 1664 файла); коммит `127876a93` («замок прохода вместо цепочки after») заменил цепочку замком прохода; в HEAD `git grep -c "previous.after"` пусто, у `_Sweeper.__slots__` слота `after` нет. Патча нет — применить нечестно. Замена — R1 (замок прохода снят): названные `test_stop_then_start_with_a_hung_pass_never_overlaps`, `test_restart_during_a_stuck_pass_never_sweeps_twice_at_once` красные (матрица: `3 failed`), поэтому свойство «два убирающих потока не работают одновременно» поломкой проверено.

## 23 лишних красных: тот же механизм или иной

Набор красных каждого id просмотрен литерально по отчёту матрицы; перепрогонов не было, вывод — по коду патча и по тексту теста. Красные вне файлов sweeper, `test_wiring_slice.py` и `test_sweeper_unwire_real_journal.py` не найдены ни в одном id. Для A-I11, C-C4, C-C6, C-C7, C-C13, C-C14 проверено разбиением по файлам.

| id | лишние красные | тот же механизм? |
|---|---|---|
| A-I2 | 8: `unreadable_stamp_lets_the_pass[7 видов]`, `interval_change_between_passes`, плюс предсказанные | да: проверка `_stamp_lets` снята — `claim_pass` не отказывает; эти тесты — про отказ/допуск по отметке |
| A-I3 | 3: `hazard_batch_name_lock_bounded_by_sync_wait`, `hazard_sync_busy_timeout_stays_on_its_connection`, `sync_wait_bounded_behind_own_process_writer` | да: снят `PRAGMA busy_timeout = rest_ms` — срок sync держится на нём |
| A-I4=B-I4 | 2: `hazard_queued_only_batch_waits_busy_timeout`, `hazard_sync_busy_timeout_stays_on_its_connection` | да: патч ставит `busy_timeout = 500` на queued-путь; оба теста про срок на соединении |
| A-I10 | 2: `hazard_chunk_failure_keeps_written_chunks_and_reports_removed`, `hazard_store_closed_between_chunks_stops_purge` | да: `PURGE_CHUNK_ROWS = 10**9` — кусок один; тесты требуют нескольких кусков |
| A-I12 | 3: те же два + `unwire_during_a_long_pass_keeps_the_shared_deadline` | да: пауза между кусками — окно, в котором тесты закрывают хранилище и растягивают проход; патч помечен вероятностным |
| P-1 | 1: `claim_pass_on_a_closed_store` | да: тест прямо проверяет «аргументы проверяются раньше `закрыто`» (ValueError `rev`) |
| P-2 | 1: `claim_pass_on_a_closed_store` | да: тот же тест, проверка `min_age` |
| P-3 | 15: `unreadable_stamp_lets_the_pass[7 видов]`, `claim_pass_on_a_closed_store`, `interval_change_between_passes`, `foreign_revision_never_blocks_own`, `hazard_claim_pass_failure_skips_storage`, `one_pass_per_interval_among_four_journals`, `stamp_expiry_reboot_and_manual_ticks`, два теста `sweeper_unwire_real_journal` | да: нечитаемая/пустая отметка перестаёт пускать проход — первый проход не берётся нигде; широкий набор ожидаем (в предсказаниях отмечено «не названо») |
| R14 | 2: `stamp_claim_contract`, `stamp_expiry_reboot_and_manual_ticks` | да: граница `>=` -> `>`; в предсказании названы «тесты test_sweep_stamp.py с границей» без имён |
| B-I7b | 1: `hazard_series_summaries_share_one_sync_wait` | да: тот же замок `_take(lock, deadline)` на пути сводок серий (предсказан и под B-I7, B-I7d) |
| B-I8=A-I8 | 1: `hazard_claim_pass_failure_skips_storage` | да: патч гонит ручной `purge_expired` через отметку; тест держит «ручной такт отметку не трогает» |
| B-I15 | 1: `unwire_during_a_long_pass_keeps_the_shared_deadline` | да: без `_enter()` `Journal.close` не ждёт идущий шаг уборки; тест на общий срок снятия |
| P-12 | 1: `stamp_expiry_reboot_and_manual_ticks` | да: предсказание лида «хотя бы один красный» оправдалось; допуск `min(60, interval/10)` закреплён одним тестом |
| A-I11 | 25 (27 всего): 24 в `test_document_sweeper_hazards.py`, по одному в `wiring_slice`, `real_journal`, `sweeper_thread` | да: `wire_document_sink` теперь сам заводит поток; тесты ждут «wire не заводит поток» и точные списки вызовов стока |
| C-C4 | 35 (37 всего, из них 35 ERROR): hazards 33, `real_journal` 2, `sweeper_thread` 2 | да, каскадом: поток не останавливается при `unwire`; `plant`-фикстура в teardown требует `_gone(5.0)` по всем потокам `documents-sweep-*` — один утёкший поток краснит все следующие тесты файла |
| C-C6 | 4: `wiring_slice::audit_through_real_seam`, два теста `real_journal`, `heartbeat_does_not_sweep_on_any_thread` (+ параметры) | да: без проверки типа `_sane_interval(None)` бросает; `heartbeat_does_not_sweep_on_any_thread` в конце зовёт замороженный `_sweep_documents()` и ждёт вызов `(поток, 3600.0)` — интервал по умолчанию None |
| C-C7 | 5 (23 всего): `heartbeat_does_not_sweep_on_any_thread`, `real_journal` и параметры `interval_is_sanitised…` | да: убрана ветка `purge_periodic`; все эти тесты ждут вызов `purge_periodic(interval)` |
| C-C13 | 29 (31 всего, 29 ERROR) | да, каскадом: `time.sleep` вместо `stop.wait` — стоп не прерывает ожидание, потоки живут весь период (60 с) и краснят teardown следующих тестов |
| C-C14 | 31 (33 всего, 33 в hazards) | да, каскадом: прежний поток при перезапуске не останавливается и переживает тест; `_gone` смотрит все потоки с префиксом |
| C-C15 | 1: `unwire_waits_for_a_hung_pass_of_a_replaced_thread` | да: `start_document_sweeper` не ждёт прежний поток и не пишет WARNING (тот же механизм, что C-C3 на пути `start`); тест предсказан в R3 |
| R1 | 1: `unwire_waits_for_a_hung_pass_of_a_replaced_thread` | да: без замка прохода замена потока не ждёт проход прежнего |
| R4 | 2: `restart_during_a_stuck_pass_never_sweeps_twice_at_once`, `unwire_waits_for_a_hung_pass_of_a_replaced_thread` | да: замок у каждого потока свой — общий замок процесса пропал |
| R9 | 3: `stop_while_a_pass_runs`, `unwire_waits_for_a_hung_pass_of_a_replaced_thread`, `sweeper_thread_lifecycle` | да: все три стока определяют `close(self)` без `timeout`; патч зовёт `close(timeout=…)` -> `TypeError` глотается -> `closed_at is None`; в предсказании «вероятно» двойники `close(self)` |

Итог: иного механизма нет, ни одного id с красными в несвязанном файле. Три id (C-C4, C-C13, C-C14) дают шум-каскад: один утёкший поток краснит teardown всех тестов файла.

## P-10 · пробел покрытия вне 1.5i

Патч: `PRAGMA incremental_vacuum({int(pages)})` -> `PRAGMA incremental_vacuum` в `Services/sql/adapters/sqlite.py` (возврат страниц шагом `pages` заменён на «все страницы»). Выжила: `294 passed | 719 passed | 108 passed` (Services/documents, Services/journal, Services/sql), красных нет — как предсказано. Тестов настоящего адаптера `incremental_vacuum(pages)` нет: в `Services/sql/tests` слова `incremental_vacuum` нет вовсе (`git grep -c` пусто), в `Services/documents/tests` метод есть только у двойников (`test_store_auto_vacuum.py:120`, `test_sync_wait.py:437`). Пробел покрытия; ничего не чинилось.

## Не закрыто второй порции

- По 23 лишним красным перепрогонов не было: вывод по коду патча и тексту теста; прочитаны тексты `test_heartbeat_does_not_sweep_on_any_thread` и `test_claim_pass_on_a_closed_store`, остальные — по именам тестов и патчу.
- Для каскадных id (C-C4, C-C13, C-C14) один утёкший поток краснит teardown всех следующих тестов файла: изоляция тестов друг от друга слаба. Не чинилось (вне задачи).
- После усиления `test_body_exception_is_heard_and_the_loop_goes_on` расписание от срока проверяется на 0,03 с против тика 15,6 мс; на Python 3.13+ (часы QPC) патч C-C11 красил бы и старый тест.
- Хук `subagent-stop-gate` требует `uv sync` в этом дереве: не выполнялось (правило проекта: `uv sync` в worktree подменяет CUDA-колесо torch).
