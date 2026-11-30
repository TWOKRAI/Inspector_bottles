# Живой стенд на симуляторе: кандидат на первое слияние журнала

Дерево `.claude/worktrees/journal-merge1`, ветка `merge/journal-step1`, HEAD `6f4d30a84`. Дата стенда 2026-11-30,
10:27–10:34. Окно гейта `inspector-bottles-2b` (stand, 40 мин) освобождено. Код и конфиги дерева не менялись.
Настоящий робот, камеры и ПЧ не подключались: камера `camera_type: simulator`, `devices.yaml` стенда — `devices: []`.
Боевая `data/documents.db` не открывалась. Все числа — по одному прогону (разброса нет).

## Итог

| № | Что проверяли | Вердикт |
|---|---|---|
| 1 | Старт всех процессов | пройдено |
| 2 | Журналы есть, пишут, читаются | пройдено; `auth_audit` и `device_command` не наполнялись |
| 3 | Смена топологии и отказ | смена и отказ до остановки пройдены; **откат после исполненных шагов не вызван** |
| 4 | Штатный останов | записи целы; **в 1 из 2 остановов процесс PM не вышел сам за 8.5 с** |
| 5 | Повторный старт на той же базе | пройдено |

## Что насторожило

1. **Сломанный рецепт получает `success: true`, и его политика уборки удаляет записи.** Две попытки вызвать откат
   (класс процесса `storage` не существует; кадр камеры 200000x200000) вернули `success: true, rolled_back: false`.
   В первой `storage` не жил, состояние линии `not_ready`, старт отклонён. В мои рецепты был положен жёсткий паспорт
   `user_action` (`retention_sec 60`, `cap_rows 1`). Он стал действующим, и уборка удалила 19 строк `user_action`
   (6 на первом такте нового `camera_0`, 1 и 6 командой `journal.purge`; затем 5 и 1 после второго рецепта).
   Другие журналы не уменьшались. Удаление шло по паспорту, который задал я; но рецепт был негодный, а система
   приняла его как годный. Ветка не меняет `process_manager_module` (`git diff --stat 35517c7fc HEAD` по нему пуст),
   значит ответ `success` — поведение не этой ветки; удаление по новой политике — уже журнал.
2. **Защищённые процессы (`ProcessManager`, `devices`, `gui`) после смены с другим паспортом живут со старым.**
   `config_rev` у них `afde0c6825fe`, политика в файлах `1d36e7149026`, `policy_current: false`.
   `devices`: `journal.record stand_extra` → `undeclared`; `journal.purge user_action` → `status ok, removed 0`,
   при этом растёт счётчик `sweep_policy_mismatch` (1, 2, 3). То есть уборка этих процессов молча не идёт до
   перезапуска системы; снаружи это видно только по счётчику и `policy_current`. Там же `ERROR full_replace_planner:
   protected 'gui': конфиг нового рецепта отличается от живого по [config.observability_app.documents...]`.
3. **Останов run1** (позже проверено, см. «Контроль на main»: не ветка): `ProcessManager` записал `shut down successfully` в 10:33:11.701, а в 10:33:19.792 лаунчер написал
   `spawner: ProcessManager did not stop in 8.5s, terminating...`. В run2 этого нет. Причина не разбиралась, контроля
   на `main` не было. Похоже на C-82, но в C-82 записано `did not stop in` 0 — координатору решить, это он или новое.
4. **Строка есть в файле, а чтение отвечает пусто без ошибки.** После возврата на рецепт без `stand_extra` в
   `journal_hot.db` лежит 1 строка `stand_extra`, а `journal.read {journal: stand_extra}` даёт `status ok, error null,
   records []`. Причина не проверялась.

## 1. Старт

Топология: копия `backend/topology/inspection_full.yaml` (без изменений содержимого) плюс фундамент `base.yaml`;
`run.py --headless --autostart`, `BACKEND_CTL=1`.

- 8 процессов: `ProcessManager`, `camera_0`, `devices`, `gui`, `inspector`, `processor`, `renderer`, `storage`;
  все `running`, `alive`, `restart_count 0`; линия `running`, причин нет.
- Статистика журнала у 8 из 8: `config_rev` = ревизия политики обоих файлов = `afde0c6825fe`, `policy_current: true`,
  ошибок хранилищ нет.
- Запрос списка процессов в первые секунды run1 вернул только `ProcessManager`; повтор — 8.

### Логи

Просмотрено: run1 — 66 файлов, 1839 строк; run2 — 66 файлов, 623 строки (все `*.log` и вывод консоли).

| | run1 (смены, отказы, мои поломки) | run2 (чистый) |
|---|---|---|
| ERROR в консоли | 7 | 0 |
| WARNING в консоли | 121 | 31 |
| строк в `errors.log` | 149 | 0 |
| `Traceback` | 12 | 0 |
| WARNING на ответ команды с отказом (`busy.log`) | 24 | 9 |
| `journal_not_wired` | 0 | 0 |

- 7 ERROR run1 все после моих действий: `protected 'gui'` 4, `SharedMemory create failed` 2 (кадр 200000x200000),
  `BlueprintInvalid` 1 (негодный провод). `errors.log`: `_ArrayMemoryError` 10, `protected_conflicts` 4, провод 1.
  `Traceback`: 10 памяти, 1 провод, 1 `ModuleNotFoundError` (мой несуществующий класс).
- Типы WARNING run2: «приёмники не приняли ни одной записи за прогон» (`error_inspector` 9, `logger_inspector` 7,
  прочие 2), `heartbeat: частота метрик ограничена тиком` 7, `journal.read ... order` 4 (ошибка моего клиента),
  автостарт 1, «чужие деревья логов» 1.
- Отказы команд run1 (24): `journal.read` 12 (мой `order: "desc"` строкой вместо списка), `journal.record undeclared` 5,
  неизвестная команда 3, `introspect.capabilities` 1, `topology.apply running` 1, `topology.apply` негодный провод 1,
  `system.run.start not_ready` 1.
- Отказы команд run2 (9): `journal.read order` 4, `introspect.capabilities` 4 (мой цикл ожидания старта),
  неизвестная команда 1. `robot_point_list` → `success: false, key_missing` в этот список не попал.
- `journal_not_wired`: ни одной строки. Но все 8 процессов имеют журнал, поэтому случай ревью A3 (процессы без журнала)
  здесь не воспроизводим. Опрос `backend_ctl` (плоскость `journal`) включался на 75 с и вернул 0 событий при отсутствии
  новых записей — что он реально опрашивал, не доказано.

## 2. Журналы

Два файла: `main` = `data/documents.db` (`verdict`, `audit`, `auth_audit`), `hot` = `data/journal_hot.db`
(`device_command`, `user_action`, `command_refusal`). Пути относительны временному cwd стенда.

| момент | main | hot |
|---|---|---|
| после старта | 1 (`verdict` 1) | 0 |
| после действий | 7 (`audit` 6, `verdict` 1) | 6 (`command_refusal` 1, `user_action` 5) |

Действия: `journal.record user_action` в 5 процессов (все `ok`), `robot_point_list {}` на `devices`
(`key_missing`), неизвестная команда, `journal.purge`, `journal.flush` (lost 0, pending 0 у 8 из 8).
`journal.read` через `inspector`: `verdict` — «отбраковка #1: дефектов 1»; `audit` — 3 записи на странице;
`command_refusal` — `devices / robot_point_list / key_missing / backend_ctl`; `user_action` — 3 записи.
Неизвестная команда строки в `command_refusal` не дала.

## 3. Смена топологии

Рецепта симулятора с разделом `observability.documents` в репозитории нет. Я сделал свои в папке стенда:
B = `inspection_basic` + `user_action.retention_sec 15552000` и новый журнал `stand_extra`.

| шаг | ответ | main | hot | пропало прежних `pos` |
|---|---|---|---|---|
| до B (линия `ready`) | — | 7 | 6 | 0 |
| apply B (2.5 с, 15 команд) | `success true` | 26 | 6 | 0 |
| записи после B | `camera_0`: `ok` | 32 | 9 | 0 |
| apply на `running` | `error running` | — | — | — |
| apply, негодный провод | `success false, rolled_back true`, «приёмник ... не найден», `results []` | 33 | 9 | 0 |
| apply, нет класса `storage` | `success true`, `storage` мёртв | 54 | 3 | 6 (`user_action`) |
| apply A, затем кадр 200000x200000 | `success true` | 123 | 5 | 5 (`user_action`) |

- После отказа по проводу политика в файлах осталась от B (`1d36e7149026`): отклонённый рецепт её не сменил.
- Новый журнал `stand_extra` виден в пересозданных `camera_0`, `processor`, `renderer`.
- `rolled_back: true` при негодном проводе — отказ **до** остановки процессов; ничего не восстанавливалось.

## 4. Останов

- run1: 80 записей `user_action` пачкой (`inspector` 50, `devices` 20, `gui` 10), сразу `system.shutdown` без `flush`.
  Все 80 найдены в файле, `audit` +80. Было main 129 / hot 6, стало 209 / 86, прежние строки на месте.
- Ответ драйвера: run1 1.23 с, run2 1.27 с до закрытия сокета; у 7 из 7 детей `exited` (и у `gui`), `unconfirmed []`.
  Полный выход дерева: см. пункт 3 «Что насторожило» (run1 — принудительное снятие PM через 8.5 с).
- В 66 файлах и консоли каждого запуска: `unwire`, `database is locked`, `closed database`, `OperationalError`,
  `ProgrammingError` — 0 совпадений.
- `PRAGMA quick_check` = `ok` для обоих файлов после обоих остановов.
- Счётчики `lost_sink`, `dropped_queue` в последнем снимке статистики перед остановом run1 — 0 у всех (снимок сделан
  до пачки). После выхода процессов счётчиков не получить; потери пачки проверены по строкам файла.

## 5. Повторный старт

- 8 процессов, линия `running`; ERROR 0, `errors.log` пуст.
- `config_rev` и политика `afde0c6825fe`, `policy_current true` у 8 из 8; счётчики ошибок нулевые.
- После старта main 210 (209 + новый вердикт), hot 86; прежние строки на месте.
- После действий и останова: main 216 (`audit` 213, `verdict` 3), hot 92 (`command_refusal` 4, `stand_extra` 1,
  `user_action` 87); `quick_check ok`.

## Как запускалось

Скрипты — `data/stand_merge1/scripts/` (вне git). Базы — `data/stand_merge1/run1/data/`, ответы команд и снимки строк —
`data/stand_merge1/out/`, логи — `logs/stand_merge1/`. Ничего не удалялось.

```bash
cd d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal-merge1
M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles
bash $M/scripts/machine_gate.sh request inspector-bottles-2b stand 40 "journal candidate stand"
PYTHONUTF8=1 $M/.venv/Scripts/python.exe data/stand_merge1/scripts/mk.py      # рецепты и манифест стенда
bash data/stand_merge1/scripts/start.sh run1     # внутри: machine_gate.sh heavy ... run.py --headless --autostart
export PYTHONUTF8=1 PYTHONPATH="$PWD"; P=$M/.venv/Scripts/python.exe; S=data/stand_merge1/scripts
$P $S/probe.py procs | stats <метка> | counts <метка> | act <метка> | apply <рецепт> | run start|stop | feed 75
$P $S/burst.py burst1                            # пачка и system.shutdown
bash data/stand_merge1/scripts/start.sh run2     # затем probe.py ... shutdown
bash $M/scripts/machine_gate.sh release inspector-bottles-2b
```

Скрипты писались и запускались из scratchpad, в дерево скопированы после прогона; `start.sh` и пути внутри них
рассчитаны на запуск из корня дерева. Клиентские скрипты шли без гейта, оба запуска приложения — через `heavy`.
Остановлены только свои запуски, оба командой `system.shutdown` (в run1 PM дополнительно снял сам лаунчер).
Порт 8765 после стенда свободен.

## What I left open / unreliable

- Откат после исполненных шагов смены (`rolled_back` с непустыми `results`) **не вызван и не проверен**; значит, не
  проверены возврат прежней политики и сохранность строк именно в этом пути.
- Переходная политика `widen_policy` во время смены напрямую не наблюдалась: видел только состояние до и после.
- Удаление по сроку и периодический такт `purge_interval_sec 3600` не наступали; удаления наблюдались только по
  `cap_rows`.
- `auth_audit`, `device_command`, `user_action` из GUI, окно программы — не проверялись (запуск `--headless`).
- Рецепты B и «негодные» — мои, не из репозитория; кадр 200000x200000 — искусственная поломка.
- ERROR `protected 'gui'` по путям логов (`managers.logger.log_directory`) появляется и при смене на тот же рецепт A:
  вероятно, из-за моего `INSPECTOR_LOG_DIR`; без проверки.
- Принудительное снятие PM: одно наблюдение из двух, причина неизвестна, контроля на `main` нет.
- Ревизии политики сравнивались у запуска `run.py`; запуск с окном не проверялся.
- Все числа — один прогон. Тесты не запускались. Ничего не коммитилось и не отправлялось.

## Контроль на main

Вопрос: принесла ли ветка зависший останов `ProcessManager` (пункт 3 «Что насторожило»).

**Вывод: не ветка.** `main` без журнала зависает так же: 6 из 6 против 6 из 6, стек `ProcessManager` один и тот же.

Стороны: A = дерево `journal-ctl-main` (`35517c7fc`, `main`), B = `journal-merge1` (`3a62bbb12`). Чередование
A1, B1, ... A6, B6, перед ними один пробный цикл на A (A00). Каждый цикл — свежий headless-бэкенд на симуляторе,
свои пустые базы, логи и данные внутри своего дерева. Окно гейта `inspector-bottles-2b` освобождено, порт 8765 свободен.

### Сценарий (одинаковый, 13 из 13 циклов дали одну и ту же цепочку ответов)

8 процессов `running` → отказ `robot_point_list`, неизвестная команда, `introspect.observability` всем → stop →
apply B → start → apply A на `running` (отказ `running`) → stop → apply негодный провод (отказ) → apply «нет класса
`storage`» (`success true`) → start (отказ `not_ready`) → apply A → start → stop → apply «кадр 200000x200000»
(`success true`) → start → `system.shutdown`.

Выкинуто на обеих сторонах (на `main` этого нет): все команды `journal.*` (`record`, `purge`, `flush`, `read`), в том
числе пачка из 80 записей перед остановом, и опрос плоскости `journal` 75 с. Разделы `observability.documents` в
рецептах оставлены: `main` принял те же файлы с теми же ответами.

### Результат (секунды от отправки `system.shutdown`)

| | A (`main`), 6 остановов | B (ветка), 6 остановов |
|---|---|---|
| `did not stop in 8.5s, terminating` | 6 из 6 | 6 из 6 |
| выход `ProcessManager`: мин / медиана / макс | 9.28 / 9.50 / 9.71 | 9.18 / 9.46 / 9.59 |
| выход всего дерева (лаунчер): мин / медиана / макс | 9.83 / 10.03 / 10.33 | 9.87 / 9.98 / 10.30 |
| 7 детей вышли все к (разброс по циклам) | 0.99–1.69 | 0.86–1.65 |
| последним вышел | `ProcessManager`, 6 из 6 | `ProcessManager`, 6 из 6 |
| код выхода `ProcessManager` / лаунчера | 65536 (снят) / 0 | 65536 (снят) / 0 |

Пробный A00: тоже зависание (PM 9.28 с, дерево 10.19 с).

| цикл | A1 | B1 | A2 | B2 | A3 | B3 | A4 | B4 | A5 | B5 | A6 | B6 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| PM, с | 9.62 | 9.18 | 9.71 | 9.57 | 9.45 | 9.44 | 9.32 | 9.36 | 9.56 | 9.59 | 9.28 | 9.47 |
| дерево, с | 10.08 | 9.87 | 10.33 | 10.30 | 9.98 | 9.94 | 9.91 | 9.96 | 10.10 | 10.09 | 9.83 | 9.99 |

### На чём стоит PM

Стеки всех потоков сняты через 4 с после сигнала останова. После замены путей дерева стек PM во всех 12 циклах один:

- главный поток: `multiprocessing/process.py:317 _bootstrap` → `util._exit_function` → `queues.py:219 _finalize_join`
  → `threading.join`;
- второй поток: `queues.py:266 _feed` → `connection.py:200 send_bytes` → `connection.py:293 _send_bytes`.

То есть свой код PM уже отработал, а при выходе интерпретатор ждёт фоновый поток очереди `multiprocessing`, который
не может дописать данные в канал. Какая это очередь и кто должен был её читать, **не установлено**.

Последние строки логов (A1 / B1): все 7 детей закончили `logger_<имя> shutting down` в 10:43:19.57–19.73 /
10:44:58.97–59.07; `ProcessManager` — в 10:43:20.159 / 10:44:59.416; снят лаунчером в 10:43:28.583 / 10:45:07.586.

### Как мерили

`bash $M/scripts/machine_gate.sh heavy inspector-bottles-2b bash <scripts>/series.sh A1 B1 ... A6 B6`.
Скрипты и сырые итоги (`ctl_results.jsonl`) — `journal-merge1/data/stand_ctl/scripts/`; логи и стеки —
`<дерево>/logs/stand_ctl/c<N>/` (`diag/<pid>.txt`), базы — `<дерево>/data/stand_ctl/c<N>/`. Время выхода каждого
процесса — по дескриптору его PID из `supervision.status` (только процессы своего стенда), опрос раз в 20 мс.
Стеки снимал `sitecustomize.py` из scratchpad, добавленный в `PYTHONPATH` стенда (фоновый поток и
`faulthandler.dump_traceback_later(4)`); код деревьев не менялся. Зависание видно и без него: run1 основного стенда.

### What I left open / unreliable (контроль)

- Условие появления не выделено. Единственный чистый выход — run2 основного стенда (ветка, без смен топологии);
  такого же контроля на `main` и серии без смен не было.
- Сценарий короче run1 и без записей `journal.*`: не проверено, добавляет ли пачка журнала на ветке что-то к этому
  зависанию (при остановке по этому сценарию разницы сторон нет).
- Сломанные рецепты (нет класса, кадр 200000x200000) входят в цепочку; какая из смен приводит к зависанию, не делилось.
- Связь с C-82 не проверялась: там `did not stop in` 0, здесь строка есть в 13 из 13 циклов.
