# Стенд S1–S3: команды из самого окна

Код — дерево `.claude/worktrees/journal-t21`, `c11b5de1a`; 2026-12-01, 15:25–15:29. Предсказания —
`docs/reports/2026-12-01_journal-s1s3-stand-predictions.md`. Один запуск, каждое наблюдение — один раз. Код не менялся.
Окно гейта `inspector-bottles-ab` не освобождалось.

## Итог

| № | Предсказано | Наблюдалось | Вердикт |
|---|---|---|---|
| G0 | адреса приборов только `127.0.0.1`, камера — симулятор | до запуска в файлах рецепта и сима только `host: 127.0.0.1`; живой `device_list` до первого действия: один прибор `robot_main`, `tcp 127.0.0.1:5021` | совпало; оговорка ниже |
| S1 | действие окна своему процессу `gui` → строка `origin gui`, `author gui` | `command_unknown` pos=2: `process gui`, `op robot_draw_send`, `unknown_command`, `grp ''`, `origin 'gui'`, `author 'gui'` | совпало |
| S2 | действие окна чужому процессу через реле → `gui` / `gui` | `command_refusal` pos=3: `process devices`, `op robot_point_list`, `key_missing`, `grp 'devices'`, `origin 'gui'`, `author 'gui'` | совпало |
| S3 | `process.command` в ProcessManager → `gui` / `gui` | действия окна, дающего такую строку, по коду нет | **НЕ ПРОВЕРЕНО** |
| G1 | боевая база и рецепты репозитория не изменились | `documents.db`: 2342912 байт, mtime 1793106126 до и после; sha256 29 рецептов из 29 совпали, файлов 29 | совпало |

**Вне предсказаний, не S3.** Из того же поля, что в S1, команда в `ProcessManager`: `command_unknown` pos=5,
`process ProcessManager`, `op robot_draw_send`, `origin 'gui'`, `author 'gui'`. Это прямая команда в PM, без конверта
`process.command`.

## Действия в окне

- **S1.** Services → Робот Delta → «Робот (сим)» → поле «Процесс точек» = `gui` → «Отправить роботу» (15:27:12). Путь:
  `services/robot/widget.py:261-295` → `controller.py:524-527` → `presenter.py:150-171` → `command_sender.py:259-260`
  (`request_command`, напрямую). В логе: `No handler for key 'robot_draw_send'`.
- **S2.** Services → Пульт → «S2 без ключа» (15:27:31). Путь: `control_panel/presenter.py:66-78` →
  `topology_bridge.py:230-263` → `command_sender.py:106-117` (`process.relay`). Отказ до обработчика:
  `command_manager.py:451`. След реле вживую: в `observability.db` снимок метрик `ProcessManager` в 15:27:35 —
  `process.relay` 1, `process.command` 1.
- **Вне предсказаний.** То же поле = `ProcessManager`, та же кнопка (15:27:46). Окно показало «Не удалось отправить
  точки (…».

Текст поля задан через qt-mcp (`set_property text`), не набором с клавиатуры; кнопки нажаты `qt_click`. Отправитель
своим кодом не подменялся, из `backend_ctl` под именем `gui` ничего не слалось.

## S3: почему из окна строки нет

- Строка команды пишется только в фазе `refused` — отказ до обработчика (`Services/journal/command_events.py:112`).
  Места отказа: `command_manager.py:451` (`key_missing`), `:498` (отказ исполнителя), `:541` (`unknown_command`).
- Системные команды окна идут через `send_system_command` (`command_sender.py:210`) в
  `ProcessManagerProcess._handle_process_command` (`process_manager_process.py:5291`), тот зовёт
  `command_manager.handle_command` (`:5369`).
- Имена, которые окно шлёт, в PM зарегистрированы (`process_manager_process.py:1697-1740`; `process.restart` —
  `process_monitor.py:1705`).
- `process_name` берётся из списка процессов: `topology_bridge.py:293-301`, `processes/presenter.py:111-140`;
  «Start/Stop all» сводятся к `start` / `stop` (`processes/tab.py:517-523`).
- Отказ внутри обработчика строки не даёт. `audit` пишет `origin` только `""` или `system`
  (`observability_audit.py:418-419`).
- Остаются отказы исполнителя `executor_busy` / `system_stopping`: надёжно вызвать их из окна нельзя.
- Сам конверт `process.command` из окна на стенде исполнялся (реле S2 идёт в нём) и своей строки не дал: отказа не было.

Это перечисление поиском по `multiprocess_prototype/frontend` и `frontend_module`, не полное чтение кода.

## Топология и запуск

- Временный рецепт `multiprocess_prototype/recipes/zz_stand_s123.yaml` в `journal-t21` (окно берёт рецепты только из
  каталога репозитория, `frontend/app.py:611`): `gui`, `devices`, `camera_0` (`camera_type: simulator`), `pult` с одной
  кнопкой; прибор `robot_main` на `127.0.0.1:5021`. После прогона удалён ровно он; `git status` дерева пуст.
- Симулятор `apps/line_sim/run.py` (`BACKEND_CTL_PORT=8766`; порты 5021, 8091, 8092 на `127.0.0.1`), затем
  `multiprocess_prototype/run.py --autostart`; оба внутри одного `machine_gate.sh heavy inspector-bottles-ab`, код 0.
- Окружение как в стенде 1.3g: `QT_QPA_PLATFORM=offscreen`, qt-mcp 9142, вход `dev` (`auth.auto_login: dev`).
- Процессы приложения: `ProcessManager`, `camera_0`, `devices`, `gui`, `pult`.
- Останов: приложение 6.58 с (`gui` — `terminated`, не остановился за 5.0 с; остальные `exited`), сим 0.95 с, все
  `exited`. В 15:28:55 слушателей на 5021, 8091, 8092, 8765, 8766, 9142 нет.

## Базы и логи

`journal-t21/data/stand_s123/run1/data/documents.db` и `journal_hot.db`; логи `journal-t21/logs/stand_s123/`
(`run1/`, `sim/`, консоли). После останова `command_refusal` 1, `command_unknown` 4 (две из окна и две
`introspect.capabilities` от `backend_ctl`, одна из них с `repeats 4`); `quick_check ok`. Базы не удалялись.

| Счётчик (текстовые логи и консоль) | приложение (44 файла) | симулятор (27 файлов) |
|---|---|---|
| `Traceback` | 0 | 0 |
| `database is locked` / `closed database` / `OperationalError` | 0 | 0 |
| строки `ERROR` / `CRITICAL` | 2 (одно событие) | 4 (два события) |

- Приложение, 15:26:54, `ProcessManager`: `RouterSendError … delivery_failed … command='cal_begin' … targets=['cal']`.
  Процесса `cal` в топологии нет; команду `cal_begin` шлёт `services/robot/calibration/presenter.py:47`. По времени —
  открытие страницы прибора. Строки журнала эта команда не дала.
- Симулятор, 15:25:42: `scene_source: тайл слоя фона недоступен` (`data/line_sim/belt_tile.png` нет в дереве) и
  `движок сцены недоступен`. Картинку сима приложение не использует.

## Что оставил открытым / ненадёжно

- **S3 не проверен.** Если вход `process.command` обязателен для слияния ступени 2, стендом из окна он не закрывается.
- G0: предсказание говорит «до активации рецепта», а рецепт активен со старта (манифест указывает на него). Адреса
  проверены в файлах до запуска и живым `device_list` до первого действия в окне. Камеру живой командой подтвердить не
  удалось (`introspect.registers` `camera_0` не вернул `camera_type`): основание — рецепт и синтетическая картинка.
- S1 и S2 вызваны кнопками, которые для этого не предназначены в работе: S1 — чужое имя процесса в поле свободного
  ввода, S2 — кнопка пульта из временного рецепта без `device_id`. Показано, что эти дороги окна ставят `gui` / `gui`,
  а не что обычная работа оператора даёт такие строки.
- Страница прибора показывала «Связь с роботом активна» (сим на `127.0.0.1`); в `device_list` в 15:26:05 было
  `auto_connect false`. Кто подключил, не разбиралось.
- Вид этих строк в разделах окна «Наблюдаемости» на этом прогоне не смотрелся.
- `gui` снова завершён принудительно через 5.0 с; причина не проверялась.
- Тесты не запускались.
