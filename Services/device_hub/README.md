# Services/device_hub

Центральный реестр устройств и менеджер соединений.

## Назначение

Хаб владеет соединениями устройств своего реестра (роботы, ПЧ, камеры в хабе,
произвольные Modbus). Он управляет реестром, подключением и вызовом команд драйверов.
У потоковой камеры владельцем соединения остаётся её сеанс.

Для LK1 [from_hub_conn](link_state.py) переводит поле `conn` из снимка в общий
`LinkState`. В частности, `disconnecting` сохраняется до подтверждения отключения.
Формат атомарного снимка
`devices.state.<id>.conn` сохранён. Подключение к публикации запланировано в N7.

## Структура

```
__init__.py            — публичный API
errors.py              — иерархия ошибок
registry/
  entry.py             — DeviceEntry (dataclass, to_dict/from_dict)
  store.py             — RegistryStore (atomic YAML)
spi.py                 — SPI: Protocol DeviceDriver, OpSpec/OpSource, каталоги операций (ADR-DH-012)
kinds.py               — таблица видов: фабрики драйверов менеджера и источники команд из OP_SPECS (ADR-DH-012)
transports.py          — build_transport (tcp/rtu/bridge)
manager.py             — DeviceManager (BaseManager + ObservableMixin)
drivers/
  base.py              — BaseDeviceDriver (quality codes, stats)
  exchange_log.py      — ExchangeLog + ExchangeLogTransport (журнал обмена, T5.6)
  robot_driver.py      — RobotDriver (feeder CVT + draw)
  robot_driver_v2/     — RobotDriverV2 (протокол Delta v2), пакет; раскладка — ниже
  vfd_driver.py        — VfdDriver (poll + DRAW-gating + замок команд на время рисования)
  hikvision_driver.py  — HikvisionDriver (control-only)
  generic_modbus_driver.py — GenericModbusDriver (универсальный)
tests/
```

## SPI драйвера и команды хаба (ADR-DH-012)

`spi.py` (только stdlib) — контракт:

- `DeviceDriver` / `StopAwareDriver` — `Protocol` (статический контракт; `isinstance` во время работы не зовётся).
  Умолчания — атрибуты класса `BaseDeviceDriver`: `OP_SPECS`, `stop_aware`, `transport`, `disconnect_pending`,
  `stop_unconfirmed(_text)`, `last_io`, методы `request_disconnect()`, `set_degraded() -> bool` и
  `safe_stop(deadline) -> dict | None` (F1s: умолчание `None` — безопасной остановки у вида нет, хаб такой прибор
  пропускает; робот v2 — park и ожидание своего итога до срока; коды ответа-ошибки — `spi.SAFE_STOP_CODES`,
  четыре кода `device.safe_stop.*`, потребитель объединяет их с `FRAMEWORK_CODES` через `merge_codes`; возврат не
  позже `deadline` плюс синхронное, сроком не ограниченное время приёма park — общий срок держит вызывающий). Менеджер
  и плагин читают драйвер напрямую, без `getattr`. `stop_aware = True` — драйвер получает стоп фазы 1 остановки
  (`request_stop`), поток рассылки заводится только таким.
- Пауза: `pause_action` — способность драйвера (атрибут класса `BaseDeviceDriver`, умолчание `None`): `(op, args)`,
  где `op` из `PAUSE_OPS = {"stop", "abort"}` (одного `immediate=True` мало: `park` и `jog_hold` тоже `immediate`);
  `RobotDriverV2` — `("stop", {"level": "SOFT"})`, `RobotDriver` — `("abort", {"mode": 3})`, `VfdDriver` —
  `("stop", {})`. Негодное значение — `TypeError` при объявлении класса. Рецепт может переопределить действие ключом
  `params.pause_action` (`{"op", "args"}`). `DeviceManager.pause_all(deadline, skip)` шлёт действие всем устройствам
  параллельно (свой поток на устройство) под общим сроком и возвращает итог по `id`: `ok` / `skipped` / `error`.
  `DeviceManager(conn_cb=…)` — единственный писатель факта соединения менеджера (плагин хаба передаёт `_set_conn`);
  без него — прежний `publish_cb`. Подробности: ADR-DH-015, ADR-PH-004.
- `OpSpec(name, description, args_schema, needs_link, executor, immediate)` — одна операция; `OpSource(prefix, kind,
  route, ops, key_from)` — набор операций одного префикса. Каталоги: `ROBOT_V2_OPS` (20), `ROBOT_V1_OPS` (27),
  `ROBOT_DATA_OPS` (12, офлайн, `executor="device_io"`), `VFD_OPS` (5). Драйвер ссылается на свой каталог
  (`OP_SPECS = ROBOT_V2_OPS`). Всего 59 команд из каталогов. `command_table` строгий: одно имя из двух мест с неравными `OpSpec` или разным `kind` / `route` / `key_from`
  источника — `ValueError`.
- `kinds.py` — таблица видов, один источник: строка `DeviceKind(kind, drivers, prefix, data_ops, build)` — классы
  драйверов по протоколу записи (`"*"` — любой другой), префикс команд, операции данных вида, сборка драйвера. Из
  `DEFAULT_KINDS` выводятся фабрики по умолчанию `DeviceManager` (допустимый вид = вид с фабрикой) и источники команд
  `command_sources` / `DEFAULT_SOURCES` — из `OP_SPECS` классов драйверов, не из кортежей `spi.py`. Импорты пакета:
  `spi` <- `drivers` <- `kinds` <- `manager` / плагин.
- Команды `robot_*` / `vfd_*` ставит `install_op_commands(DeviceHubPlugin, command_sources(device_kinds))` при импорте
  модуля плагина (copy-on-write `commands`); вручную остались 11 `device_*`, 6 `hik_*`, `robot_park_all` (T5.3e.5) и
  `device_safe_stop_all` (F1t; опции регистрации — ветка `command_options`, не `OpSpec`). Всего 78 команд: 59 из
  каталогов и 19 вручную.
- **Калибровка v2 (T5.4, `Services/robot_comm/calibration/`):** `robot_calib_belt {device_id, marks[{x_mm, y_mm, encoder}] x2, base_rev, dry_run?}` пишет `P_BELT_DIR` и `P_BELT_FACTOR` под одним `_param_lock`, затем `PARAM_APPLY`. Откат первой записи — только при NAK на вторую; сбой хранилища на второй — без отката (тик вернёт значения файла). `dry_run` ничего не пишет. `robot_calib_frame {device_id, name, points[{point, local[x, y, z]}] ≥ 3, base_rev}` — СК по наименьшим квадратам, отказ при невязке > 0,5 мм; при N = 3 проверка почти пуста, смысл с N ≥ 4. `robot_calib_tools {device_id}` — только чтение. Тексты отказов — `calibration/belt.py`, `robot_driver_v2/texts.py`.

**Новый вид устройства = класс драйвера + одна строка `DeviceKind` в `DEFAULT_KINDS` (правка хаба в одну строку
`kinds.py`):** класс с `kind`, `OP_SPECS` и методом `call`; из строки менеджер получает фабрику, плагин — команды
`<префикс>_<операция>`; `manager.py` и `plugin.py` не правятся. Вне дерева — один шаг: подкласс плагина с
`device_kinds = (*DEFAULT_KINDS, строка)`; команды новых строк ставит `DeviceHubPlugin.__init_subclass__` (родитель не
меняется; снять или изменить команду родителя нельзя — `ValueError`). Подстановка класса драйвера (тесты) — тоже
своей строкой таблицы (`dataclasses.replace(строка, drivers={..., "delta_v2": Подкласс})`); строка с классом не
драйвером или с чужим `kind` не строится (`TypeError`). `register_driver_factory(kind, factory)` — шов прямого
использования `DeviceManager` (тесты): фабрику регистрировать ДО `initialize()` (записи реестра проверяются по фабрикам
при загрузке; неизвестный вид — `ValueError`). Процесс хаба создаёт менеджер в `configure` плагина и сразу зовёт
`initialize()` — его виды только из таблицы. Класс драйвера, у которого `request_stop` и `stop_aware` не совпадают, не
определяется (`TypeError` в `BaseDeviceDriver.__init_subclass__`); `stop_aware` — только простой `bool` атрибут
класса (стоп — способность класса, не экземпляра).

**`command_options` и исполнитель `device_io`.** Хук плагина `command_options(name)` отдаёт при регистрации
`{"metadata": {"description", "args"}, "executor", "key_from"}`. Операции данных робота (`robot_point_list` и ещё 11)
идут на именованный исполнитель `device_io` процесса `devices` (`base.yaml`, `executors.device_io: {max_workers: 4,
max_pending: 64}` — умолчания `ExecutorSpec`, не замер), ключ порядка — `device_id`. Операции `immediate` в очередь
исполнителя не ставятся. Без исполнителя в процессе команда идёт запасным путём на потоке роутера (INFO в логе).

**`driver_options`.** `DeviceManager(..., driver_options={kind | (kind, protocol): {имя: значение}})` и
`set_driver_options(kind, protocol=None, **opts)` — именованные аргументы конструктора драйверов. Ключ `kind` — все
протоколы вида, ключ `(kind, protocol)` — только записи с этим протоколом, его опции перекрывают видовые. Для тестов:
`client_factory` робота v2 (класс клиента `(transport, cfg) -> RobotClientV2`) по ключу `("robot", "delta_v2")` — v1 в
том же реестре его не получает. Действует на драйверы, создаваемые ПОСЛЕ вызова; неизвестная драйверу опция —
`TypeError` его конструктора. Тестовый помощник — `ClientRecorder` в `tests/conftest.py`.

## Драйвер робота v2 — пакет

`drivers/robot_driver_v2/` (T5.3f, ADR-DH-010). Путь импорта `Services.device_hub.drivers.robot_driver_v2` прежний
(`manager.py` не менялся). Всё состояние драйвера — один `RobotState` под одним листовым замком; ввод-вывод идёт под
`_jog_tx_lock` и `_param_lock`, не под замком состояния. `RobotDriverV2` собирается в `__init__.py` из ядра
`_RobotDriverCore` и миксинов (сборка там, а не в `driver.py`: иначе fan-out `driver.py` 17 > 15 и красный
`sentrux no_god_files`).

| модуль | назначение |
|---|---|
| `__init__.py` | сборка `RobotDriverV2(StopMixin, JogMixin, ProgramMixin, JobMixin, ParamMixin, OpsMixin, _RobotDriverCore)`, `_OPS = OPS`, реэкспорт шести имён |
| `driver.py` | ядро `_RobotDriverCore`: `__init__`, подключение и отключение, тик, телеметрия, `call`, `snapshot`; `request_disconnect` (C-29: «Отключить» прерывает `connect`; плагин зовёт через `getattr` под `_workers_lock` до очереди, без ввода-вывода) и `disconnect_pending` («Отключить» нажато, `disconnect` не кончился) |
| `state.py` | `RobotState` (28 полей + 4 поля `_JogRun`, 62 перехода + `view()` под одним замком), `RobotStateView`, `JogView`, `_JogRun` |
| `stop.py` | `StopMixin`: `request_stop`, стоп процесса, защёлка, эхо стопа (ADR-DH-009) |
| `jog.py` | `JogMixin`: удержание, отпускание, поводок и стоп jog |
| `programs.py` | `ProgramMixin`: запуск программы в потоке исполнителя, возврат, смена инструмента |
| `jobs.py` | `JobMixin`: очереди заданий и возвратов, дренаж тиком |
| `park.py` | `ParkMachine`: автомат основной остановки в тике (T5.3e), единственный писатель `devices.state.<id>.park` |
| `params.py` | `ParamMixin`: синхронизация параметров, `param_set` / `param_apply`, откат значения |
| `ops.py` | `OpsMixin` и таблица `OPS` (имя операции -> функция), операции оператора и журнала обмена |
| `args.py` | проверка аргументов операций, отказы хранилища |
| `tlm.py` | разбор блока телеметрии (`_parse_tlm`) |
| `texts.py` | сроки, тексты отказов, ответы «занято», счётчик номеров потоков |

**Рисунок `draw_polyline` (T5.5).** Операция общая для v1 и v2 (один `OpSpec`). На v2 рисунок идёт программой: точки v1
`{x_mm, y_mm, pen}` -> штрихи (`programs._draw_strokes`) -> генератор `draw` -> путь `program_run`; прогресс — в
`devices.state.<id>.program`. Высоты и скорости — ключи `entry.params`, как у v1: `pen_down_mm` (по умолчанию -50),
`pen_up_mm` (-40), `lift_mm` (10), `draw_speed_pct` (30), `draw_travel_pct` (100), `draw_accel` (25000); аргумент `z`
задаёт `pen_down`, `pen_up = z + lift_mm`. Потолок `draw_max_points` (по умолчанию 5000) считает точки, не штрихи;
замер одного прогона на Mac: 5000 одиночных штрихов ≈ 0,26 с на потоке приёма. Второй рисунок во время первого —
отказ «робот занят программой» (у v1 — очередь `_draw_queue`); плагин `robot_draw` считает такой отказ в `jobs_dropped`
и рисунок не повторяет. Рисунок кончается заездом домой (паритет RETURN / TOOLCHANGE). `pen` — только int 0 или 1
(bool, float и прочее — «неверные точки рисунка»; нет ключа — перо вниз). `pen=0` начинает новый штрих; одиночная
точка `pen=0` (в том числе последняя) — штрих из одной точки. Остальные `draw_*` на v2 — «неизвестная операция»
(решение владельца О2); `robot_draw_abort` на v2 не работает — остановить рисунок можно `robot_program_abort` или
`robot_abort`. Предпросмотр плагина `robot_draw` (проходы по `_PASS_LIMIT` = 100, заезд домой между проходами)
показывает поведение v1; на v2 рисунок идёт одной программой без проходов.

**Чтение состояния в тестах.** `drv.state.view()` — замороженный `RobotStateView` (23 поля, присваивание поля даёт
`FrozenInstanceError`); состояние строят переходами `drv.state.<переход>()`. Присваивать поля состояния (бывшие приватные поля драйвера) нельзя.
Переходы `RobotState` — внутренние, не SPI хаба: код вне пакета и вне тестов их не зовёт.

**Сторож.** `tests/test_no_private_driver_state.py` (AST): тесты (все файлы двух каталогов, кроме тестов других драйверов; 40 файлов) не трогают бывшие
поля состояния и приватные атрибуты `.state` (0); прочие приватные имена драйвера и базы — литеральный белый список
`_SEAMS` (112 обращений: `_client` 37, `_param_lock` 20, `_epoch` 16, ...), снятие швов — задача SPI хаба; вне пакета нет импорта
`RobotState` / `RobotStateView` / `JogView` / `_JogRun` и вызовов переходов. Новый тест другого драйвера вносится в
`_OTHER_DRIVER_TESTS` сторожа.

## Долгая операция устройства

Операция, которая идёт дольше запроса. Пока она одна — `robot_park` (основная остановка робота v2, T5.3e, ADR-DH-013);
все роботы разом — `robot_park_all` (ниже, ADR-DH-014). Контракт `robot_park` для потребителя (GUI, `backend_ctl`):

- **Запрос.** Ответ команды — только допуск `{"status": "ok", "accepted": true, "seq": k, "timeout_s": t}` или отказ
  `{"status": "error", "message": ...}`: идёт останов или отключение, park уже идёт, синхронизация, неверные аргументы,
  устройство не подключено. `seq` растёт на каждый допущенный park; ход идёт после ответа.
- **Ход.** Шаги ведёт тик драйвера (`ParkMachine`, `drivers/robot_driver_v2/park.py`): `activity` (jog отпускается,
  программе пользователя — SOFT, текущие задание и возврат доезжают сами, новые тик не берёт) -> `idle` ->
  `home` (поза в допуске 0,5 мм / 0,5° — `already`, иначе программа `park_home` — `moved`) -> `servo` (SERVO 0). Нового
  потока и исполнителя `device_io` нет. Срок `timeout_s`: аргумент, иначе `entry.params["park_timeout_s"]`, иначе
  30 с; допустимо 1..60.
- **Итог** — `devices.state.<id>.park`: `{seq, state: parking | done | failed, step, home: moved | already | null,
  servo, dropped: {jobs, returns}, reason, elapsed_s}`; `dropped` — очереди заданий и возвратов, снятые на терминале.
  Писатель один (`ParkMachine`). Терминал (`done` / `failed`) на `seq` один и ставится сравнением по `seq`
  (`RobotState.park_end`): опоздавший шаг прежнего park ничего не пишет.
  `parking` пишется при смене шага. Публикация `merge`: дельты по листьям и в первой публикации, в порядке ключей
  хаба (`seq` первым); целиком приходит только вложенный `dropped`; ждущий не должен зависеть от порядка.
  Подписка — `devices.state.<id>.park.**`. Ждущий берёт последнее значение с `seq` из ответа и чужие `seq` отбрасывает.
- **Что переводит park в `failed`:** срок («срок вышел»); стоп оператора любого уровня (`robot_stop`, `robot_abort`);
  «Отключить» (`disconnect`); потеря связи; ход домой не вышел; `request_stop` (выключение процесса) — итог ставится
  после записи аварийного стопа. `done` не получить после начала выключения.
- **После `done`** робот остановлен: jog, программы, задания и возвраты отказывают «робот остановлен: включите
  серво», пока не пришёл `robot_servo {on: true}` (`failed` защёлку не ставит). Команды `stop`, `abort`,
  `program_abort` park не блокирует.
- **Реконнект после `done`.** Защёлка «остановлен» переживает реконнект; снимает её только «серво ON». Что драйвер
  делает с серво при подключении — раздел «Привод включает только оператор» ниже.
- **Park при уже стоящей защёлке** (после подключения или «серво ВЫКЛ») ничего не включает: робот дома — `done`, не
  дома — ход домой не запускается, `failed` с причиной «робот остановлен: включите серво» (то же для `robot_park_all`).
- **Ход домой.** Исход `done` при позе вне допуска получает один тик отсрочки (TLM этого тика мог быть прочитан до
  DONE); затем `failed` «после хода робот не дома». В цикле программы дома любое исключение, кроме `RobotCommError` и
  `ValueError`, а `RobotNotConnectedError` всегда, даёт «связь с роботом потеряна» (правило `_run_next_job`, одно на
  драйвер). Ответ робота, в том числе `RobotTimeout`, даёт «ход домой не выполнен». Ошибка в коде драйвера (`RuntimeError`,
  `KeyError`) тоже даст «связь потеряна»: тип исключения виден в `.program.error` и в логе.

### Привод включает только оператор (robot v2, ADR-DH-017)

`params.on_connect.servo`:

| Значение | При новом подключении | При повторном «Подключить» |
|---|---|---|
| нет ключа или `false` (умолчание) | SERVO 0, защёлка, очереди сняты | SERVO не пишется, защёлка не меняется |
| `true` (стенды и тесты) | SERVO 1 (под защёлкой — SERVO 0) | то же |
| `null` | SERVO не пишется, защёлка не ставится | то же |

- «Новое» подключение — первое и после любого обрыва (на входе `connect` драйвер не был подключён или связь пришлось
  поднимать заново).
- Под защёлкой `robot_enqueue_job`, `robot_return_job`, jog, программы и ход домой отвечают «робот остановлен: включите
  серво». Снимает её только успешный `robot_servo {on: true}`.
- Защёлку ставят: новое подключение (`servo: false`), `robot_servo {on: false}` (до записи SERVO 0; упавшая запись
  защёлку не снимает; отказ по занятости или без связи её не ставит), park с итогом `done`.
- Снятые очереди видны в логе и `last_error`: «после подключения сняты задания: N, возвраты: M; включите серво»,
  «серво выключено оператором: сняты задания: N, возвраты: M».
- Робот, занятый в момент подключения (`TLM_ACTIVITY` не IDLE и не FAULT, серво ON): подключение успешно, SERVO 0 тик
  пишет, когда робот освободится. «Серво ВКЛ» оператора это отменяет.
- «Серво ВКЛ», во время которого связь прерывалась, роботу нового подключения не пишется (или выключается им) и
  отвечает «связь с роботом прерывалась: включите серво ещё раз».
- Неудача отложенного SERVO 0 — «серво не выключено после подключения: команда не прошла, повторяю» в `last_error`,
  один раз на подключение.
- Не покрыто: перезапуск программы контроллера без обрыва TCP — подключение не новое, защёлка не встаёт.

### Все роботы: `robot_park_all`

Команда хаба для шага `pre_stop` остановки процесса (ADR-DH-014): шлёт `robot_park` каждому подключённому роботу v2 и
ждёт итоги всех; итог каждого — в **ответе команды**, а не в сторе (шаг `pre_stop` ждёт ответ). Код:
`DeviceManager.robot_park_all` (`manager.py`), ожидание — `ParkMachine.wait_terminal` (хранит 8 последних терминалов,
итог пишется до публикации: сбой `publish` итог ждущему не отнимает), обвязка — `DeviceHubPlugin.cmd_robot_park_all`.

- **Запрос.** `robot_park_all {timeout_s?}`: число 1–32 с, умолчание 30; его же получает каждый `robot_park`. Лишние
  ключи игнорируются. Отказ всей команды (роботы не тронуты): нет исполнителя `device_io` («robot_park_all: нет
  исполнителя device_io»), хаб останавливается («идёт остановка хаба»), `timeout_s` не число, `bool` или вне диапазона
  («timeout_s: число от 1 до 32»). Порядок проверок — такой же.
- **Ответ.** `{status: ok | error, timeout_s, elapsed_s, robots: {<id>: R}}`; при `error` ещё `message`: «основная
  остановка не выполнена: <id>, <id>» (id по возрастанию). `R.result`:
  - `done` — `{seq, home: moved | already, elapsed_s}`;
  - `failed` — `{seq, step, reason}`: терминал park с `failed`;
  - `timeout` — `{seq}`: терминала нет к сроку ожидания, park робота идёт дальше по своему сроку;
  - `skipped` — `{reason}`, робот не тронут: `not_v2` (протокол не `delta_v2`), `not_connected`, `stopping` (хук
    `request_stop` пришёл до его отправки), `no_time` (срок вышел до его отправки);
  - `refused` — `{message}`: `robot_park` отказал (кроме «park уже идёт»);
  - `error` — `{message: "<Тип>: <текст>"}`: исключение вызова.

  `status` — `ok`, только если у каждого робота `done` либо `skipped` с `not_v2` / `not_connected`; роботов нет — `ok` и
  `robots: {}`. `timeout`, `stopping`, `no_time`, `failed`, `refused`, `error` дают `error`. Park, уже идущий (оператор
  нажал раньше), — присоединение: хаб ждёт его `seq`, в `R` ещё `joined: true` (только у исходов `done` и `failed`; у `timeout` и `error` признака нет); тот park живёт по своему сроку (до 60 с),
  хаб ждёт только свой, поэтому итог может быть `timeout`.
- **Сроки.** `robot_park` уходят роботам последовательно по `id`. Ответ не позже `t0 + timeout_s + 1,5 с` (запас — тик
  0,5 с) плюс остаток одной идущей отправки (по чтению кода до ~3,0 с при удержанном jog, не замер): при умолчании
  ≤ 31,5 с, при 32 с ≤ 33,5 с. Хук `request_stop` во время ожидания: ответ ≤ 1,0 с после хука (плюс остаток идущей
  отправки), неотправленные роботы — `skipped/stopping`, ожидающие — `timeout` или итог, успевший прийти; сам аварийный
  стоп роботам пишет хук (ADR-DH-014).
- **Исполнитель и цена.** `command_options` отдаёт `executor: "device_io"`, `targets: "all"` — ключ «все»: операция
  ждёт всех поданных раньше и задерживает всех поданных позже (`worker_module/keyed_executor.py`). Цена: второй
  `robot_park_all` встаёт за первым и идёт со своим `t0` (роботам уйдёт `park` ещё раз — `already`; после хука его
  отсекает «идёт остановка хаба»); 12 операций данных всех роботов (`robot_point_list` и др.) ждут до ~33,5 с — не
  дефект, плата за один вызов на выключение. Без исполнителя в процессе команда отказывает, а не встаёт на поток
  приёма.
- **Шаг `pre_stop`.** Манифест ProcessManager: `{process: "devices", command: "robot_park_all", args: {}, timeout_s:
  35}` (35 с > 31,5 с плюс остаток отправки). Шаг вписывает полоса Оператор (gui-graceful-close, задача 1.4,
  `plans/2026-10-20_gui-graceful-close/tasks/1.4.md`); на дату записи в коде PM `pre_stop` нет, манифест пуст. Ответ
  `status: "error"` — PM пишет WARNING и идёт к `process.stop`: аварийный стоп роботам запишет хук `request_stop`.
  **С F1t (2026-12-08) шаг `pre_stop` в `system.yaml` зовёт `device_safe_stop_all` (ниже); `robot_park_all` остаётся
  командой хаба, тело — FREEZE.**

### Все приборы: `device_safe_stop_all` (F1t, ADR-PH-007)

Команда хаба для шага `pre_stop` «Стоп»: `safe_stop(deadline)` каждого подключённого прибора своим потоком, один общий
срок. Код: `DeviceManager.safe_stop_all` (`manager.py`), обвязка — `DeviceHubPlugin.cmd_device_safe_stop_all`.

- **Запрос.** `device_safe_stop_all {timeout_s?}`: число 1–32 с, умолчание 30. Отказы без касания приборов:
  `{"status": "error", "message": "timeout_s: число от 1 до 32"}`, «идёт остановка хаба», «device_safe_stop_all: нет
  исполнителя device_stop». Регистрация: `device_stop`, `targets: "all"`, `preempts: "device_io"` (ждущие команды
  приборов получают `preempted`), всё сообщение (номер приёма для `stopped_after`).
- **Ответ.** `{"status": "ok" | "error", "devices": {<id>: запись}}`; запись — `{"status": "ok"}` (или dict драйвера
  как есть), `{"status": "skipped", "reason": "no_safe_stop"}` (у вида нет безопасной остановки — успех не портит),
  `{"status": "skipped", "reason": "stopped"}` (СТОП прибора принят после общей команды — `safe_stop` не звался),
  `{"status": "error", "code": <из spi.SAFE_STOP_CODES>, "message": ...}`; не ответил к сроку —
  `device.safe_stop.deadline`. Общий `error` — есть `error` или `skipped/stopped`; тогда `message` = `error` =
  «безопасная остановка не выполнена: <id>, <id>» и по одной WARNING на прибор. Неподключённых в `devices` нет.
- **Потоки.** Ответ приходит к сроку, даже если `safe_stop` прибора висит. Нет `spawn` или он отказал — драйвер не
  зовётся (`device.safe_stop.error`). Идущий `safe_stop` драйвера параллельно не повторяется: следующий вызов ждёт
  его итог; если это `device.safe_stop.deadline`, а свой срок впереди, — один свой вызов после него (не после
  `stopped` и не при остановке хаба), итог — как есть. Ответ драйвера `error` без `code`/`message` дополняется
  кодом `device.safe_stop.error` и причиной.
  Зависший `safe_stop` не мешает паузе слать прибору `stop` (`_pause_inflight` не общий).

**Что видит оператор при «Стоп»** (поведение F1t не меняет):

- Робот не дошёл к сроку, `refused`, `park_failed`: проход паузы шлёт `stop SOFT` и отменяет park. Замер на sim v2
  (3 из 3): park принят без тика -> домой не едет; ход домой уже идёт -> доезжает, серво остаётся включённым. На
  настоящем роботе не проверено (стенд S1). Робот на уже законченном park пауза не трогает по итогу: x дома, серво off.
- До задачи N7 на экране нет сообщения «робот не дошёл домой», только WARNING в журнале.
- Робот без связи при «Стоп» — не ошибка (как сегодня `skipped not_connected`): его нет в `devices`.
- Срок хаба 30 с; park робота берёт свой `params.park_timeout_s` (1..60): меньшее значение теперь действует, большее
  по-прежнему обрежет проход паузы.

Общего механизма хаба для долгих операций нет, пока потребитель один: форма ответа и путь стора заданы `park`
(`robot_park_all` — оболочка над `robot_park`, не вторая долгая операция). Второй потребитель — повод выделить общее.

## Потокобезопасность (snapshot-API)

Реестр (`_entries`) и драйверы (`_drivers`) мутируются командным потоком и
читаются supervisor-/tick-воркерами. Читать их ИЗВНЕ менеджера — ТОЛЬКО через
публичный snapshot-API под `_registry_lock`:

| Метод | Отдаёт |
|-------|--------|
| `snapshot_registry()` | shallow-копия `list[DeviceEntry]` под локом |
| `get_driver(id)` | живой драйвер или `None` под локом |
| `connected_ids()` | id подключённых (по `is_connected`) |
| `device_count()` / `connected_count()` | счётчики под локом |

IO (connect/disconnect/tick) — ВНЕ лока (короткие критические секции).
Прямой обход приваток из плагина запрещён (гейт `test_no_private_access.py`).
Детали — ADR-DH-008.

## Журнал обмена

`drivers/exchange_log.py` (T5.6): драйвер `RobotDriverV2` пишет читаемый журнал обмена с контроллером робота —
что записал ПК, что он читал, длительность вызова, ошибка. Журнал читают человек и агент и сверяют со строками
журнала симулятора.

**Строка** — `{"seq", "t", "side", "text", "tag", "n", "ms"}`:

| поле | смысл |
|------|-------|
| `seq` | сквозной номер новой строки |
| `t` | `perf_counter` на момент записи строки (монотонен по `seq`) |
| `side` | `in` — ПК -> робот (запись), `out` — робот -> ПК (чтение), у `link` пусто |
| `text` | `W CMD_FLAG = 1` / `W* CMD_OPCODE = 16 (PTP_MOVE)` / `R TLM_PROTO_VER..+32` / `W* SC_BUF[0..29] (30 слов)` |
| `tag` | `""`, `cmd` (запись `CMD_FLAG`), `res`, `err`, `stop` (`STOP_REQ`), `hb` (`HB_PC`, `JOG_LEASE`), `link` |
| `n` | сколько подряд идущих вызовов дали ту же пару `side` + `text` (склейка) |
| `ms` | длительность последнего вызова транспорта |

Имена адресов — из карты `Services/robot_comm/core/protocol_v2.py` (`REG`, блоки — `REG_COUNT`), адрес вне карты —
`0x1234`. Значения — сырые слова десятичным числом, шкал и знаков в карте v2 нет. Чтение читает **запрос**, значения
в текст не пишутся. Исключение: чтение блока `RES` целиком даёт строку `res` с тройкой
`R RES_SEQ..+4 RES_SEQ = 5, RES_STATUS = 0, RES_ERRNO = 0 (ОК)`; она пишется только при смене тройки.

**Ручки** (на ходу, без переподключения; начальные значения — `entry.params["exchange_log"]`):

- `enabled` (по умолчанию `true`) — выключенный журнал стоит один флаг: ни часов, ни форматирования, ни счётчиков;
- `periodic` (по умолчанию `false`) — периодический трафик (`HB_PC`, `JOG_LEASE`, чтения без нового ответа `RES`)
  при `false` строк не даёт, но счётчики считаются; строки `err`, `link`, `stop`, `cmd` пишутся всегда.

**Как читать.** Операции драйвера `exchange_log_get` {since_seq?, limit?} и `exchange_log_set` {enabled?, periodic?,
clear?}; команды плагина `robot_exchange_log_get` / `robot_exchange_log_set` {device_id, ...}. Через `backend_ctl`:
`send_command("devices", "robot_exchange_log_get", {"device_id": "<id>"})`. Команды работают и при неподключённом
роботе (драйвер уже создан) — журнал нужен при сбое связи. Ответ: `status`, `enabled`, `periodic`, `lines`,
`last_seq`, `dropped`, `counters`, `log_errors`. Читатель повторяет запрос с `since_seq = last_seq` и заменяет
строку по `seq` (у последней строки мог вырасти `n`). `counters` — по операциям `read <ИМЯ>`, `write <ИМЯ>`,
`cmd <OP>`: `count`, `errors`, `ms_last`, `ms_max`, `ms_avg`.

**Файл сессии.** Своего писателя на диск нет: каждая новая строка уходит в `logger_module` одной записью
`#<seq> <side> <text>`, закрытая склейка с `n > 1` — записью `#<seq> … ×<n>`. Логгер `mpf.Services.device_hub.drivers.
exchange_log.<id>`; правило `observability.loggers` в `multiprocess_prototype/backend/config/system.yaml` направляет
его в канал `robot_exchange_file` (`logs/<процесс>/robot_exchange.log`). Файл переключается на ходу через
`backend_ctl` `logger_sink_disable` / `logger_sink_enable`.

**Чего журнал не видит и что читать осторожно.**

- `write_register(s)` и `read_holding` транспорта идут мимо журнала. Транспорт робота их сегодня не вызывает.
- Транспорт моста ПЧ — тот же обёрнутый объект (`carrier.transport`); в строке мост от робота не отличается.
  `VfdClient` читает через `RegisterMap.read` -> `read_registers` и пишет через `transaction`
  (`Services/modbus/core/register_map.py`, `Services/vfd_comm/core/client.py`): строки ПЧ в журнал попадают.
- `ms` включает ожидание `RLock` у `ModbusDevice`: это не задержка робота.
- Журнал живёт столько же, сколько драйвер; если `device_upsert` пересоздаёт драйвер, журнал сбрасывается (не проверено).
- Записи в файле от разных потоков могут идти не по порядку (логгер вызывается вне замка журнала); запись
  `#<seq> … ×<n>` может лечь раньше `#<seq>`. Сортировать по `#seq`.
- Открытая склейка (`n > 1` у последней строки) попадает в файл записью `×<n>` только когда закрыта: следующей
  строкой, `clear` или выключением; в кольце (`exchange_log_get`) она видна сразу.

## Замок ПЧ на время рисования (C-125)

Прошивка в DRAW не обслуживает mailbox ПЧ: записанная команда лежит там до конца рисования. Замок стоит в
`VfdDriver.call` и действует, когда транспорт — `bridge`, носитель найден и (`mode == "draw"` или `drawing`
истинно). `RobotDriver.drawing` — свойство только для чтения: идёт задание рисования (режим при этом могли увести из
`draw`). Состояние читается при каждой команде; `busy` (движение, доставка задания) не блокирует. У `RobotDriverV2`
атрибутов `mode` и `drawing` нет — замка нет.

| Операция под замком | Поведение |
|---|---|
| `run`, `set_freq` | `{"status": "error", "message": <постоянный текст со словом DRAW>, "error": <тот же>}`; записи в ПЧ нет, `tx_ok` / `tx_err` и память последней частоты не меняются |
| `stop` | пишется как обычно; `{"status": "ok", "deferred": true, "message": "... может исполниться только после рисования"}` |
| `reset_fault`, `get_status` | без изменений |

Ограничения:

- «Стоп» во время рисования не останавливает ленту до конца рисования (прошивка). `pause_all` смотрит только `status`
  и отчитывается `ok` за отложенный «Стоп».
- Пока задание рисования ждёт свободы робота (`drawing` истинно, режим ещё `cvt`), замок отказывает, а `stop`
  исполняется сразу, хотя отвечает `deferred`.
- `draw_abort` сбрасывает `drawing` до выхода из фигуры: дальше замок держится только режимом `draw`.
- Пуск, принятый до проверки замка и до начала задания рисования, прошивка исполняет как обычно.
- После перезапуска приложения или процесса `devices` посреди рисования замок не знает, что робот в DRAW: режим
  берётся из памяти драйвера, а не из `REG_MODE`. Записанный в это время пуск исполнится после выхода из DRAW
  (вывод по коду Lua, на железе не проверено).
- Состояние носителя не прочиталось (исключение): `run` / `set_freq` не пишутся и отвечают ошибкой, `stop` пишется и
  отвечает `deferred`.

## Стоп ПЧ через мост (F1b)

Стоп ПЧ на мосте не ждёт чужой обмен носителя дольше 0,2 с и не врёт об успехе.

- `VfdDriver` на мосте пишет стоп со сроком на замок носителя (`lock_timeout_s=0.2`, до первого кадра
  `ModbusBusyError`). У `tcp`/`rtu` стоп зовётся без срока.
- Подтверждён только записанный стоп. Иначе ответ `{"status":"error","code":"stop_unconfirmed","message":T,"error":T}`
  (T: «мост занят» / «запись не прошла» / «нет связи с мостом»; код — `spi.STOP_UNCONFIRMED_CODE`, не в `SAFE_STOP_CODES`)
  и состояние «стоп ждёт записи» (`stop_write_pending`, `stop_unconfirmed`, `stop_unconfirmed_text`). Прибор,
  отключённый оператором (`desired_connected` ложь), состояния не получает.
- Пока стоп ждёт записи: `run`/`set_freq` отклоняются раньше проверки DRAW; такт пишет отложенный стоп первым
  (раньше «poll выключен», «носитель занят», троттлинга); `pause_all` даёт `error`, пока стоп не записан.
- `vfd_stop` идёт без связи (`needs_link=False`); пауза шлёт стоп ПЧ и без связи, если `stop_without_link`
  (мост и `desired_connected`).
- Любая удачная запись стопа (прямой `stop`, повторная пауза, такт, `reset_fault`) снимает состояние. Явный
  `disconnect()` снимает его с WARNING «незаписанный стоп снят отключением ПЧ».
- Потоки: замок состояния + номер запроса; замок не держится во время обмена. Устаревший исход записи состояние
  не меняет.
- Не закрыто: пуск, уже ждущий замок в момент стопа, может записать RUN позже отложенного стопа; закрывают повторы
  стопа движком команд (F1k/F1c) и повтор `pause()` (сторож `test_run_in_flight_then_stop_last_write_is_stop`).

## Зависимости

- `multiprocess_framework.modules.base_manager` (BaseManager + ObservableMixin)
- `Services.modbus` (RegisterTransport, ModbusDevice, protocol_file)
- `Services.robot_comm` (RobotClient, FakeRobotTransport — для RobotDriver)
- `Services.vfd_comm` (VfdClient, VfdConfig — для VfdDriver)
- `Services.hikvision_camera` (lazy import — для HikvisionDriver)

НЕ зависит от: `Plugins/*`, `multiprocess_prototype/*`.
