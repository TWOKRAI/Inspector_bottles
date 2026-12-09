# RIO1: отчёт исполнителя (2026-12-06)

Ветка `feat/rio1-impl` (от main + слепые тесты `479c037f2`). Дерево: `.claude/worktrees/rio1-dev`. Не pushed.
Прогонов через `machine_gate.sh light claude-rio1-dev`, Python главного `.venv`, `PYTHONPATH=<корень дерева>`.
Проверка пути импорта из каталога pytest: `multiprocess_framework/__init__.py` и `Plugins/io/robot_io/plugin.py` лежат
внутри `.claude/worktrees/rio1-dev`.

## Что сделано по Д1–Д9

| Д | Сделано | Где |
|---|---|---|
| Д1 | `_forward_job` держит задание в руках: `pop` `_command`/`_label` и чтение клиента один раз до цикла `while True`; повтор тем же клиентом, командой и аргументами; в `deque` не кладётся; `_in_flight` взведён всё время; на повторе `jobs_dropped`, `hub_errors`, health не растут | `plugin.py` `_forward_job` |
| Д2 | регистр `hub_busy_retry_limit` (25, `min=0`, `max=300`, `info` с «≈0,2 с на повтор»); лимит читается живьём в условии повтора; счёт повторов — локальная `retries` | `registers.py`, `plugin.py` |
| Д3 | лимит исчерпан -> прежняя ветка отказа (`hub_errors`, `last_error`, `refused`, одна публикация) | `plugin.py` |
| Д4 | `preempted`: `_count_dropped(preempted=True)` (`jobs_dropped` и `jobs_preempted` одной секцией замка), `hub_errors`/`last_error` не трогаются, один инцидент `robot_io.forward.preempted`, `last_dropped_job`, `forward_ok=False`, одна публикация | `plugin.py` |
| Д5, Д6 | срок (нет ключа `error`), `system_stopping`, прочие отказы и исключение идут прежней веткой, без повтора | `plugin.py` |
| Д7 | `_BUSY_RETRY_PAUSE_S = 0.2` рядом с `_FORWARDER_POLL_S`; `_wait_to_retry`: срезы `stop_event.wait(≤0,02)` по монотонному дедлайну; пока `pause_event` взведён — запросов нет, дедлайн не растёт; выход по `stop_event` и по `_closed` | `plugin.py` |
| Д8 | `_stopping` читает `_closed` под `_deque_lock` и `stop_event`; останов во время повторов: запрос не шлётся, `_count_dropped()`, `_report_dropped_as(label, ...)` с подписью из локальной `label`, context `retry_stopped`, одна публикация; `_client` между повторами не перечитывается; `shutdown` не менялся | `plugin.py` |
| Д9 | `jobs_preempted` и `hub_busy_retries` — `readonly=True`, 0; оба в payload `_publish_state` (по итогу задания) | `registers.py`, `plugin.py` |
| FILES п.5 | три строки `robot_io.*` в `catalog_register_fields.txt` (CRLF сохранён) | снимок |

`_forward_job` получил параметры `(job, stop_event, pause_event)`; вызовов вне `plugin.py` нет (проверено `git grep -F`).
`_report_dropped` разложен: `_report_dropped(job, ...)` зовёт новый `_report_dropped_as(label, ...)`.

## RED -> GREEN: слепые тесты (38)

Старый код (`479c037f2`), два прогона подряд: `30 failed, 8 passed` (18,27 с) и `30 failed, 8 passed` (15,91 с):
совпало с отчётом тестера. Новый код, два прогона подряд: `38 passed` (19,03 с) и `38 passed` (18,62 с).

| L | Тесты | Старый | Новый |
|---|---|---|---|
| L1 | вердикт + сторож | красный / зелёный | зелёные |
| L2 | 7 фасетов | красные | зелёные |
| L3а, L3б | основные + 2 сторожа | красные / зелёные | зелёные |
| L4 | 3 основных + сторож | красные / зелёный | зелёные |
| L5 | лимит 0 (+сторож), 3 значения из config | красные / зелёный | зелёные |
| L6 | 2 | красные | зелёные |
| L7 | 2 + регистр-умолчание | красные | зелёные |
| L8, L12, L13 | основные + сторожа | красные (по полю) / зелёные | зелёные |
| L9, L10, L11, L14 | по 1 | красные | зелёные |
| проводка `test_wire_*` | 1 | красный | зелёный |

Каталожный тест `test_catalog_kind_roundtrip.py` (medium, шлюз пропустил без окна, `rc=0`): со старым снимком красный
(`появились ['robot_io.hub_busy_retries', 'robot_io.hub_busy_retry_limit', 'robot_io.jobs_preempted'], ... было 572,
стало 575`), с тремя строками `1 passed` (8,44 с).

## Хазард-тесты (`test_robot_io_hub_busy.py`, 11)

Два прогона подряд: `11 passed` (5,47 и 5,58 с). Исчезающий клиент между повторами; `process()` в полную очередь на 2
во время повторов (вытеснен J2, J1 цел, порядок J1, J3, J4); `shutdown` дважды; `shutdown` и `stop` при взведённой
паузе в ожидании; подпись останова у возврата; лимит поднят на ходу; границы регистра 0..300.

## Регресс по файлам (light)

`test_stop_accounting_{blind,hazards}`, `test_loud_drops`, `test_c104_*` (2), `test_publish_lock_hazards`,
`test_publish_order_blind`, `test_p6_blind_acceptance`, `test_robot_io_plugin`, `Plugins/hub/device_hub/tests/test_t55_plugins_v2_acceptance.py`:
`87 passed` (23,11 с). `ruff check` и `ruff format --check` по `plugin.py`, `registers.py`, файлу хазардов — чисто.

## Коммиты

1. реализация (`plugin.py`, `registers.py`, снимок каталога); 2. хазард-тесты; 3. предсказания и этот отчёт.
SHA — `git log --oneline -3` в ветке. Предсказания: `docs/reports/2026-12-06_rio1-injection-predictions.md`.
Прогонщик (вне репозитория): `scratchpad/rio1/inj.py`, `rio1-matrix.sh`; матрица не гонялась.

## Решения, принятые исполнителем (DESIGN молчит)

- `hub_busy_retries` растёт, когда повтор действительно уходит (после ожидания и проверки останова), а не в момент
  решения: повтор, прерванный остановом, не считается.
- После `preempted` `_last_was_error` не взводится: следующий `ok` не пишет «hub восстановлен» (хаб не падал).
- В `_forwarder_loop` внешние `time.sleep` не менялись (вне Д7: речь о вложенном ожидании).

## Что оставил открытым/ненадёжным

- **Матрица инъекций не гонялась** (по заданию). Предсказания — чтением; части я не уверен: I1 для L10/L11, H6 для
  Z-stop-pause (граница 0,1 с), H1 для S6 из `test_stop_accounting_blind.py`.
- **Регистр после отказа записи.** Присваивание `hub_busy_retry_limit = 301` или `-1` бросает `ValidationError`, но значение
  в регистре остаётся (воспроизведено; то же у старого поля `forward_deque_maxlen = 0`). Дефект фреймворка, не RIO1:
  в этом случае `301` даёт 301 повтор, `-1` — ни одного. Хазард-тест границ проверяет только исключение.
- **Окно гонки останова.** `shutdown` между проверкой `_stopping` и вызовом `request` отпускает один запрос после
  `shutdown` (как и сегодня для первой отправки); замка на время запроса нет. Не воспроизведено, только прочитано.
- **Ключ в YAML рецепта** (`hub_busy_retry_limit` в `RobotIoPluginConfig`, `config.py` не в FILES): не проверено;
  тесты кладут его в `ctx.config`. Открытое п.7 задания остаётся.
- **Временные границы** слепых тестов (L9 0,15 с, L10 0,1 с, L11 0,3 с, L2 0,18–0,7 с) прогонялись дважды на
  незагруженной машине; под нагрузкой не проверены (таймер Windows ~15,6 мс).
- **Тесты зависят от приватных имён:** `plugin._reg`, `plugin._client`, `plugin._forwarder_loop`, `plugin._deque` (слепой
  файл и хазарды), имя воркера `job_forwarder` (проводка), `RobotIoRegisters.hub_busy_retry_limit` (имя принято).
  Хазард `Z-full` зависит от `forward_deque_maxlen` из `config`.
- **Не проверено вовсе:** живой IPC и форма ответов `preempted`/`system_stopping`/срок (сверены чтением в задании);
  будет ли робот отвергать задание, деталь которого ушла из зоны, пока оно ждало (открытое п.2 задания); нет предела
  возраста задания в руках; GUI форма регистра (`sentrux check .`, qt-mcp не запускались — слой plugins, UI не менялся).
- Тема коммита реализации 75 символов (> 72, предупреждение pre-commit, не отказ).
- memory hits: `search.py robot_io hub busy retry forwarder --module robot_io` -> none.

## Круг 2 (ревью concurrency, итерация 1 из 2)

Продуктовый код не менялся (`plugin.py`, `registers.py`, `client.py` — без правок; инъекции откатывались `inj.py revert`).
Правки: `test_robot_io_hub_busy.py` (+9 тестов, 20 всего), предсказания, `docs/claude/OPEN_QUESTIONS.md`.

| Пункт ревью | Что сделано | Инъекция: предсказано / наблюдено |
|---|---|---|
| 1 (блокер) | `test_real_client_busy_envelope_is_retried_and_counted`, `test_real_client_preempted_envelope_is_lost_loudly_not_as_hub_error`: настоящий `DeviceHubClient`, фальшивый `router_manager` отдаёт конверт `{"type":"response",…,"success":False,"result":{"success":False,"error":…}}`. Литералы: busy, busy, ok -> запросов 3, `jobs_forwarded` 1, `jobs_dropped` 0, `hub_busy_retries` 2, `hub_errors` 0; preempted -> 1 запрос, `jobs_dropped` 1, `jobs_preempted` 1, `hub_errors` 0, один инцидент | I18 (`_normalize_response` не разворачивает `result`): красные ровно эти два; остальные 18 зелёные (слепое пятно слепого файла) |
| 2 (B) | `test_retry_interrupted_by_stop_is_not_counted_as_retry` | I19: красный он один |
| 2 (J) | `test_preempted_incident_carries_device_id_hub_message_and_job` (литералы `robot_main`, `preempted`, подпись укладки; `_Services` теперь хранит `payloads`) | I20, I21: красный он один |
| 2 (H) | `test_next_ok_after_preempted_does_not_log_hub_recovered` + контроль перехвата `test_next_ok_after_refusal_logs_hub_recovered_once` (`log_info` фейка записывается, после обычного отказа строка пишется один раз) | I22: красный первый, контроль зелёный |
| 3 | `test_retry_limit_info_names_the_pause_and_bounds` (`info` содержит «≈0,2 с на повтор», min 0, max 300, не `readonly`); `test_retry_counters_are_readonly_with_zero_default[hub_busy_retries, jobs_preempted]` (метаданные `FieldMeta` из `model_fields`) | I23, I24, I25: красный ровно свой тест |
| 4 | четыре пункта в конец `docs/claude/OPEN_QUESTIONS.md` (дефект отката записи, breaker `robot_io`, единицы лимита, предел возраста задания) | — |

Предсказания записаны до прогона (`docs/reports/2026-12-06_rio1-injection-predictions.md`, раздел «Круг 2», затем
абзац «Наблюдено»): расхождений предсказано/наблюдено нет, все 8 совпали. Инъекции гонялись по одному, light, только по
файлу хазардов.

Прогоны (light, `-p no:cacheprovider`): слепой RIO1 `38 passed` (19,25 с) и `38 passed` (19,02 с); хазарды `20 passed`
(7,43 с) и `20 passed` (7,58 с); регресс останова журнала и соседних файлов (те же десять файлов, что в круге 1)
`87 passed` (22,48 с). `ruff check` и `ruff format --check` по `Plugins/io/robot_io` и файлу хазардов — чисто.

### Что оставил открытым
- Тест с настоящим клиентом прогоняет конверт формы `reply_to_request`, собранный вручную по чтению
  `router_manager.py` и `_normalize_response`; живой IPC не запускался (форму сверял ревьюер, не я прогоном).
- Контроль H доказывает, что перехват `log_info` работает, но проверяет только текст «RobotIoPlugin: hub восстановлен»:
  правка текста строки в плагине сделает зелёным тест `..._does_not_log_hub_recovered` (отрицательный ассерт), красным её
  сделает только контроль.
- `FieldMeta`-тесты регистра зависят от внутреннего устройства `model_fields[...].metadata` (поиск `FieldMeta` по типу).
- Дефект отката записи в регистр и breaker не чинились (вне FILES), оформлены в `OPEN_QUESTIONS.md`; хазард границ
  по-прежнему проверяет исключение, не откат.
- Матрица целиком в круге 2 не гонялась (только I18–I25 по файлу хазардов); I1–I17 и H1–H6 — результаты лида в `a4aea4442`.
- Окно гонки останова между `_stopping` и `request`, ключ в YAML рецепта и временные границы под нагрузкой — как в круге 1.
