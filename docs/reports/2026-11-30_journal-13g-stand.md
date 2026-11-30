# Стенд задачи 1.3g: вход команды `origin` и отправитель `author`

Дерево `.claude/worktrees/journal`, `0242f37b7`, 2026-11-30, 14:25–14:33. Предсказания —
`docs/reviews/2026-11-30_task-1.3g-review.md`. Код не менялся, ничего не коммитилось. Окно гейта
`inspector-bottles-2b` освобождено. Каждое наблюдение — один раз.

## Итог

| № | Предсказано | Наблюдалось | Вердикт |
|---|---|---|---|
| S1 | из окна своему процессу GUI: `origin gui`, `author gui` | строки получить не удалось | **НЕ ПРОВЕРЕНО** |
| S2 | из окна чужому процессу (`process.relay`): `gui` / `gui` | строки получить не удалось | **НЕ ПРОВЕРЕНО** |
| S3 | из окна `process.command` в PM: `gui` / `gui` | отказ из окна получен, строки в журнале нет | **НЕ ПРОВЕРЕНО** |
| S4 | из `backend_ctl`: `backend_ctl` / `backend_ctl` | совпало на 4 из 4 дорог; реле — только если `origin` вложен во внутреннее сообщение | совпало с оговоркой |
| S5 | `audit`: `origin ""`, `data.mechanism` с `command:` | `origin ''`, `author ''`, `mechanism 'command:observability.sink'` | совпало |
| S6 | повторный старт чист, прежние строки читаются | чист, читаются | совпало |

## Почему S1–S3 не проверены

Окно запущено настоящим процессом `gui` (`QT_QPA_PLATFORM=offscreen`, вход пользователя `dev`), управление —
qt-mcp. В `command_refusal` на стенде появлялись только `reason_code` `unknown_command` и `key_missing`. Из окна
получены два отказа, и оба — отказы **внутри обработчика**, строки они не дали (проверено после `journal.flush`):

- вкладка Recipes → рецепт → «Загрузить» при работающей линии: `PM busy.log` —
  `Command 'topology.apply' failed: running`, окно показало `QMessageBox[Ошибка]`. Это дорога S3, строки нет.
- сам `gui` при старте окна: `Command 'observability.tail.subscribe' failed: подписка процесса на собственный хвост
  — петля`. Это дорога S1, строки нет; у `gui` в статистике журнала `accepted` по всем журналам 0, `command_untagged 0`.

Действия окна, дающего неизвестную команду или `key_missing`, на этом стенде я не нашёл: управление приборами
(Services) закрыто надписью «Активируйте рецепт, чтобы управлять», а приборов на стенде нет (`devices: []`);
приборы не добавлялись. Вкладки Processes, Services, Plugins, Pipeline открывались — новых отказов команд в
`busy.log` не дали. Обзор действий окна неполный: перебраны не все кнопки. Подмены (вызов `CommandSender` своим кодом
или `backend_ctl` под именем `gui`) не делалось.

## S4: строки `command_refusal` из `backend_ctl`

| Дорога | процесс / `op` | `reason_code` | `origin` | `author` |
|---|---|---|---|---|
| прямая, неизвестная | `inspector` / `zz13g_direct` | `unknown_command` | `backend_ctl` | `backend_ctl` |
| прямая, без ключа | `devices` / `robot_point_list` | `key_missing` | `backend_ctl` | `backend_ctl` |
| `process.command` в PM | `ProcessManager` / `zz13g_pm` | `unknown_command` | `backend_ctl` | `backend_ctl` |
| прямая в процесс окна | `gui` / `zz13g_gui` | `unknown_command` | `backend_ctl` | `backend_ctl` |
| реле, внутреннее сообщение без `origin` | `camera_0` / `zz13g_relay_default` | `unknown_command` | **`system`** | `backend_ctl` |
| реле, внутреннее сообщение с `origin="backend_ctl"` | `camera_0` / `zz13g_relay_origin` | `unknown_command` | `backend_ctl` | `backend_ctl` |

Реле я собирал сам: `system_command({"cmd": "process.relay", ...})`, внутреннее сообщение —
`build_command_message("camera_0", ..., sender="backend_ctl")`. Без `origin=` вход получается `system`. Готового
помощника реле в `backend_ctl` я не искал. `gui` по этой дороге ставит `origin` во внутреннее сообщение (по коду
`CommandSender.send_command`), на стенде это не наблюдалось.

## S5

`logger_sink_disable("inspector", "console")` из `backend_ctl` → в `main` одна строка `audit`: `process inspector`,
`origin ''`, `author ''`, `data = {action: set, key: channels.console.enabled, value: False, ttl_sec: 300.0,
ok: True, mechanism: command:observability.sink}`. `author` в предсказании не назван; он пуст.

## S6

Останов `system.shutdown`, затем запуск на тех же файлах (run3). До останова: `command_refusal` 9, `audit` 1,
`verdict` 2. После старта `journal.read {journal: command_refusal}` — `status ok`, прежние строки S4 с теми же
`origin`/`author`; `audit` читается. После второго реле и останова: `command_refusal` 13, `audit` 1, `verdict` 3.
`PRAGMA quick_check` = `ok`. В run3: ERROR 0, `Traceback` 0.

## Базы прогона (все внутри дерева `journal`)

- `data/stand_13g/run1/data/documents.db`, `journal_hot.db`, `inspection_results.db` — общие для run1–run3;
- `logs/stand_13g/run1|run2|run3/observability.db`;
- пользователи: `data/stand_13g/run1/auth/users.yaml` (временный `dev`, временный пароль только в окружении стенда).

Доказательство, что это не боевая база: `introspect.observability` называет пути хранилищ
`D:\...\.claude\worktrees\journal\data\stand_13g\run1\data\documents.db` и `journal_hot.db`. Боевую
`<main>/data/documents.db` не открывал и не менял; только `stat` до и после: размер 2342912, mtime 1793106126.

## Топология и железо

Копия `backend/topology/inspection_full.yaml` без `observability` и `display_name` плюс фундамент `base.yaml`.
Камера `camera_type: simulator`; `devices.yaml` стенда не заводился с приборами; робот, камеры, ПЧ не подключались.
Рецепт, выбранный в окне для S3 (`dualcam_synth` по позиции в списке), отклонён и не применялся.

## Логи

Просмотрено по 66 файлов на запуск: run1 655, run2 681, run3 611 строк. `Traceback` 0, `journal_not_wired` 0,
`database is locked` / `closed database` / `OperationalError` 0.

- **C-137 (зависший выход `ProcessManager`) не появился:** `spawner: ProcessManager did not stop` — 0 в трёх запусках.
- run2 и run3: `ProcessManager: Process 'gui' did not stop in 5.0s, terminating...`, итог `gui: terminated`, ответ
  останова 6.75 и 6.97 с (известный вид C-105).
- run2: 1 ERROR `RouterSendError ... delivery_failed ... command='introspect.telemetry' targets=['camera_1']` в
  14:29:56, во время обхода вкладок: окно спрашивало процесс, которого в топологии нет. С прошлым стендом
  сравнивать нечем: там окна не было. Причина не разбиралась.
- run2: `unattended.modal_closed: QMessageBox[Ошибка]` — ответ на отклонённую загрузку рецепта.
- run2, run3: `recipe_manager: рецепт (manifest) не найден: 'zz_stand_sim'` — моя временная копия топологии лежит
  вне каталога рецептов программы.
- WARNING в консоли: run2 31, run3 30; потоков WARNING не было.
- run1 — моя ошибка подготовки: не было файла пользователей, окно показало «Ошибка инициализации» и вышло; бэкенд
  остановлен штатно. Для S1–S6 run1 не использовался.

## Как запускалось

`start13.sh run1|run2|run3` → внутри `machine_gate.sh heavy inspector-bottles-2b <main>/.venv/Scripts/python.exe
<дерево>/multiprocess_prototype/run.py --autostart`, окружение: `PYTHONPATH=<дерево>`, `BACKEND_CTL=1`,
`INSPECTOR_GUI_UNATTENDED=1`, `QT_QPA_PLATFORM=offscreen`, `QT_MCP_PROBE=1`, `INSPECTOR_PRESENTATION`, пути данных и
логов в дерево, `INSPECTOR_AUTH_DEV_AUTO_LOGIN=1`. Остановлены только свои запуски командой `system.shutdown`.

## Что оставил открытым / ненадёжно

- S1, S2, S3 не проверены: то, что `origin`/`author` из настоящего окна равны `gui`, на стенде **не показано**.
  Чтобы проверить, нужно действие окна, дающее `unknown_command` или `key_missing`, либо топология с прибором-
  симулятором и активным рецептом.
- «Журнал пишет только `unknown_command` и `key_missing`» — вывод из наблюдений этого стенда, не из полного чтения
  кода.
- Отказ `topology.apply running` из окна не оставил следа в журнале: так ли задумано, не проверялось.
- Реле без `origin` во внутреннем сообщении даёт `origin system` при `author backend_ctl`; есть ли живой отправитель
  такого вида, не искал.
- Вид строк в окне (вкладка «Журналы») не проверялся. Тесты не запускались.
