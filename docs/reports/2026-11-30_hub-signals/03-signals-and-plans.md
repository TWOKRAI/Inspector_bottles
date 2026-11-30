# Опись сигналов и действий прототипа и планов вокруг них

Дата: 2026-11-30. Только чтение; тесты и стенды не запускались, всё ниже — по коду и документам.

Пути без префикса — от дерева `.claude/worktrees/servo-215` (`feat/run-state-2-15-servo-ready`, `b7969ad01`).
Сокращения: `hub` = `Plugins/hub/device_hub/plugin.py`; `rcp` = `multiprocess_prototype/recipes`;
`fe` = `multiprocess_prototype/frontend`; `fw` = `multiprocess_framework/modules`;
`PM` = `fw/process_manager_module/process/process_manager_process.py`.

Колонка «Текст/имя» — зависит ли потребитель от текста сообщения или от приватного имени.

## A. Существующие сигналы и действия

### A1. Готовность, состояние работы, кнопки пуска (механизм framework)

| Имя | Источник | Транспорт | Потребитель | Род | Рецепт | Текст/имя |
|---|---|---|---|---|---|---|
| Хук `readiness()` -> `{severity, reason}`; степени `failure / check_function / out_of_spec / maintenance` | `fw/process_module/plugins/base.py:1574`; `health/schema.py:111-170` | снимок ~2 Гц -> heartbeat -> `processes.<n>.readiness` | PM `run_state.evaluate` | причина (блокирующая или предупреждение) | `readiness: {hold_s, severity}` на узле | нет; у причины 4 поля `node, severity, reason, source`, **кода и действия нет**; текст до 200 симв., не больше 32 причин |
| Причины самого PM: «процесс не жив», «нет отчёта о готовности», «перезапускается супервизором», «не подтвердил остановку», `run_auto_restart` без `enabled` | `fw/process_manager_module/process/run_state.py:96-111, 196-206, 227-260` | внутри PM -> `system.run.reasons` | пульт шапки | блокирующая / `out_of_spec` | `run_auto_restart`, срок окна | нет |
| Состояние `booting/not_ready/ready/running/stopping/fault/shutting_down`, `last_fault` | `run_state.py:35-45, 268-297`; публикация `PM:1260` | state `system.run.{state,since,run_gate,start_allowed,stop_allowed,ack_allowed,reasons,last_fault}` | `fe/widgets/chrome/run_control.py` | индикация + блокировка кнопок | `run_gate` (`multiprocess_prototype/backend/config/system.yaml:10`) | нет, по ключам |
| `system.run.start / stop / ack / status` | `PM:1729-1738`; `fe/bridge/process_manager_proxy.py:140-149` | команда PM | PM | действие оператора | — | отказы по коду (`run_control.py` `_REFUSALS`) |
| Автостарт | `run_state.py:354-387` | внутри PM | PM | автоматическое действие | `run_autostart`, CLI `--autostart` | — |
| Авария: потеря готовности в `running` -> `fault` + остановка | `run_state.py` `transition`; `PM:2102-2190` | `run_event` + хуки `pause` | все плагины | interlock | степенями | — |
| Хуки `pause` / `resume` | хаб `hub:503, 550`; камера `Services/camera_device/plugin_base.py:635, 643`; `Plugins/processing/presence_watch/plugin.py:90-93` | хук процесса | плагин | автоматическое действие | `run_gated: false` снимает с источника | хаб зовёт `pause_action`, `on_run_start` способностями вне Protocol |
| Запрет команд в `running` (`run_locked_commands`) | `fw/process_module/plugins/base.py:1774`; негодный ключ `:43-45` | отказ команды | GUI / любой отправитель | interlock | да, на узле камеры (`rcp/hikvision_letter_robot.yaml:147` и др., значения `release_device, take_device`) | список имён команд |
| Пульт шапки: «ЗАПУСТИТЬ», «ОСТАНОВИТЬ», «Квитировать», «Вне допуска: …», «Обслуживание: …», «Последняя авария», «Гейт выключен» | `fe/widgets/chrome/run_control.py` (`_indicators_text`, `_fault_text`, `build_view`) | листья `system.run.*` | оператор | индикация + действие оператора | нет | текст только показывается |

### A2. Причины готовности плагинов

| Узел | Причины и степени | Источник | Настройка рецептом | Текст/имя |
|---|---|---|---|---|
| `device_hub` связь | `failure`: «<id> не подключено», «<id>: ошибка связи», «<id>: нет обновления связи», «состояние устройств недоступно» | `hub:391-441` | `devices[].params.conn_stale_s`, `tick_fails_limit` | — |
| `device_hub` серво (2.15a2, не в `main`) | `failure` до пуска; в работе `failure` или `out_of_spec` | `hub:65-66, 443-501` | `devices[].params.servo_off_running: warning/stop` | **контракт по тексту**: планируемая шапка 2.15b узнаёт причину по окончанию ` — нажмите «Серво ВКЛ»`, робота — по тексту до `: ` (`plans/2026-10-27_system-run-state/tasks/2.15.md:52-55`); хаб читает `drv.servo_state` через `getattr` (`hub:453`) и держит `_servo_drivers` |
| Камера | `check_function`: открывается, не запущена; `out_of_spec`: останавливается; `failure`: потеряна, занята, не найдена, ошибка | `Services/camera_device/plugin_base.py:471-502` | `readiness.severity: {out_of_spec: check_function}`, `auto_start`, `reconnect`, `link_silence_s` | читает `session.state`, `reconnecting` через `getattr` |
| `ml_inference` | `failure`: ассеты непригодны; `out_of_spec`: модель не загружена | `Services/ml_inference/plugin/plugin.py:325-345` | `readiness.severity` (боевой повышает до `check_function`) | — |
| `presence_watch` | `out_of_spec` «нет диска», «слабое распознавание» (только в работе) | `Plugins/processing/presence_watch/plugin.py:147-175` | `absent_after_s`, `text_absent`, `text_weak`, `min_confidence`, ключи items | текст задаёт рецепт; пустой текст выключает |

Других `def readiness` в `Plugins/` и `Services/` нет (grep). Считыватель кодов, ПЧ как отдельный прибор, робот-симулятор, база и т. п. готовности не отдают; ПЧ виден только как «связь» через хаб.

### A3. Робот, ПЧ, хаб устройств

| Имя | Источник | Транспорт | Потребитель | Род | Рецепт | Текст/имя |
|---|---|---|---|---|---|---|
| `devices.state.<id>.conn` (`connecting/connected/error/failed/disconnected/disconnecting`) | `hub:970-984`, `_conn_of hub:77-88` | state set | списки устройств (`fe/widgets/tabs/services/devices_common/{combo,add_page,device_list_panel,master_detail}.py`), монитор пульта | индикация | — | подписка `devices.state.*.conn` |
| `devices.state.<id>.{status,stats,last_error,io_peek}` | `hub:842-857, 889`; `Services/device_hub/manager.py:675`; `drivers/robot_driver_v2/driver.py:836` | state merge/set | вкладки робота и ПЧ (`fe/widgets/tabs/services/vfd/controller.py:138-165`), панель Вход/Выход | индикация | `poll_interval_s` | `last_error` — свободный текст |
| `devices.state.<id>.park.state` | `drivers/robot_driver_v2/driver.py:222` | state | монитор пульта (`rcp/hikvision_letter_robot.yaml:469`) | индикация итога действия | — | — |
| Каталог команд: 20 `ROBOT_V2_OPS`, 27 `ROBOT_V1_OPS`, 12 офлайн, 5 `VFD_OPS`, `device_*`, `hik_*`, `robot_park_all` | `Services/device_hub/spi.py:49-61, 130-480`; `hub:171-195` | команда процесса `devices` | GUI, `robot_io`, пульт, `backend_ctl` | действие | — | `OpSpec` несёт `description`, `args_schema`, `needs_link`, `executor`, `immediate`; **нет подписи кнопки, условия доступности, класса опасности** |
| Стоп: `robot_stop {SOFT/HARD/HALT}`, `robot_abort`, `robot_park`, `robot_park_all`, `vfd_stop` | `spi.py` (`immediate`, `needs_link=False` у stop/abort) | команда | драйвер | действие оператора | — | готовность СТОП не запирает (ADR-DH-016) |
| `robot_servo` (v2) / `robot_set_servo` (v1) | `spi.py` | команда | вкладка робота, пульт | действие оператора | `servo_off_on_stop`, `servo_on_start` (2.15, часть не написана) | вкладка шлёт v1-имя (`fe/widgets/tabs/services/robot/presenter.py:72-74`), C-135, вживую не проверено |
| `robot_do_set {ch 1..16, on}` — дискретный выход | `spi.py` (`do_set`) | команда | потребителей в прототипе не найдено | действие | нет | — |
| Вкладка робота: «Послать тест-job», три «Стоп», «Остановить», «Остановить принудительно», jog, режим, серво, круг/квадрат/перо, «Стоп рисования» | `fe/widgets/tabs/services/robot/widget.py:102-286`, `presenter.py` (`:60-74`) | команды `robot_*` | драйвер | действие оператора | нет | имена команд зашиты; набор в основном v1 |
| Отказы допуска: «робот остановлен: включите серво», «робот занят программой / jog / заданием», «нет связи», снятые задания | `drivers/robot_driver_v2/texts.py:160-200` | ответ `{status:"error", message}` | вызывающий, `devices…last_error` | блокирующая причина / отказ | нет | **кода отказа нет, только текст**; внутри драйвера `_BUSY_REPLIES` сравнивает объекты ответов |
| ПЧ: замок на время DRAW, отложенный стоп | `drivers/vfd_driver.py:30-31, 227-263` | ответ команды | вкладка ПЧ, пульт | interlock | нет | текст; после перезапуска замок не знает режима робота (C-129) |
| ПЧ: «попытки подключения исчерпаны — нажмите «Подключить»», «carrier busy» | `drivers/vfd_driver.py:180, 315` | `devices.state.<id>.status.data.reason` | вкладка ПЧ | индикация + подсказка действия | `max_reconnect_attempts` | действие зашито в текст |
| `robot_io`: `jobs_forwarded / jobs_dropped / hub_errors / queue_len / last_dropped_job / forward_ok` | `Plugins/io/robot_io/plugin.py:150-156, 228-300` | регистр + state `processes.<p>.state.robot_io` + `health.report_error` (`robot_io.forward`, `.forward.refused`) | регистр/телеметрия | индикация | `device_id` | GUI-виджета, читающего это, не найдено (grep по `jobs_dropped`, `last_dropped` во `fe`); вытеснение из очереди молчит; C-104 |
| Инциденты хаба: `device_hub.{connect,disconnect,tick.<id>,stop_echo,scope,create_worker,hik_release}` | `hub:645, 664-669, 754, 884, 911-923` | `ctx.health.report_error` | плоскость health/errors | alarm без квитирования | нет | текст постоянный, ключ — `context` |

### A4. Пульт (`control_panel`), камера, прочее

| Имя | Источник | Транспорт | Потребитель | Род | Рецепт | Текст/имя |
|---|---|---|---|---|---|---|
| Контролы `button/toggle/slider/number/text/select/monitor`, источники `local/param/monitor/action` | `Services/control_panel/controls.py:20-125` (Pydantic `ControlSpec`) | порт pipeline / команда ноды / запись регистра / чтение `state_path` | оператор | действие + индикация | **да, полностью** | **нет** условий доступности, скрытия, степеней, подтверждения |
| Пульт букв: «Лента пуск/стоп», «Скорость», «Домой» (`robot_park`), «Серво ВКЛ» (`robot_servo`), мониторы связь/парковка/последняя буква/собрано/слово собрано | `rcp/hikvision_letter_robot.yaml:452-472` | команды `devices`, state | драйвер / оператор | действие + индикация | да | имена команд и путей строками; «Слово собрано» врёт после отказа (C-104) |
| `word_layout`: `last_label`, `assembled`, `done` | `Plugins/processing/word_layout/plugin.py:628-630` | state | пульт | индикация | да | — |
| `pult_web` (только сим): `/api/run, stop, jog, calibrate, scene/*, preset/*` | `Plugins/sim/pult_web/plugin.py:103-148, 1892-1920` | HTTP -> команды | сим-робот, сцена | действие | `robot_process` | своя таблица маршрутов |
| Здоровье камеры: инциденты, `health.degraded`, события `processes.<p>.state.plugins.camera_device` (`param_errors, last_error, capabilities`), «триггер без кадра» | `Services/camera_device/plugin_base.py:16-25, 698, 786-806` | health + state | GUI камеры, плоскость errors | индикация / alarm | `trigger_*`, срок | — |
| Считыватель кодов: `health.degraded / set_status` | `Services/code_reader/plugin/sdk_plugin.py:587-644` | health | плоскость health | предупреждение | — | снимает ошибку по `_last_error.startswith(_TRIGGER_ERROR)` (`:560-630`) |
| `health.report_error` в плагинах (~25 файлов `Plugins/`, `Services/`) | `fw/process_module/health/state.py:126, 480-486` | `processes.<p>.health` | GUI процессов, журнал ошибок | alarm | нет | — |
| `system.health.{active, avg_fps, broken_wires}` | framework | state | `fe/widgets/tabs/processes/_panels.py:600-612` | индикация | — | — |
| Правила оповещения супервизора | `fw/process_manager_module/monitor/process_monitor.py:21, 204-207` | внутри PM | не разбирался | alarm | не проверено | — |
| Плашки экранов (`plate_mode`, `plate_after_s`, `run_view`) | `fe/widgets/image_panel/recipe_displays.py:54-67, 211` | определение дисплея + состояние работы | оператор | индикация | да | — |
| Отбраковка `robot_control`: reject/pass, вердикт-документ, `flight_dump("reject")`, задержка через `ctx.scheduler` | `Plugins/control/robot_control/plugin.py:1-60, 105` | команды, документы | журнал вердиктов | автоматическое действие | регистры плагина | **ни в одном рецепте не подключён** (grep `robot_control` по `rcp` — 0) |
| `modbus_sink` | `Plugins/sinks/modbus_sink/plugin.py:86` | Modbus | внешний прибор | выход | `auto_connect` (`rcp/color_inspect.yaml:111`) | не разбирался |

Чего нет: дискретных входов, сигнальной колонны/лампы, зуммера, кнопки e-stop, центра уведомлений, списка активных аварий, квитирования отдельной аварии (есть только `system.run.ack`), shelving, приоритетов.

## B. Рецепт и конфиг

| Что | Где объявлено | Схема | Что применяется при смене рецепта |
|---|---|---|---|
| `devices:` (верхний уровень): `id, name, kind, protocol, transport, params` | `rcp/hikvision_letter_robot.yaml:55-80`; извлечение `rcp/devices_sync.py:25-60` | в `Recipe` это `tuple[dict]` без проверки (`multiprocess_prototype/domain/entities/recipe.py:126-129, 195-207`); `DeviceEntry` (`Services/device_hub/registry/entry.py:20-70`) проверяет `id` и `transport.type`; `devices_sync` — наличие `id`, `kind` | старт: `inject_recipe_devices` в конфиг `device_hub` (`backend/launch.py:596-610`); горячо: `device_sync_set` (`hub:1144-1225`) обновляет реестр |
| `devices[].params` | тот же блок | **схемы нет**, `dict`; разбор вручную с WARNING (`hub:804-825, 481-501, 925-943`). Ключи: `word_order, feed_poll_s, telemetry_interval_s, max_reconnect_attempts, freq_max_hz, poll_interval_s, conn_stale_s, tick_fails_limit, servo_off_running, servo_off_on_stop, servo_on_start` | **изменившиеся `params` не доходят до драйвера**, даже после «Отключить»/«Подключить» (C-136) |
| `readiness: {hold_s <= 10, severity: {из: в}}` на узле | `rcp/hikvision_letter_robot.yaml:151-153, 305` | есть: `fw/process_module/health/readiness_policy.py:55-107`; негодный -> `failure` `source: config` | вместе с узлом топологии; для protected-процессов (`devices`, `gui`) — вывод по C-136, не проверено |
| `run_locked_commands` | конфиг плагина | проверка списка строк; негодный -> блокирующая причина (ADR-PM-062) | узел топологии; сохранение из GUI кладёт копию во вложенный `config`, она перекрывает (`Services/camera_device/README.md:419-426`) |
| `run_gated`, `restart_policy`, `run_auto_restart` | процесс/плагин | частично (`RUN_CONFIG_KEYS`) | узел топологии |
| `control_panel.controls[]` | конфиг плагина | `ControlSpec` | узел; есть `add/remove/update_control` на ходу (`Services/control_panel/plugin/plugin.py:128-181`) |
| Дисплеи `plate_*`, `run_view` | определения дисплеев | негодное -> умолчание + WARNING | применение рецепта |
| `run_gate`, `run_autostart` | `system.yaml`, CLI | `launch.py:540-563, 624-642, 792-797` | только старт (PM читает один раз) |

Горячая смена рецепта отнесена к 2.0; в 1.0 рецепт задаётся при старте (`plans/queue/ORDER.md`, строка 34). Применение топологии переводит `system.run` в `booting` (`run_state.py` `transition`, событие `apply`); в `running` и `fault` отказано.

Единого места «сигнал X -> куда показать, что блокировать, какое действие предложить» нет: связи размазаны между `readiness` узла, `params` устройства, `controls[]`, дисплеями и кодом.

## C. Планы и решения, которые это ограничивают

Вынесено из-за размера файла: [`03b-plans-and-constraints.md`](03b-plans-and-constraints.md) (решения и стандарты, планы и конфликты, дефекты).

## D. Выводы для дизайна

1. Готовый framework-путь есть только для «причин»: `readiness` -> heartbeat -> PM -> `system.run.*`, с политикой из рецепта. Для событий, итогов команд и действий общего пути нет: state-пути, регистры, health и ответы команд живут порознь.
2. Причине не хватает стабильного `code`, адресата и действия; добавление поля задевает `health/schema.py`, оркестратор, подпись push, PM, `run_control`.
3. Степени и состояния связаны стандартами (NE 107, PackML, IEC 60204-1, часть ISA-18.2).
4. Не строить вторую шину и второй журнал; история — в конверте журнала; коды причин согласовать с `reason_code` (4.1).
5. Прежде чем обещать «настраивается рецептом»: схема `params` и C-136.
6. Решить с владельцем конфликт «универсальный framework-механизм» против «в 1.0 только `Services/device_hub`, нового механизма нет»; до этого не звать `cto`.

## Что оставил открытым / ненадёжно

- Всё по коду и документам; стендов, тестов и воспроизведений не было. Дефекты пересказаны по реестру.
- qex не использовал для поиска (вызов статуса без `path` не прошёл); искал grep-ом. Дата индекса — из задания.
- Код читал в `servo-215`; расхождения с `main` сверх 2.15 не проверял.
- Опись сигналов не полная по: ~25 файлам с `health.report_error` (поимённо не разобраны), телеметрии и метрикам плагинов, `QMessageBox`/диалогам GUI, вкладкам камеры/pipeline/процессов, правилам оповещения супервизора, `modbus_sink`, `drawing_io`/`robot_draw`, `line_sim`, калибровке.
- «Потребителя в GUI не найдено» (`robot_io`, `robot_do_set`) — по grep буквальных имён; динамический биндинг пикером мог ускользнуть.
- Из планов прочитаны выборки: журнал (цели, фаза 4, out of scope, конверт), `foundation-hardening` (заголовки, А5, А8, фрагмент proposals), `observability-signal-contracts` (цели и фазы), `device-common-base` (список задач, вопросы), архитектура приборов (вердикт, части контракта, наблюдаемость). `robot-protocol-v2/plan.md`, `lifecycle-stop-ownership`, `owner-scope`, `pult-control-panel`, `docs/direction/` не читались.
- Применение политики `readiness` узла protected-процесса при горячей смене рецепта — вывод по аналогии с C-136, не проверен.
- Номера строк `hub` относятся к `b7969ad01`; у части ссылок на `texts.py`, `driver.py` указан диапазон.
- Статусы «влито/не влито» взяты из `ORDER.md`, планов и `git log` дерева, по `main` не сверял.
