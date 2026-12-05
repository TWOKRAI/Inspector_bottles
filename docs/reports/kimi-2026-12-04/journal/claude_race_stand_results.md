# Стенд 1.5m-race: останов `robot_io` на живом процессе (2026-12-06)

Дерево `.claude/worktrees/race-stand`, detached `618f795e3`. Production-код не менялся, коммитов нет.
Предсказания: `docs/reports/kimi-2026-12-04/journal/claude_race_stand_predictions.md`.
Все пути ниже — от `C:/Users/INNOTECH/AppData/Local/Temp/claude/s/486030112479/scratchpad/race_stand/`.

## Итог

T1 PASS, T2 FAIL, T3 PASS, T4 PASS, T5 PASS. Два зачётных независимых прогона: `runB`, `runC`.

## Как поставлен стенд

- `multiprocess_prototype/run.py <временный рецепт> --autostart` (настоящий запуск, ProcessManager, боевой
  `backend/config/system.yaml`), без GUI. Процессы: `source`, `layout`, `devices`. Железа и сетевых адресов в
  рецепте нет; backend_ctl — `127.0.0.1:8765`.
- `layout`: настоящий `RobotIoPlugin`. `source`: заменитель, по команде выдаёт 12 заданий (`char='С'`, `slot=1..12`).
  `devices`: заменитель хаба, отвечает на `robot_enqueue_job` через 3 с (таймаут запроса `robot_io` — 1,0 с).
- База прототипа (`backend/topology/base.yaml`) сама содержит `devices` с настоящим `DeviceHubPlugin`, и она
  побеждает рецепт (`[launch] процесс 'devices' уже есть в фундаменте — дубль из pipeline пропущен`). Поэтому
  заменитель хаба подключён временным манифестом (`INSPECTOR_MANIFEST`) с временной базой.
- Временные файлы удалены из дерева; копии — `stand_sources/`. Сценарий — `drive.py`, разбор — `files.py` →
  `files.out`.

## Состояние перед остановом (замер)

| Прогон | выдано | через с после выдачи | `queue_len` | `jobs_forwarded` | `jobs_dropped` | в отправке (12 − сумма) | команда останова |
|---|---|---|---|---|---|---|---|
| runB | 12 | 0,596 | 11 | 0 | 0 | 1 | 00:47:12.182 |
| runC | 12 | 0,605 | 11 | 0 | 0 | 1 | 00:48:21.879 |

«В отправке» выведено из счётов регистров: приватное поле `_in_flight` наружу не отдаётся.

## T1–T5

| # | Ждали | Получили (runB; runC) | Итог |
|---|---|---|---|
| T1 | ровно одна запись `robot_io.forward.cancelled`: число и подписи | по одному инциденту в каждом прогоне: в `observability.db` 1 запись (`kind=error`), в `errors.log` 1 строка (`:5`), её отражение `[health]` в `layout/system.log:7` и `stdout.out:15`. Текст в обоих: `RobotIoPlugin: отменено при останове заданий: 8: буква 'С', ячейка 5; буква 'С', ячейка 6; буква 'С', ячейка 7; буква 'С', ячейка 8; буква 'С', ячейка 9 и ещё 3` | **PASS** |
| T2 | ровно одна `robot_io.forward.in_flight_at_stop`, «исход неизвестен» | **0 записей** в обоих прогонах (БД, все `*.log`, stdout). Задание, бывшее в отправке на момент команды, и следующие три записаны как `robot_io.forward.refused: hub отказ (буква 'С', ячейка 1..4): timeout` | **FAIL** |
| T3 | INFO о shutdown: `dropped` ≥ снятых, `remaining_in_deque` = числу из T1 | `RobotIoPlugin v2: shutdown (forwarded=0, dropped=12, remaining_in_deque=8)` в обоих (`layout/messages.log:41`) | **PASS** |
| T4 | штатный останов, процессы вышли сами; нет `AttributeError`/`NoneType`/трейсбека | `accepted: true, mode: graceful, pm_gone: true, outcomes: devices/layout/source = exited, unconfirmed: [], timed_out: false`; `stop summary: released=0, buffered_dropped=0, children=3`. `AttributeError`, `NoneType`, `Traceback`: 0 в `*.log`, stdout и БД | **PASS** |
| T5 | принятые = `jobs_forwarded` + `jobs_dropped` + ≤ 1 | 12 = 0 + 12 + 0; ячейки 1–4 названы отказами, 5–12 — сводной записью (5 поимённо, 3 числом); `after_stop` — 0 записей | **PASS** |

## Почему нет записи T2

Секунды от команды останова (runB / runC):

| Событие | runB | runC |
|---|---|---|
| `System shutdown requested via command` | +0,011 | +0,010 |
| `refused` ячейки 1, 2, 3 | +0,414; +1,425; +2,440 | +0,411; +1,426; +2,439 |
| `pre_stop: шаг 'devices.robot_park_all' — ошибка ответа` | +2,434 | +2,428 |
| `layout: Stop signal received` | +2,964 | +3,020 |
| `refused` ячейки 4 | +3,453 | +3,453 |
| `layout: All workers stopped` | +3,454 | +3,454 |
| `RobotIoPlugin v2: shutdown (…)` | +3,457 | +3,455 |

- Пока идёт `pre_stop`, `layout` ещё работает: форвардер берёт новые задания.
- `shutdown` плагина вызывается после строки `All workers stopped`. Запрос по ячейке 4 вернулся за 1 мс до неё.
  Вывод из этих времён: остановка воркеров дождалась текущего запроса, и к `shutdown` в отправке ничего не было.
- Срок ожидания воркера в коде не читался и не измерялся. Случай, где запрос переживает остановку воркеров и запись
  `in_flight_at_stop` появляется на живом процессе, не воспроизведён. Слепой тест S7 зовёт `shutdown` при висящем
  `request` напрямую — этот порядок стенд не получил.
- Ни одно задание при этом не потеряно молча (T5).

## Длительность останова

`system_shutdown elapsed_s`: runB 6,25 с; runC 6,172 с. Из них около 2,4 с — шаг `pre_stop` с `robot_park_all`
(заменитель хаба эту команду не знает, это артефакт стенда).

## Выписки

`runB/logs/errors.log:5`
`#53 2026-12-06 00:47:15,636 [ERROR] layout: robot_io.forward.cancelled: RobotIoPlugin: отменено при останове заданий: 8: буква 'С', ячейка 5; … ячейка 9 и ещё 3`

`runC/logs/errors.log:5`
`#54 2026-12-06 00:48:25,333 [ERROR] layout: robot_io.forward.cancelled: RobotIoPlugin: отменено при останове заданий: 8: буква 'С', ячейка 5; … ячейка 9 и ещё 3`

`runB/logs/layout/messages.log:41`
`#56 2026-12-06 00:47:15,639 [INFO] [layout] robot_io: RobotIoPlugin v2: shutdown (forwarded=0, dropped=12, remaining_in_deque=8)`

## Незачётные прогоны

- `run1`: в рецепте был `gui` (`HeadlessGuiProcess`). Он упал (`crashed — exitcode=1`) после
  `StartupBlockingDialog[Ошибка инициализации]`, линия ушла в `fault`, задания не пошли. Причина диалога не
  разбиралась.
- `runA`: без `gui`, но `devices` — настоящий `DeviceHubPlugin` из базы: 12 заданий отклонены сразу
  (`Устройство 'robot_main' не найдено`), очередь не накопилась. `shutdown (forwarded=0, dropped=12, remaining_in_deque=0)`.

## Что осталось открытым / ненадёжно

- T2 на живом процессе не получен; ветка `in_flight_at_stop` стендом не проверена.
- Задания с `hub отказ … timeout` считаются в `jobs_dropped`, хотя заменитель хаба получил 3 запроса и на 2 успел
  ответить `ok` (с опозданием). По смыслу исход таких заданий неизвестен. Это поведение до задачи, стенд его лишь показал.
- Записи останова есть в `observability.db`, `errors.log`, `system.log`, stdout. В базах журнала
  (`data/documents.db`, `data/journal_hot.db`, копии в `journal_dbs/`) строк `robot_io.forward` — 0.
- Независимого счётчика на входе `process()` нет: плагин-счётчик в `layout` (первый из двух плагинов процесса) в
  `run1` и `runA` не загрузился без сообщения об ошибке (`PluginOrchestrator[layout]: 1 плагин(ов)`,
  `No handler for key 'stand_count'`), после чего убран. Причина не разбиралась; это стоит проверить отдельно.
  «Принято 12» опирается на 12 строк выдачи источника и на то, что все 12 ячеек названы в записях `layout`.
- После `breaker open` health процесса `layout` переходит в `degraded` на пятой записи подряд (четыре `refused` и
  `cancelled`), `layout/system.log:6`.
- Настоящее железо и `robot_draw` не проверялись. Два прогона с одной конфигурацией.

## Всё остановлено

- Деревья PID runA, runB, runC и run1: по 6 из 6 процессов нет (`*/tree.txt`, `*/gone.txt`; для run1 проверено
  выводом, без файла). Фоновые команды запуска завершились с кодом 0. Принудительных остановок не было.
- Порты 5021, 8091, 8092, 8765, 8766, 9142: `LISTEN` нет.
- Окно гейта освобождено. В дереве `git status --short` пуст, HEAD `618f795e3`; временные файлы и созданный стендом
  `multiprocess_prototype/app.state.yaml` удалены. Остались git-игнорируемые `data/documents.db` и
  `data/journal_hot.db`, созданные стендом.

## Разбор лида (2026-12-06)

- T2 FAIL — ошибка предсказания лида, не кода: в обычном останове процесс сначала ждёт воркер
  (`process_lifecycle._WorkersStop`), потом зовёт `shutdown` плагина. Запрос длится не больше 1 с и успевает вернуться.
  Ветка `in_flight_at_stop` остаётся страховкой на случай воркера, не уложившегося в срок; держится тестом S7.
- Отправка заданий во время `pre_stop` и таймаут, посчитанный потерей, — поведение до ветки; строки реестра в
  `final.md`.
