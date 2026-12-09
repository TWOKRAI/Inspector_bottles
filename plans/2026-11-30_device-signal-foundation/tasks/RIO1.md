# Task RIO1: `robot_io` не теряет задания, когда очередь хаба занята

- **Level:** Middle+ · **Assignee:** developer; приёмка — слепой tester, отдельная сессия <!-- lint-language: allow -->
- **Module contract:** impl-only (плагин; один новый регистр и два счётчика)
- **Gate:** `pre_report_gate.py`; `reviewer(concurrency)`
- **Dependencies:** нет по файлам хаба; делать до стенда S1-сим и до журнала 4.2 (общий файл `plugin.py`, см. «Пересечения»).
  Причина отказа появляется чаще после F1a (все команды приборов в очереди с `max_pending_per_key: 8`) и F1p-R
  (`preempted` при остановке)
- **Источник:** вердикт `cto` 2026-12-05 §6, §8; решение владельца 2026-12-06 (вопрос 5а): повторять; срок
  настраивается, начальное значение около 5 с, 0 — как сейчас

TASK: RIO1 — отказ `executor_busy` не теряет задание: воркер держит его в руках и повторяет с паузой 0,2 с     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
CHAIN: lead(DESIGN) -> tester(слепая приёмка, RED) -> developer(RED на старом коде, GREEN, хазарды, инъекции) -> reviewer(concurrency)

**Правило тестера и исполнителя.** Тестер пишет `test_rio1_blind_acceptance.py` до реализации и не смотрит код правки
на ветке исполнителя. Исполнитель приёмочные тесты тестера не правит, не удаляет, не пропускает и не помечает `xfail`.
Тест, который он считает неверным, — вопрос лиду с доказательством (упавшая проверка и строка этого файла). Свои
хазард-тесты исполнитель пишет в отдельном файле `test_robot_io_hub_busy.py`.

**Зачем (по чтению `plugin.py` форвардера, не прогнано).** `robot_io` шлёт задания по одному и ждёт ответ (срок
`_HUB_REQUEST_TIMEOUT = 1.0`). Любой отказ — задание потеряно, сразу берётся следующее. При занятой очереди хаба
отказы мгновенные, и отправитель теряет всю свою очередь подряд (до 64 заданий).

## DESIGN

  **Шаг 0 — как `DeviceHubClient` отдаёт код отказа (проверено 2026-12-06, перепроверить на своём SHA).**
  Отдельного ключа `code` нет. Отказ исполнителя `{"success": False, "error": "<код>"}` уходит конвертом
  `{"success": False, "result": <отказ>}`, и `_normalize_response` (`Plugins/hub/device_hub/client.py:49-58`)
  возвращает `{"success": False, "error": "executor_busy", "status": "error", "message": "executor_busy"}`; для
  `preempted` и `system_stopping` — так же. Срок запроса: `{"status": "error", "message": "timeout"}` — ключа `error`
  нет. Исключение роутера клиент ловит сам: `{"status": "error", "message": "IPC ошибка: …"}`. Значит, код отказа —
  `result["error"]`. Проверено прогоном `_normalize_response` на конверте, собранном вручную с `success` из
  `router_manager._result_is_success`; живой IPC не запускался.

  Д1. Ответ с `error == "executor_busy"`, лимит повторов > 0 и счёт меньше лимита: **задание остаётся в руках
      воркера**, в `deque` не возвращается. `pop` `_command` и `_label` делается один раз до цикла повторов. Повтор —
      тем же клиентом, с той же командой и теми же аргументами. Пауза перед повтором — **0,2 с**; `hub_busy_retries`
      +1. Порядок заданий не меняется (воркер один). Во время повторов `queue_len` не включает задание в руках.
      `jobs_dropped`, `hub_errors` и голос health на повторе не растут.
      Причина: `appendleft` в полную очередь молча выбросил бы самое новое задание (см. TRAPS); в руках задание
      никого не вытесняет.
  Д2. Новый регистр `hub_busy_retry_limit` — число повторов подряд для одного задания: по умолчанию `25`, `min=0`,
      `max=300` (≈60 с); `0` — потеря сразу, как сегодня. В `info` дописать «≈0,2 с на повтор». Лимит читается живьём
      на каждом решении о повторе. Счёт повторов — **локальная переменная прохода `_forward_job`**, не поле объекта.
      Причина: владелец назвал срок («около 5 с»), а регистр — число; число проще проверить, единицы — вопрос
      владельцу (см. «Открытое»). Локальный счёт сам начинается заново для следующего задания.
  Д3. Лимит исчерпан (задание получило отказ после `<лимит>` повторов): потеря литералами как сегодня
      (`plugin.py` ~362-375) — `jobs_dropped` +1 через `_count_dropped`, `hub_errors` +1,
      `last_error == "executor_busy"`, `last_dropped_job == "<подпись>: executor_busy"`, `forward_ok == False`,
      health `ResourceUnavailable("hub отказ (<подпись>): executor_busy")` с `context="robot_io.forward.refused"`,
      одна публикация state. Причина: оператор видит ту же потерю, что и раньше; меняется только число попыток.
  Д4. Ответ с `error == "preempted"`: задание не повторяется и теряется громко. `jobs_dropped` +1 через
      `_count_dropped` (общий счётчик потерь; второго нет), `jobs_preempted` +1 (только подсчёт части), `hub_errors`
      не меняется, `last_error` не трогать. Один `report_error(ResourceUnavailable("hub отказ (<подпись>): preempted"))`
      с `context="robot_io.forward.preempted"`; `last_dropped_job = "<подпись>: preempted"`; `forward_ok = False`;
      одна публикация state. Причина: повтор `preempted` бьётся в закрытый приём (F1p-R) и бессмыслен до подтверждения
      паузы; потери остаются громкими (влитый принцип `4d61a8c5a`).
  Д5. **Срок запроса не повторяется**: задание могло уйти в очередь хаба и ещё исполнится. Поведение — как сегодня.
      Причина: повтор мог бы выполнить задание дважды.
  Д6. Прочие отказы и исключения — как сегодня, без повторов. В том числе `system_stopping` (приём исполнителей
      закрыт, повтор бессмыслен) и исключение из `request`.
  Д7. Таймер и ожидание. Константа `_BUSY_RETRY_PAUSE_S = 0.2` рядом с `_FORWARDER_POLL_S` (`plugin.py` ~37).
      Ожидание — срезами не длиннее `_FORWARDER_POLL_S` через `stop_event.wait(срез)`, не `time.sleep`; срезы
      суммируются по монотонному дедлайну. Дедлайн форвардера и метки времени теста — `time.monotonic()`, на одних
      часах. Вложенный цикл ожидания выходит и по `stop_event`, и по `_closed`. Пока `pause_event` взведён, запросы не
      идут; дедлайн повтора при этом не растёт, поэтому после снятия паузы повтор идёт сразу. Ожидание на
      `pause_event` идёт теми же срезами `stop_event.wait(≤ 0,02)`, не `time.sleep(0,1)` внешнего цикла
      (`plugin.py:299`). Причина: остановка и пауза плагина не должны ждать до 0,2 с на каждом повторе.
  Д8 (решения лида 2026-12-06). Воркер держит задание в руках и повторяет его, в `deque` не кладя (порядок тот же,
      переполнение очереди ведёт себя как сегодня). Перед каждым повтором:
      - под `_deque_lock` читается `_closed`; закрыт или `stop_event` взведён — запрос **не шлётся**, задание
        считается `_count_dropped()` и называется потерей (решение лида 2026-12-06): `hub_errors` и `last_error` не
        растут; одна health-запись `report_error` с `context="robot_io.forward.retry_stopped"`;
        `last_dropped_job == "<подпись>: останов во время повторов"`; `forward_ok = False`; одна публикация state — как
        в уже влитом пути (cancelled, after_stop, evicted: `plugin.py:154`, `:205-207`). Подпись берётся из локальной
        `label` задания в руках (см. TRAPS);
      - `self._client` между повторами **не перечитывается**: он читается один раз на задание, как сегодня (тест S6
        `_VanishingClientPlugin` отдаёт клиента один раз);
      - на `pause_event` задание остаётся в руках, счёт повторов сохраняется.
      `_in_flight` остаётся взведённым всё время «в руках»: тогда `shutdown` называет инцидент `in_flight_at_stop`, а
      считает потерю один форвардер — без двойного счёта.
      Сроки: после `plugin.shutdown(ctx)` потеря учтена не позже 0,3 с и ни одного запроса после; после
      `stop_event.set()` форвардер выходит быстрее 0,1 с.
      Причина: `shutdown` ставит `_closed`, обнуляет `_client` и `stop_event` не трогает. `stop_event` приходит ПОСЛЕ
      хука и до `shutdown` (`multiprocess_framework/modules/process_module/DECISIONS.md:4270`), а тест S7 зовёт
      `plugin.shutdown(ctx)` без stop. Значит, останов виден воркеру по двум разным сигналам, и нужны оба.
      Имя регистра `hub_busy_retry_limit` принято.
  Д9. Регистры и state. Счётчики `hub_busy_retries` и `jobs_preempted` — `readonly=True`, начальное значение 0.
      Оба идут в payload `_publish_state` (~398-405) по итогу задания, не на каждом повторе: их читают стенды
      5.1(8) и S1(9). Существующие тесты проверяют отдельные ключи payload — новые ключи им не мешают.

## FILES (полный список; нужен другой файл — стоп и вопрос лиду)

  1. `Plugins/io/robot_io/plugin.py`
  2. `Plugins/io/robot_io/registers.py`
  3. `Plugins/io/robot_io/tests/test_rio1_blind_acceptance.py` — новый, файл тестера
  4. `Plugins/io/robot_io/tests/test_robot_io_hub_busy.py` — новый, файл исполнителя (хазарды)
  5. `multiprocess_prototype/frontend/forms/tests/snapshots/catalog_register_fields.txt` — три строки `robot_io.*`:
     `hub_busy_retries`, `hub_busy_retry_limit`, `jobs_preempted` (три новых поля меняют список; тест
     `test_catalog_kind_roundtrip.py:76` сверяет `sorted(found) == expected`; красный выведен чтением, не прогоном;
     строки `robot_io.*` ведёт владелец robot_io — `docs/handoffs/2026-11-22_lane-prompts-pre-hardware.md:187`)

## Стенд приёмки

Настоящий плагин и настоящий форвардер; фейки — только слоты services и клиент хаба. Образец стенда —
`Plugins/io/robot_io/tests/test_stop_accounting_blind.py` (`_Services`, `_WorkerManager`, `_StateProxy`, `_spawn`,
`_join`).

| Что | Как |
|---|---|
| Плагин | `ctx = PluginContext(services=…, config={"device_id": "robot_main", "hub_busy_retry_limit": N}, plugin_name="robot_io")`; `plugin = RobotIoPlugin()`; `plugin.configure(ctx)`. Лимит для L5 — **только через `config`**; писать его в `plugin._reg` нельзя: на старом коде неизвестный ключ в `config` игнорируется (сторож L5 зелёный), а запись в `_reg` даёт `ValidationError`. Единственное исключение — L14: лимит меняется во время прогона записью `plugin._reg.hub_busy_retry_limit = 0` |
| Клиент | `plugin._client = фейк`; метод `request(command, args=None, timeout=None) -> dict`; запись каждого вызова: `time.monotonic()`, команда, копия аргументов, снимок `jobs_forwarded`, `jobs_dropped`, `queue_len` |
| Форвардер | `plugin._forwarder_loop(stop, pause)` в daemon-потоке; `join` до 5 с (для L7 — до 15 с); `stop`, `pause` — `threading.Event` |
| Вход | `plugin.process([{"robot_job": {"x_mm": 1.0, "y_mm": 0.0, "char": "А", "slot": 1}}])`; возврат — `{"robot_return_jobs": [{"x_mm": 1.0, "y_mm": 0.0, "z_mm": 0.0}]}` |
| Останов | `plugin.shutdown(ctx)` — `stop` при этом не взведён |
| Наблюдаемое | `plugin._reg.<поле>`; `services.incidents` (список `(exc, payload)`; `payload["context"]`, `payload["job"]`) — как в `test_stop_accounting_blind.py`; запросы фейка; `state_proxy.merges` (список `(path, payload)`; последняя публикация — `merges[-1][1]`); длительность |

Ответы фейка — словари. Форма сверена с `_normalize_response` (`client.py:49-58`) чтением, не прогоном:

- BUSY = `{"success": False, "error": "executor_busy", "status": "error", "message": "executor_busy"}`
- PREEMPTED = `{"success": False, "error": "preempted", "status": "error", "message": "preempted"}`
- STOPPING = `{"success": False, "error": "system_stopping", "status": "error", "message": "system_stopping"}`
- TIMEOUT = `{"status": "error", "message": "timeout"}`
- OK = `{"status": "ok"}`

**Тестеру разрешено:** свой файл `test_rio1_blind_acceptance.py`; `Plugins/hub/device_hub/client.py` (для сверки формы ответов);
`test_stop_accounting_blind.py` как образец стенда.
**Тестеру запрещено:** `Plugins/io/robot_io/plugin.py`, `registers.py`, `config.py`; `Plugins/io/robot_draw/**`; дифф
коммитов `a1f2c2ceb`, `4d61a8c5a`, `6670a600f` по `plugin.py`; ветка исполнителя; отчёты RIO1.

## LITERALS (фейк — клиент хаба; ответы в форме шага 0; настоящий форвардер плагина)

Подпись `<подпись>` — `_label` задания: для укладки `буква 'А', ячейка 1`; для возврата из `process` — `robot_return_job`.
J1 в L10 и L11 — укладка с подписью `буква 'А', ячейка 1`.

| # | Вход | Ожидается |
|---|---|---|
| L1 (вердикт) | хаб трижды отвечает `executor_busy`, затем `ok`; в очереди два задания J1, J2 | на момент 5-го запроса (J2) `jobs_forwarded == 1`, `jobs_dropped == 0`; порядок двух заданий сохранён (инъекцию «в хвост очереди» красят и L1, и L2) |
| L2 (развёрнутый L1) | задания J1, J2; ответы: busy, busy, busy, ok, ok | запросы по порядку J1, J1, J1, J1, J2; в конце `jobs_forwarded == 2`; `jobs_dropped == 0`; `hub_busy_retries == 3`; `hub_errors == 0`; `services.incidents == []`; все запросы J1 — с той же командой и теми же аргументами; между соседними запросами J1 `0,18 ≤ dt ≤ 0,7` с (метки — `time.monotonic()`); на каждом запросе J1 `queue_len == 1` (J2 ждёт в очереди), на запросе J2 `queue_len == 0`; `state_proxy.merges[-1][1]["hub_busy_retries"] == 3`; всего публикаций `state_proxy.merges` за два задания 2 (по одной на итог задания; на повторах не растёт) |
| L3 | (а) задание возврата (`_command = robot_return_job`), ответы: busy, busy, ok; (б) задание укладки с подписью `буква 'А', ячейка 1`, лимит 1, ответ всегда BUSY | (а) все повторы — `robot_return_job`; в аргументы запроса `_command` и `_label` не попадают (служебные `job_id`/`origin` положит журнал 4.2 — тест сверяет только эти два ключа и неизменность аргументов между повторами); (б) подпись в отказе при потере прежняя: `last_dropped_job == "буква 'А', ячейка 1: executor_busy"` |
| L4 (вердикт) | один ответ `preempted`, затем ещё одно задание с `ok` | `jobs_preempted == 1`; `jobs_dropped == 1`; `hub_errors == 0`; `last_error == ""`; на момент запроса следующего задания `last_dropped_job == "<подпись>: preempted"` и `forward_ok == False`; запрос на это задание один; в `services.incidents` ровно один с `context == "robot_io.forward.preempted"` и текстом `hub отказ (<подпись>): preempted`; следующее задание уходит; `state_proxy.merges[-1][1]["jobs_preempted"] == 1` после обоих заданий |
| L5 (лимит 0) | `hub_busy_retry_limit = 0`; ответ `executor_busy` | запрос один; `jobs_dropped == 1`; `hub_errors == 1`; `hub_busy_retries == 0`; `last_error == "executor_busy"`; `last_dropped_job == "<подпись>: executor_busy"`; один инцидент `context == "robot_io.forward.refused"` |
| L6 (лимит исчерпан) | лимит `2`; J1 всегда `executor_busy`; J2: `executor_busy`, затем `ok` | запросы J1×3, J2×2; `hub_busy_retries == 3` (2 + 1: счёт J2 начался заново); `jobs_dropped == 1`; `hub_errors == 1`; `jobs_forwarded == 1` |
| L7 (умолчание) | умолчание; на задание всегда `executor_busy` | запросов 26 (первый и 25 повторов); `jobs_dropped == 1`; `hub_errors == 1`; `hub_busy_retries == 25`; время от 1-го до 26-го запроса `4,9 ≤ t ≤ 8,0` с (`time.monotonic()`) |
| L8 (срок) | ответ TIMEOUT | запрос один; `hub_busy_retries == 0`; `jobs_dropped == 1`; `hub_errors == 1`; `last_error == "timeout"` |
| L9 (пауза) | лимит `2`; J1 всегда BUSY; фейк на 1-м запросе взводит `pause`, таймер снимает его через 0,5 с | в паузе запросов нет (между взведением и снятием ни одной метки времени); 2-й запрос — не раньше снятия и не позже чем через 0,15 с после него; всего запросов 3; `hub_busy_retries == 2`; `jobs_dropped == 1` (счёт паузой не сброшен и не растянут) |
| L10 (stop) | умолчание; J1 всегда BUSY; фейк на 2-м запросе запускает `threading.Timer(0,05)`, который взводит `stop` (останов приходит во время ожидания повтора) | форвардер вышел быстрее 0,1 с после `stop.set()` (метка — в таймере); `jobs_dropped == 1`; запросов всего 2, после `stop` больше нет; `last_dropped_job == "буква 'А', ячейка 1: останов во время повторов"`; `forward_ok == False`; `hub_errors == 0`; ровно одна запись `services.incidents` с `context == "robot_io.forward.retry_stopped"` |
| L11 (shutdown) | умолчание; J1 всегда BUSY; тест дожидается 2-го запроса и зовёт `plugin.shutdown(ctx)` из своего потока, `stop` не взведён; в конце тест взводит `stop` и ждёт выход потока | `jobs_dropped == 1` не позже 0,3 с после возврата `shutdown`; новых запросов после него нет; `jobs_forwarded + jobs_dropped == 1`; инцидент `in_flight_at_stop` ровно один; `last_dropped_job == "буква 'А', ячейка 1: останов во время повторов"`; `forward_ok == False`; `hub_errors == 0`; ровно одна запись `services.incidents` с `context == "robot_io.forward.retry_stopped"` |
| L12 | ответ STOPPING | запрос один; `jobs_dropped == 1`; `hub_errors == 1`; `hub_busy_retries == 0`; `jobs_preempted == 0` |
| L13 | `request` бросает исключение | как сегодня: запрос один; `hub_busy_retries == 0`; `jobs_dropped == 1`; `hub_errors == 1`; `last_error` — текст исключения; один инцидент `context == "robot_io.forward"` |
| L14 (лимит живьём) | умолчание; J1 всегда BUSY; после 2-го запроса тест пишет `plugin._reg.hub_busy_retry_limit = 0` | запросов ровно 2; `jobs_dropped == 1`; `hub_errors == 1`; `last_dropped_job == "<подпись>: executor_busy"` |

REDS (выведено чтением кода до правки, не прогоном): L1–L4, L6, L7, L9–L11 красные по поведению (повторов нет, `preempted`
считается как `hub_errors`). **L5, L8, L12, L13 читают `hub_busy_retries` и `hub_busy_retry_limit`, которых до правки нет:
красные по отсутствию поля** (L14 красный так же: запись лимита в регистр на старом коде невозможна без новой записи; сторожа у неё нет) (`AttributeError`; запись лимита в регистр — ошибка валидации). Сторож поведения для этих
четырёх — те же строки без `hub_busy_retries`, `jobs_preempted` и записи лимита: они зелёные до правки и остаются
зелёными после. Исполнитель показывает оба прогона: красный на старом коде, зелёный на новом.

Инъекции (предсказать до прогона; исполнитель делает патчи, лид даёт предсказание):

| Инъекция | Красная строка |
|---|---|
| возвращать задание в хвост очереди | L1 и L2 |
| `pop` `_command`/`_label` внутри цикла повторов (второй запрос уйдёт как `robot_enqueue_job`) | L3 |
| повторять `preempted` | L4 |
| счёт повторов вынести в поле экземпляра без обнуления | L6 |
| повторять по сроку | L8 |
| не проверять `pause_event` в ожидании | L9 |
| не проверять `stop_event` в ожидании | L10 (выход ≈0,15 с после `stop.set()` и третий запрос) |
| не проверять `_closed` в ожидании | L11 |
| повторять любой отказ | L4, L8, L12 (поправка: предсказание лида «только L12» неверно — `preempted` и срок тоже повторились бы) |
| пауза 1 с вместо 0,2 с | L2 (`dt ≤ 0,7`) и L7 (`t ≤ 8,0`; нижние границы «не меньше» 1 с пропускают) |
| умолчание 10 вместо 25 | L7 |
| повтор считается в `hub_errors` | L2, L6, L7 (там `hub_errors` 0, 1, 1 — вырос бы) |
| лимит 0 читается как умолчание (`or 25`) | L5 |
| убрать `hub_busy_retries` и `jobs_preempted` из payload `_publish_state` | L2, L4 |
| публиковать state на каждом повторе | L2 (число публикаций 2) |
| лимит читается один раз на задание | L14 |
| поймать исключение из `request` и повторять | L13 |

Для L7 красный по сроку `join` (поток не завершился за 15 с) тоже красный: при паузе 1 с L7 идёт 25 с.

Хазард-тесты исполнителя (файл `test_robot_io_hub_busy.py`): клиент исчезает между повторами (`_VanishingClientPlugin` +
BUSY — повторы идут тем же клиентом); `process()` во время повторов при полной очереди (вытеснение как сегодня, задание в
руках цело); `shutdown` дважды во время повторов (одна потеря, один инцидент).

TESTS:
- `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh light <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short Plugins/io/robot_io/tests`
- каталожный тест (тяжёлый): тот же вызов с `medium` и путём `multiprocess_prototype/frontend/forms/tests/test_catalog_kind_roundtrip.py`

OUT OF SCOPE: хаб и потолки очереди (`base.yaml` не менять); `DeviceHubClient`; `robot_draw` теряет те же отказы тихо
(`Plugins/io/robot_draw/plugin.py:256-330`) — отдельная задача.

## TRAPS

  - Очередь отправителя — `deque(maxlen=…)`: `appendleft` в полную очередь молча выбрасывает самое новое задание;
    поэтому задание на повторе в очередь не возвращается (Д8).
  - `stop_event` приходит ПОСЛЕ хука и до `shutdown`; `shutdown` его не взводит. Ожидание повтора слушает оба сигнала (Д7, Д8).
  - `time.sleep(0.2)` в повторе не слышит `stop_event`: ожидание только через `stop_event.wait(срез)`.
  - Подпись потери при останове брать из локальной `label` задания в руках. `_report_dropped(job, …)` (`plugin.py:225-227`)
    строит её из `job`, где `_command` и `_label` уже вынуты, и выйдет «robot_enqueue_job».
  - `self._client` перечитывать между повторами нельзя: `shutdown` обнуляет его из другого потока (S6).
  - `_in_flight` снимает только учёт (`_count_dropped`, `_count_forwarded`) и страховка в `_forwarder_loop`; на повторе он
    остаётся взведённым.

## Пересечения

`Plugins/io/robot_io/plugin.py` правит и журнал 4.2 (`plans/2026-11-27_journal-unified-service/tasks/4.2.md:16`,
[BLOCKED] до слияния Р2). Порядок: RIO1 → 4.2; строка добавлена в `design.md` §3 (таблица владения). 4.2 кладёт
`job_id`/`origin` в аргументы запроса — L3 это учитывает.

НЕ ПРОВЕРЕНО: отвергает ли робот задание, деталь которого за время повторов уже вышла из рабочей зоны (лента идёт).
Ни на симуляторе, ни на железе не смотрели.

## Перед стартом: что уже есть в main (журнал, влито 69afd102b, сообщено 2026-12-06)

Реализатор читает до первой правки (RIO1 расширяет путь останова, а не заменяет его):
- `a1f2c2ceb` — останов не теряет задания молча, счётчики под замком (главный); `4d61a8c5a` — потеря громкая (health-строка и `jobs_dropped`); `6670a600f` — поздняя публикация state не затирает новую.
- Код: `Plugins/io/robot_io/plugin.py` (останов около строк 120–145, потери 190–220, публикация state около 400), `Plugins/io/robot_draw/plugin.py` (те же счётчики).
- Тесты пути останова: `Plugins/io/robot_io/tests/test_stop_accounting_{blind,hazards}.py`, `test_publish_lock_hazards.py`, `test_publish_order_blind.py`, `test_loud_drops.py`; `Plugins/io/robot_draw/tests/test_draw_counters_{blind,hazards}.py`.
- Не закрыто у журнала: задания во время `pre_stop` всё ещё уходят; таймаут считается потерей, хотя хаб мог выполнить задание; `robot_draw` теряет задания тихо.
- Решение лида: задание на повторе воркер держит в руках, `preempted` считается и в `jobs_dropped`. Счётчик `jobs_dropped` общий, второго счётчика потерь не заводить; `jobs_preempted` — только подсчёт части.

## Открытое

1. **Единицы регистра — повторы или секунды.** Владелец сказал «срок около 5 с», регистр хранит число повторов
   (≈0,2 с на повтор). Если владелец хочет секунды — решать до RED. Вопрос владельцу.
2. **Предел возраста задания в руках.** Предела нет (как в `deque` сегодня): при паузе плагина и при 25 повторах задание
   старого кадра может уйти на робот позже, чем деталь вышла из зоны. Вопрос владельцу.
3. **Каталожный тест не прогонялся.** Красный `test_catalog_kind_roundtrip.py:76` выведен чтением; три строки в
   `catalog_register_fields.txt` проверяет исполнитель прогоном через `medium`.
4. **Порядок stop → shutdown** взят из `process_module/DECISIONS.md:4270`; живым процессом не проверен. L10 и L11
   проверяют оба сигнала по отдельности, а не порядок.
5. **Заметка для `reviewer(concurrency)`.** Не раскачает ли health-запись по `preempted` (Д4) на каждом «Стоп»
   выключатель health (breaker) — проверить в ревью. Там же: в L11 одна потеря даёт две записи — `in_flight_at_stop`
   от `shutdown` и `retry_stopped` от форвардера (решение лида 2026-12-06 это допускает; счёт один).
6. **Границы времени выбраны автором задания:** 0,15 с после снятия паузы (L9), `0,18 ≤ dt ≤ 0,7` (L2), `4,9 ≤ t ≤ 8,0`
   (L7), Timer 0,05 с (L10). Красные для L9–L11 на старом коде выведены чтением кода, не прогоном.
7. **Ключ `hub_busy_retry_limit` в YAML рецепта.** `RobotIoPluginConfig` (`config.py`, не в FILES) знает только `device_id`;
   принимает ли он новый ключ из рецепта — не проверено. В тестах ключ идёт через `ctx.config` прямо в регистр.
8. **Форма ответов `preempted`, `system_stopping`, TIMEOUT** сверена чтением `_normalize_response`, не прогоном; живой IPC
   не запускался.
