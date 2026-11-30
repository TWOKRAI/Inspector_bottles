# Живой стенд 1.5f и 2.1: результаты

Дерево `.claude/worktrees/journal-stand`, HEAD `798a0d579` (detached). Ожидания — `2026-11-29_stand-15f-21-predictions.md`,
файл не менялся. Код и конфиги дерева не менялись. Окно гейта: `inspector-bottles-89`, heavy, освобождено после прогона.

## Таблица

| № | Ожидалось | Наблюдено | Совпало |
|---|---|---|---|
| F1 | процессы подняты, трейсбеков журнала нет | 8 процессов (`ProcessManager` и 7 дочерних), состояние линии `running`. `Traceback` в логах и выводе обоих запусков: 0 (первый запуск: 66 файлов логов). Строк `ERROR`/`CRITICAL`: 0. Единственные WARNING журнала — две строки миграции `auto_vacuum` пустых баз | да |
| F2 | `policy_rev` непуста, `policy_current` true, `age` не null, \|`age_lag_sec`\| < 5 | 8 из 8, `main` и `hot`: `policy_rev` = `config_rev` = `afde0c6825fe`, `policy_current` true, `age` число, `age_lag_sec` 0.0…0.019 | да |
| F3 | `clock_uncounted` = 0, `sweep_policy_mismatch` = 0 | 0 и 0 у 8 из 8 (три чтения: после старта, после уборки командой, после перезапуска). `sweep_without_policy` 0, `storage_errors` пусты. Такт уборки шёл: у всех есть `last_sweep_ts` и `age` | да |
| F4 | удалено 0, число записей не изменилось | `journal.purge`: 6 журналов × 8 процессов, 48 ответов из 48 с `removed`, сумма 0. Все прежние `pos` на месте (потеряно 0). `verdict` 3→3, `command_refusal` 1→1, `user_action` 3→3. **`audit` 3→51**: +48, по числу команд уборки (каждая пишет аудит) | удалено 0 — да; «число не изменилось» — **нет для `audit`** |
| F5 | не меньше одной точки в каждом файле; `age` не убывает по `pos` | После первого запуска по 8 точек в `documents.db` и `journal_hot.db`, `age` не убывает по `pos` | да, с оговоркой (ниже) |
| F6 | записи на месте, удалено 0, `age` не меньше прежнего, F2 держится | Перезапуск на тех же файлах: потеряно 0 (`audit` 51, `verdict` 3→4 — новый вердикт, `command_refusal` 1, `user_action` 3). Уборка: 48 из 48, сумма 0; `audit` 51→99 (снова +48). Верх `age`: `main` 1795979069.898 → 1795979321.508 (+251.61 с), `hot` 1795979069.928 → 1795979321.526 (+251.60 с). Прежние 8 точек на месте, добавлено 8, все новые ≥ прежнего верха. Всего по 16 точек, `age` не убывает по `pos` (`main` pos 0…55, `hot` 0…4). F2: 8 из 8, `age_lag_sec` 0.019…0.040; F3: нули | да (по «записям на месте»; рост `audit` — как в F4) |
| S1 | оба раздела видны, нет «журнал не настроен в процессе GUI» | `journal_panel_command_refusal` и `journal_panel_device_command` найдены, оба открыты кликом по дереву навигации и отрисованы с шапкой таблицы; текст «не настроен» не найден ни в одном виджете | да, с оговоркой (offscreen, без входа) |
| S2 | ровно одна новая строка: `devices`, `robot_point_list`, `key_missing`, `backend_ctl`, `repeats 1` | До команды «записей нет». Ответ команды `success false, error key_missing`. После «Обновить» одна строка в окне (`devices`, `robot_poin…`, `key_missing`, `backend_ctl`, «Повторов» 1). В `journal_hot.db` в `command_refusal` + `device_command` ровно 1 строка: `process devices, op robot_point_list, reason_code key_missing, origin backend_ctl, repeats 1, event refuse` | да |
| S3 | «записей нет» | «записей нет» до отказа и после него (после «Обновить») | да |

## Оговорки

- **F5.** Все точки `journal_age` создал полный такт на первом heartbeat каждого процесса (по одной на процесс). Команда
  `journal.purge` требует имя журнала, это суженный такт: часы возраста она не поднимает (по контракту `purge_expired`),
  точек после неё не прибавилось. Формулировка ожидания «после уборки» командой точек не даёт. В `hot` на первом запуске
  все `pos` = 0, поэтому монотонность там тривиальна; содержательная проверка — `main` и второй запуск.
- **S2.** Перед «Обновить» отправлен `journal.flush` процессу `devices` (журнал `queued`). Без него задержка не мерилась.

## Наблюдения (причины не разбирались)

- Второй запуск: первый запрос статистики сразу после открытия порта вернул от `ProcessManager`
  `No handler for key 'introspect.observability'`, в `capabilities` был один PM. Повтор позже — 8 из 8. Вероятно, запрос
  пришёл до конца старта (ожидание в моём скрипте не выдержало паузу); это не проверено.
- При обоих `system.shutdown` итог `gui` — `terminated`, не `exited` (было и на прошлом стенде). Остальные `exited`.

## Что не проверено

- Удаление по истёкшему сроку и по потолку: все сроки дальние, ни одна запись не должна была удаляться. Ноль удалений
  показывает отсутствие лишнего удаления, а не работу удаления.
- Ненулевые пути счётчиков: скачок часов ПК (`clock_uncounted`), политика чужой ревизии (`sweep_policy_mismatch`).
- Второй периодический такт (`purge_interval_sec` 3600 с) не наступил.
- Видимость вкладки вошедшему оператору: `INSPECTOR_GUI_UNATTENDED=1`, `QT_QPA_PLATFORM=offscreen`, вкладка скрыта,
  разделы проверены на её виджете.
- MCP-инструменты `backend-ctl` не использовались: всё через `BackendDriver` из дерева стенда; окно — через qt-mcp.
- Настоящие приборы и камеры не подключались: камера `camera_type: simulator`, `devices.device_list` → `[]`.
- Падает ли GUI на самой `inspection_full.yaml` на этом SHA — не проверялось, взят тот же обход, что в прошлый раз.

## Как запускалось

- cwd = временная папка прогона; относительные пути баз и логов разрешаются в неё. `INSPECTOR_MANIFEST` — копия `app.yaml`
  с абсолютными путями в дерево; рецепт `zz_stand_sim.yaml` — копия `inspection_full.yaml` без `observability` и
  `display_name`. `INSPECTOR_DATA_DIR`, `INSPECTOR_LOG_DIR`, `INSPECTOR_AUTH_USERS_PATH` — тоже туда (временный
  пользователь создан `Services.auth.bootstrap`). Настоящий `users.yaml` не использовался.
- `run.py --autostart` с `INSPECTOR_PRESENTATION`, `BACKEND_CTL=1`, `INSPECTOR_GUI_UNATTENDED=1`, `QT_MCP_PROBE=1`,
  порты 8765 и 9142. Оба запуска — через `machine_gate.sh heavy`. Короткие клиентские скрипты (зонд, чтение SQLite,
  bootstrap) запускались без гейта.
- Остановлены только свои два запуска, оба командой `system.shutdown`. Порты после — свободны. Ничего не убивалось.

## Базы и артефакты (не удалялись)

Корень: `C:\Users\INNOTECH\AppData\Local\Temp\claude\65f734dde6ea3dc7\a1b3be8c-7546-49c7-ae1f-2990f89f310d\scratchpad\stand15f`

- `…\stand15f\run1\data\documents.db`, `journal_hot.db`, `inspection_results.db`, `devices.yaml`
- `…\stand15f\run1\logs` (оба запуска), `…\stand15f\logs_boot1` (копия после первого)
- `…\stand15f\run1.out`, `run2.out`, `probe.py`, `start.sh`, `c1…c5_*.json`

Прежние базы в `journal-stand\data\` этим прогоном не использовались.

**Неотслеживаемый отчёт прошлого стенда** (`2026-11-29_stand-15c-15e-21-results.md`) мешал `checkout`. Он перенесён в
`…\scratchpad\moved_stand-15c-results.md` (копия ещё — `backup_stand-15c-results.md`); после `checkout` на его месте
отслеживаемый файл с тем же текстом (отличаются только переводы строк).

## Разбор лида

- F4, F6, рост `audit`: по контракту (`journal.purge` пишет след в `audit`, `builtin_commands.py:877`). Ошибка прогноза
  лида, не дефект. Файл предсказаний не менялся.
- `No handler for key 'introspect.observability'` сразу после старта — тот же вид, что C-57 в `plans/queue/defects.md`.
- `gui` → `terminated` при останове — C-105.
- Вердикт: 1.5f и 2.1 приняты с оговорками из таблицы «Что не проверено».
