# F1t — итог исполнителя: `device_safe_stop_all` в шаге «Стоп»

Ветка `feat/f1t-impl` (дерево `.claude/worktrees/f1t-dev`), база `0b6640426`. Все числа ниже — из моих прогонов
(логи: `docs/reports/kimi-2026-12-04/servo/logs/F1t-*.log`). Прогоны через `scripts/machine_gate.sh`, python —
`.venv` главного дерева, `PYTHONPATH` = корень дерева; проверка пути импорта:
`...\.claude\worktrees\f1t-dev\multiprocess_framework\__init__.py`.

## Что сделано

- `Services/device_hub/manager.py`: `DeviceManager.safe_stop_all(timeout_s=30.0, *, stopped, should_stop)`.
  Каждому подключённому прибору свой поток, один общий срок, итог каждого в ответе. Запуск потоков и ожидание до
  срока — один метод `_run_threads`, его же теперь зовёт `pause_all` (поведение паузы прежнее). Свой учёт идущих
  вызовов: `_pause_inflight` не трогается; идущий `safe_stop` драйвера второй раз не зовётся — следующий вызов ждёт
  его итог до своего срока. Нет `spawn` или он отказал — драйвер не зовётся, запись `device.safe_stop.error`.
- `Plugins/hub/device_hub/plugin.py`: команда `device_safe_stop_all` (`device_stop`, `targets: all`,
  `preempts: device_io`, `expects_full_message`), сторож исполнителя раньше чтения `message["data"]`, имя в проверке
  защиты СТОП.
- Framework (`process_module/plugins/base.py`): `expects_full_message` в белом списке опций хука и в запасной
  регистрации (вместе с `metadata`).
- `system.yaml`: шаг `pre_stop` -> `{process: devices, command: device_safe_stop_all, args: {}, timeout_s: 35}`.
- Литералы чужих тестов (77 -> 78 команд, 18 -> 19 `cmd_*`, 11 -> 12 `cmd_device_*`, 78 -> 79 у наследника,
  `_SCANNED_FILES` 96 -> 98), шаг в тестах конфига и запуска, два снимка сборки (перегенерированы, по 2 строки).
- Документы: ADR-PH-007 (`Plugins/hub/device_hub/DECISIONS.md`), дописка к ADR-PM-056, README process_module,
  README конфига, README хаба (команда, ответ, «что видит оператор»).

Коммиты: `32c3e8eaa` (слепая приёмка, cherry-pick), `efc4d3a90` (мои тесты, RED), `8af8f3245` (код),
`31909f996` (литералы и снимки), `d84c59f3c` (предсказания до прогона), затем коммит документов (ADR, README) и
коммит этого отчёта с логами.

## Прогоны

| Что | Команда (суть) | Итог |
|---|---|---|
| Мои тесты до кода | `test_safe_stop_all.py` | 38 failed, 1 passed (39 собрано); причины: нет `safe_stop_all`, нет команды, шаг в `system.yaml` |
| Framework до кода | `test_plugin_command_options.py` | 2 failed, 8 passed |
| Мои + слепые после кода | `test_safe_stop_all.py` + `test_safe_stop_all_blind_acceptance.py` | 84 passed in 16.75s (39 + 45) |
| Framework после кода | `test_plugin_command_options.py` | 10 passed |
| Чужие литералы до правки | 7 файлов из FILES 6-12 | 15 failed, 171 passed |
| Чужие литералы после правки | те же 7 + `test_build_characterization.py` | 190 passed |
| Снимки сборки | `UPDATE_BUILD_SNAPSHOTS=1 ... test_build_characterization.py` | 2 passed, 2 skipped; дифф — 4 строки `robot_park_all` -> `device_safe_stop_all` |
| Опции команд framework | `test_plugin_command_options.py`, `..._acceptance.py`, `test_plugin_preempt_options.py` | 20 passed |
| Вся папка тестов хаба | `Plugins/hub/device_hub/tests` (medium) | 1 failed, 730 passed in 349.46s — красный ниже, файл вне FILES, не правил |
| command_module | 14 файлов `command_module/tests/test_*.py` по именам (папкой шлюз поднял класс до heavy и отказал, exit 75) | 171 passed in 7.00s |
| После всех инъекций | мои + слепые | 84 passed in 15.93s |

Красных по времени на загруженной машине в моих прогонах не было.

## Инъекции: предсказано / наблюдено

Каждая — одна правка, один прогон через шлюз (слепой файл + мой, 84 собрано; для i8, i9 ещё framework-файл, 10
собрано), возврат обычной правкой, `git diff --quiet` после возврата — чисто. Прогоны делал помощник (Haiku) по моим
точным правкам; решающие строки логов i3, i9, i11 и итог «restored» я прочёл сам.

| # | Инъекция | Предсказано лидом | Наблюдено | Совпало |
|---|---|---|---|---|
| i1 | только роботы v2 | п.1 (g1), п.2 | 23 failed: слепые п.1 (литералы, общий срок x2), п.2, п.6 (g1 `close`) + 18 моих (мои тесты менеджера берут протокол `""`) | да, шире |
| i2 | ожидание без общего срока | «< 1,5 с», литералы п.1, поздний итог | 11 failed: все три + срез срока при остановке хаба, пауза после ответа, WARNING на прибор | да, шире |
| i3 | не спрашивать `stopped` | T1, T2, «stopped бросает», WARNING на прибор; T3 зелёный | 10 failed: ровно эти слепые + мои `total_status`, t1, t2, исключение `stopped`, обрыв связи, WARNING; T3 зелёный (и слепой, и мой) | да |
| i4 | общий `_pause_inflight` | пауза рядом с висящим `safe_stop` | 6 failed: слепой п.5 x2, мои: пауза, `_pause_inflight` не трогается, safe_stop при висящей паузе, два вызова сразу | да |
| i5 | итог только по `error` | T1, T2, WARNING на прибор | 7 failed: слепые T1, T2, WARNING + мои `total_status`, t1, t2, WARNING | да |
| i6 | без `expects_full_message` в опциях плагина | T1, T2, T3 и большинство командных | 39 failed, в том числе T1-T3 | да |
| i7 | без сторожа исполнителя | п.8 и мой тест без исполнителя | 2 failed: ровно эти | да |
| i8 | ключ убран из `_COMMAND_OPTION_KEYS` | семья i6 + framework-тест опции | хаб 40 failed (семья i6 + слепой п.9: строка ERROR при регистрации); framework 2 failed — оба новых теста | почти: красный и тест запасной регистрации (ключ отсекается белым списком раньше) |
| i9 | запасная регистрация теряет ключ | только framework-тест запасной регистрации | хаб 84 passed; framework 1 failed — этот тест | да |
| i10 | приборы по очереди, без потоков | параллельность и «< 1,5 с» | 17 failed: обе + отказ/отсутствие `spawn`, два вызова сразу, поздний итог, t1, срез срока, WARNING | да, шире |
| i11 | при отказе `spawn` звать драйвер в этом потоке | только мой тест отказа `spawn` | 2 failed: тест отказа `spawn` И тест «нет `spawn`» | **нет** |

Расхождение i11 (находка, тесты не подгонял): «нет `spawn`» и «`spawn` отказал» идут одним путём `refused` в
`_run_threads`, поэтому инъекция задевает оба. Оба теста проверяют одно правило Д1а («нет `spawn` или `spawn`
отказал -> драйвер не зовётся»). Расхождение i8 — того же рода: ключ, отсечённый белым списком, не доходит и до
запасной регистрации.

## Что видит оператор (записано в `Services/device_hub/README.md`, поведение F1t не меняет)

- Робот не дошёл к сроку, `refused`, `park_failed`: проход паузы шлёт `stop SOFT` и отменяет park. Замер на sim v2
  (3 из 3): park принят без тика -> домой не едет; ход домой уже идёт -> доезжает, серво остаётся включённым. На
  настоящем роботе не проверено (стенд S1).
- До задачи N7 на экране нет сообщения «робот не дошёл домой», только WARNING в журнале.
- Робот без связи при «Стоп» — не ошибка: его нет в ответе.

## Что оставил открытым

- **Красный вне FILES (вопрос лиду).** `Plugins/hub/device_hub/tests/test_robot_v2_commands.py::
  test_descriptions_go_with_registration_refusal_only_logged`: тест собирает описания всех команд с `metadata` и
  исключает только ручную `robot_park_all` (строка 259: `name != "robot_park_all"`); новая ручная команда
  `device_safe_stop_all` тоже несёт описание, поэтому множество больше на одну запись. Ошибка из лога:
  `Left contains 1 more item: {'device_safe_stop_all': 'Безопасная остановка всех подключённых приборов параллельно
  {timeout_s?}; ответ — итог каждого'}`. Код верен (описание задано Д2); нужна правка литерала теста — исключить и
  `device_safe_stop_all`. Файла нет в FILES (список чужих литералов получен поиском) — не правил, жду решения.

- `docs/contracts/CAPABILITIES.md` / `.yaml` не перегенерированы. Генератор — `python -m backend_ctl.dump_capabilities`;
  он читает живой бэкенд (`--port`, harness по рецепту), а стенд в этой задаче запрещён. Ожидаемый дрейф — одна новая
  строка `device_safe_stop_all` у процесса `devices`; live-тест `backend_ctl/tests/test_capabilities.py` его покажет.
  Нужен прогон у лида в окне.
- `python -m scripts.sync` после правки `DECISIONS.md` не запускал: он пишет `multiprocess_framework/DECISIONS.md`,
  файла нет в FILES.
- Номер ADR: спека говорит «ADR-DH в `Plugins/hub/device_hub/DECISIONS.md`», а этот файл нумерует `ADR-PH-*`.
  Записал `ADR-PH-007`. Если нужен `ADR-DH-*` в `Services/device_hub/DECISIONS.md` — это файл вне FILES.
- Решение исполнителя, которое должен посмотреть ревьюер: второй вызов `safe_stop_all`, пока `safe_stop` того же
  драйвера ещё идёт, драйвер не зовёт, а ждёт итог первого вызова до своего срока. Итог первого вызова получен со
  сроком первого: второй может получить `device.safe_stop.deadline` от драйвера раньше своего срока. Плюс — повторное
  «Стоп» не плодит потоки на зависшем драйвере.
- `is_connected`, бросивший исключение, — запись `error` `device.safe_stop.error` (спека этот случай не называет).
- Порядок проверок как в тексте Д1: сначала `timeout_s`, потом `should_stop` (у `robot_park_all` наоборот). При обоих
  отказах сразу ответ — про `timeout_s`. Тестом не закреплено.
- Висящий поток закрывается остатком срока (около 0) — область сообщает «поток не вышел за срок» (как у `pause_all`).
  Отчёт области в health тестами F1t не проверен.
- Имя теста `test_device_hub_plugin_has_77_commands_59_generated` теперь проверяет 78 — имя не менял.
- На настоящем роботе не проверено (стенд S1): доезжает ли ход домой после `stop SOFT`.
- Предупреждения `doc-size-guard` о размере README и DECISIONS — старые, файлы не делил (вне задачи).
- `sentrux check .` не запускал: новых импортов между слоями нет (менеджер берёт `SAFE_STOP_CODES` из своего
  `spi.py`, плагин — прежние импорты).
