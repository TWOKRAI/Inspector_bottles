# Живой запуск задач 1.5k и 2.1a

Дерево `.claude/worktrees/journal-t21`, ветка `feat/journal-selector`, `bfaa2d558`, 2026-12-01, 14:39–14:55.
Предсказания — `docs/reports/2026-11-30_journal-15k_stand-predictions.md` (P1–P11). Один запуск, каждое наблюдение —
один раз. Код, конфиги и тесты в дереве не менялись. Камера — симулятор; робот, камеры, ПЧ не подключались; приборов в
файле стенда нет (`devices: []`). Окно гейта `inspector-bottles-ab` не освобождалось и не продлевалось.

## Итог

| № | Предсказано | Наблюдалось | Вердикт |
|---|---|---|---|
| P1 | у каждого процесса `declared true`, три счётчика 0, `bad_field_values` не растёт | 8 из 8 процессов в 14:40:56 и в 14:54:08: `declared True`, `undeclared_rejected 0`, `group_rule_bad 0`, `command_route_bad 0`, `bad_field_values 0` | совпало |
| P2 | одна строка `stand_no_such_command` в `command_unknown`, в `command_refusal` нет | `command_unknown` pos=2: `process processor`, `unknown_command`, `grp ''`, `origin`/`author` `backend_ctl`; в `command_refusal` такого `op` нет. Ответ: `No handler for key 'stand_no_such_command'` | совпало |
| P3 | `robot_point_list` → `command_refusal`, `key_missing`, `devices`; в `command_unknown` нет | `command_refusal` pos=3: `process devices`, `key_missing`, `grp 'devices'`, `backend_ctl`/`backend_ctl`; в `command_unknown` такого `op` нет | совпало |
| P4 | раздел есть, строка P2 видна, колонки «Группа» и «Автор»; в «Отказах команд» ячейка «Приборы» | в дереве: «Логи», «Ошибки», «Статистика», «Команды приборов», «Отказы команд», «Неизвестные команды»; после «Обновить» строка `STAND_NO_…` (`processor`, 14:41:06); колонки «Время, Процесс, Операция, Откуда пришла, Автор, Повторов, Группа», ячейка группы пустая; в «Отказах команд» ячейка группы строки P3 — «Приборы» | совпало |
| P5 | до P2–P3 только `introspect.capabilities`, не больше 5 строк с `backend_ctl`; `get_all_devices` 0 или единицы | только `introspect.capabilities` (`ProcessManager`, `backend_ctl`/`backend_ctl`): в 14:40:56 в базе 1 строка (`repeats 1`); после останова добавилась вторая (pos=5, `repeats 6`, `ts` 14:39:48). Итого 2 строки. `get_all_devices` — 0, других имён нет | совпало, с оговоркой ниже |
| P6 | действие из окна даёт строку `origin gui`, `author gui` | действия окна, дающего строку журнала, не найдено | **НЕ ПРОВЕРЕНО** |
| P7 | боевая `data/documents.db` не изменилась | размер 2342912, mtime 1793106126 до и после; файл не открывался | совпало |
| P8 | все свои процессы завершены; `Traceback` 0, `database is locked` 0 | `system.shutdown` за 6.93 с, `pm_gone True`, `unconfirmed []`; 6 процессов `exited`, `gui` — `terminated` (не остановился за 5.0 с); `Traceback` 0, `database is locked` 0 | совпало; `gui` завершён принудительно |
| P9 | «Все группы» первым, группы с отступом у `system.*`; «Приборы» → строка `robot_point_list`, ячейка «Приборы», других нет | список: «Все группы», «Приборы», «Система», «  Настройка», «  Журнал», «  Маршруты»; при «Приборы» одна строка с группой «Приборы»; после добавления в базу строки без группы и «Обновить» — по-прежнему одна | совпало |
| P10 | «Все группы» → все строки раздела | 2 строки (`robot_program_list` 14:47:56, `robot_point_list` 14:41:07); в базе `command_refusal` — 2 | совпало |
| P11 | список над таблицей, подписи читаются, «Обновить» и «Дальше» на месте | список над таблицей, подписи списка читаются; «Обновить» и «Дальше» (неактивна) на месте | совпало; обрезанный текст — ниже |

## Что сделано сверх предсказаний

Для P9/P10 отправлена одна лишняя команда: `send_command devices robot_program_list {}` из `backend_ctl` (14:47:56,
отказ `key_missing`, обработчик не вызван). Она дала в `command_refusal` строку с `grp ''` (pos=4). Без неё в разделе
была одна строка, и «строк других групп нет» ничего не значило бы. Проверено на строке **без группы**; строки с другой
названной группой в `command_refusal` на стенде не было.

## P5: оговорка

- Строка с `repeats 6` в 14:40:56 в базе ещё не лежала (`command_unknown` 1) и в 14:54:06 тоже (2 строки, вторая —
  P2). Она появилась после останова с `ts` 14:39:48. Окно в 14:41 показывало в разделе 2 строки: `introspect.capabilities`
  и `stand_no_such_command`.
- Кто слал `introspect.capabilities`, не разделено: мой опрос готовности звал `BackendDriver.capabilities()` раз в
  секунду до 14:39:49, а строки несут `backend_ctl`.

## P6: что перепробовано (около 2 минут)

- «Наблюдаемость»: разделы журналов, «Обновить», выбор группы — только чтение, строк не добавили.
- «Services» → «Робот Delta»: щелчок по «+ Добавить устройство» ничего не открыл; справа «Активируйте рецепт, чтобы
  управлять устройствами».
- Переход по вкладкам «Processes», «Plugins», «Pipeline», «Displays», «Recipes»: в 14:54:08 в журналах только строки
  `backend_ctl`; `device_command`, `audit`, `user_action`, `auth_audit` пусты.
- «Recipes»: «Активен: —»; в списке рецепты репозитория (среди них `hikvision_*`, `letter_robot_*`), а не только
  временный. Ничего не нажимал: загрузка настоящего рецепта запрещена условиями прогона.
- `git grep get_all_devices` по коду без тестов и `.md`/`.json`: только правило в `system.yaml:116`, отправителя нет.
- Не нажимались: «ОСТАНОВИТЬ», «Войти», кнопки внутри вкладок «Processes», «Plugins», «Pipeline», «Displays»,
  «Settings».

Подмены отправителя не делалось.

## Как запускалось

`machine_gate.sh heavy inspector-bottles-ab <main>/.venv/Scripts/python.exe <дерево>/multiprocess_prototype/run.py
--autostart`, фоном; код выхода 0. Окружение как в стенде 1.3g: `PYTHONPATH=<дерево>`, `BACKEND_CTL=1`,
`INSPECTOR_GUI_UNATTENDED=1`, `QT_QPA_PLATFORM=offscreen`, `QT_MCP_PROBE=1` (порт 9142), временные манифест, данные,
логи и `users.yaml` (копия временного пользователя `dev` стенда 1.3g), `INSPECTOR_AUTH_DEV_AUTO_LOGIN=1` (в логе `gui`:
`auth.auto_login: dev`). Топология — копия `inspection_full.yaml` без `observability` и `display_name` плюс `base.yaml`
(`camera_type: simulator`). Перед стартом порты 8765, 8766 свободны. Процессы: `ProcessManager`, `camera_0`, `devices`,
`gui`, `inspector`, `processor`, `renderer`, `storage`.

## Пути и логи

Хранилища по `introspect.observability` (внутри дерева `journal-t21`):

- `main`: `D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\journal-t21\data\stand_15k\run1\data\documents.db`
- `hot`: `...\data\stand_15k\run1\data\journal_hot.db`

Логи: `logs/stand_15k/run1/` и `logs/stand_15k/run1.console.txt`. После останова: `verdict` 1, `command_refusal` 2,
`command_unknown` 3 (две до P2–P3 и строка P2), `PRAGMA quick_check` обеих баз `ok`. Временные базы не удалялись.

| Счётчик (66 файлов, 845 строк; `observability.db` текстом не читалась) | Значение |
|---|---|
| `Traceback` | 0 |
| `database is locked` / `closed database` / `OperationalError` | 0 |
| строки с `ERROR` или `CRITICAL` | 0 |
| `journal_not_wired` | 0 |
| `ProcessManager did not stop` | 0 |
| `Process 'gui' did not stop in 5.0s` | 1 событие (2 строки: консоль и `system.log`) |
| строки `WARNING` в консоли | 32 |

Снимки и ответы (каталог
`C:\Users\INNOTECH\AppData\Local\Temp\claude\65f734dde6ea3dc7\b0015e76-1f65-4276-b7e5-f2a2c350acd8\scratchpad\stand15k`):
`p11_refusal_all_groups.png` (P11), `p9_group_list.png`, `p9_refusal_pribory_group_cell.png`,
`p9_pribory_two_rows_in_db.png`, `p4_unknown_section.png`, `p6_recipes_tab.png`, `obs_t60.json`, `obs_end.json`.

## Что оставил открытым / ненадёжно

- **P6 (S1–S3 стенда 1.3g) снова не проверен**: `origin gui` / `author gui` из настоящего окна на стенде не показаны.
  Этот пункт поправка 94 называет обязательным перед слиянием ступени 2.
- C-139 не проверялся: это прогон тестов, не стенд. Тесты не запускались.
- Строка свёрнутых повторов (`repeats 6`) стала видна в базе только после останова. Срок свёртки и задумано ли так —
  не разбиралось.
- Обрезанный текст в окне 1024x768 (offscreen): заголовок «Откуда пришла», значения «Операция» и «Процесс», пункт
  дерева «Неизвестные команды»; колонка «Группа» видна только после горизонтальной прокрутки. Было ли так до 2.1a, не
  сравнивалось.
- Кнопка в шапке окна показывала «Войти», хотя в логе `auth.auto_login: dev`. Причина не разбиралась.
- `gui` завершён принудительно через 5.0 с; стенд 1.3g называет это известным видом C-105, здесь причина не проверялась.
- Окно проверено на платформе `offscreen`, управление через qt-mcp (клики и клавиши), не рукой.
- Выбор группы проверен только в разделе «Отказы команд» и только для «Приборы» и «Все группы».
