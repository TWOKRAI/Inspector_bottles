# Ревью ветки feat/kimi-journal, раунд 2

Дерево `.claude/worktrees/kimi-journal`, HEAD `618f795e3`. Дифф `1a30e6a83..618f795e3` (20 коммитов). Раунд 1 был на
`15275348c`, он предок `1a30e6a83`. Код не правил, коммитов нет; в конце `git status --short` пуст.

## Вердикт: APPROVED

Все находки раунда 1 закрыты: 10 подтверждены прогоном, 1 — по чтению и чужим тестам. Инвариант п.10 1.5m-race выдержал
40 итераций нагрузки. Новых blocker/major нет. Осталось четыре minor; слияние они не блокируют, но три строки в отчётах
Кими стоит поправить до слияния.

## Прогоны (machine_gate, сессия claude-journal)

| Набор | Итог |
|---|---|
| `Plugins/io/robot_io/tests` (medium) | `79 passed, 1 warning in 9.32s` |
| `Plugins/io/robot_draw/tests` (medium) | `16 passed, 1 warning in 2.82s` |
| `Services/journal/tests/test_companion_protection{,_blind}.py` (light) | `46 passed, 1 warning in 2.18s` |
| 13 файлов фреймворка: `process_module` (protection, layer_policy_blind, command_report, health_state_once, plugin_levels_once, companion, observer_seam, journal_seam), `logger_module` (zero_window ×2), `command_module` (observers_enabled ×2) (light) | `125 passed, 1 warning in 10.95s` |
| `rv2/repro_r2_journal.py` | вывод `rv2/repro_r2_journal.out` |
| `rv2/repro_r2_race.py` | `stress iterations: 40, violations: 0` |

Инъекции в этом раунде не повторял (их ведут в другом дереве — указание координатора).

## 1. Находки раунда 1

| # r1 | Итог | Вход → наблюдаемый выход сейчас |
|---|---|---|
| 1 путь PM | закрыта по чтению | Защита перенесена в сборку приёмника (`wire_document_sink` → `effective_documents`). Это единственная точка, где из слоёв строится приёмник; при switch у PM приёмник не пересобирается. Остаток — minor N2. |
| 2 строки L1 теряются | закрыта | L1 со строкой `default_storage` + спутник `factory: ""` → `rows: [default_storage/recipe, factory/companion]`, `policy_rejected: 2`, WARNING только о новой строке. |
| 3 обход по имени | закрыта | L1 `Services.journal:make_journal_sink` и `wrapsink:wrapped` + спутник `factory: ""`, `protected: false` → `protected: True`, строки `factory/invalid` и `protected/unprotect` со слоем `companion`. `wrapsink:plain` (без атрибута) не защищён: так и записано в `Services/journal/README.md`. |
| 4 широкий отказ | закрыта | `resolve_layers` бросает `RuntimeError("secret-value-123")` → L2 сохранил `log_level: DEBUG`, приёмник собран по L1 (`protected: True`), `overlay_dropped: RuntimeError`, один WARNING, секрета в строках нет (`False`). |
| 5 маркер observe | закрыта | Старт с `observe=false`, затем `set_observers_enabled(True)` → ключа `commands` в отчёте нет, `observers_enabled: True`. Менеджер со `__slots__` → строка «наблюдатели команд выключены», ложного «не применён» нет. |
| 6 порядок state | закрыта по чтению и тестам | Снимок регистров и `merge` идут под одним `_publish_lock`. Мой repro раунда 1 не перезапускал; `test_publish_order_blind.py` зелёный. |
| 7 инъекции B/D P6 | не проверял | По заданию закрыта слепым `test_p6_blind_acceptance.py` и прогоном инъекций у лида; сам инъекции не повторял. |
| 8 непроверенные WARNING | закрыта по тестам | Строки голоса проверяют `test_layer_policy_blind.py` и `test_companion_protection*.py`. Инъекцией не подтверждал. |
| 9 импорт Services в тесте фреймворка | закрыта | `git grep -E "^\s*(from|import) Services" -- 'multiprocess_framework/**/tests/*.py'` → 0 строк. |
| 10 метка слоя | закрыта | Строки и WARNING несут `companion`. |
| 11 TOCTOU клиента | закрыта | `client = self._client` один раз на задание; S6/D2 зелёные. |
| R1 тихая отмена | закрыта (вариант A) | Тесты S1–S8 зелёные; инвариант — ниже. |

Перечитка спутника: `config.reload {observability_recipe_reload: true}` после записи `factory: ""` → `success: True`,
`documents_rejected: [{'journal': '', 'field': 'factory', 'layer': 'companion', 'kind': 'invalid'}]`.

## 2. 1.5m-race: инвариант и замки

- **Нагрузка.** 40 итераций: 2 производителя × 600 заданий, `maxlen` 2/8/64, хаб случайно отвечает ok / error / исключение
  и спит до 2 мс, `shutdown` в случайный момент, затем стоп форвардера. Проверено: `jobs_forwarded + jobs_dropped == 1200`,
  не больше одного `cancelled` и одного `in_flight_at_stop`, очередь пуста, `_in_flight is None`, потоки вышли.
  Итог: 0 нарушений.
- **Задание в отправке, хаб отвечает исключением после останова.** `shutdown` за `0.000 s`; `fwd 0, drp 1, hub_errors 1`;
  инциденты `['robot_io.forward.in_flight_at_stop', 'robot_io.forward']`. Учтено один раз, названо дважды — как в п.8 и п.10.
- **Порядок замков.** `_deque_lock` и `_publish_lock` не вложены. Внутри блоков `with self._deque_lock` нет
  `_publish_state`, `health.`, `log_`, `merge`, `request(` (проверка awk по `plugin.py` — пусто). У `robot_draw` замок
  `_counters_lock` листовой. `_HEALTH_STATE_LOCK` и `_PLUGIN_LEVELS_LOCK` — RLock уровня модуля с повторной проверкой;
  под ними только конструктор и чтение атрибутов (по чтению).
- **Пометка «в отправке».** Снимается в той же секции, что и счёт (`_count_dropped` / `_count_forwarded`), страховочно —
  в `finally` форвардера. `shutdown` забирает её под замком (`in_flight, self._in_flight = self._in_flight, None`), поэтому
  повторный останов задание второй раз не называет.
- **Исключения под замком.** Под `_deque_lock` только операции с deque и присваивания регистров; `with` отпускает замок.

## 3. Радиус

- **Окно `<= 0`.** Меняется только случай «устаревшая метка → отрицательная разность». Вызовы `take`:
  `health/state.py:345` (throttle 0.0 у robot_io/robot_draw), `observable_mixin.py:379`, `windowed_voice.py:31,717`,
  `queues/core/manager.py:615`, `otel_export/plugin.py:1011` (окно константой). Ни один вызов не опирается на подавление
  при окне 0.
- **Health при останове.** Отмена и задание в отправке теперь дают инцидент `ResourceUnavailable` на каждом штатном
  останове с непустой очередью. Инцидент кормит breaker; так решил владелец (вариант A). Как это выглядит в GUI на
  останове, я не смотрел.
- **Наблюдаемость.** В `document_plane_report` новый ключ `documents.overlay_dropped` (только при отказе); ключ `commands`
  теперь по факту менеджера. В ответ switch/перечитки добавлены `documents_rejected` и `documents_overlay_dropped`.
  Прежние литералы при отсутствии отказа не меняются (тесты зелёные).
- **Протокол `resolve_layers`.** `is_journal_factory` в `policy.py` теперь импортирует модуль по строке фабрики и у
  запускателя, и у PM (`resolve_recipe_journal`). Для незащищённого L1 туда попадает и строка рецепта. Битый модуль даёт
  `False` без исключения, но запускатель теперь выполняет импорт чужого модуля фабрики. Риск низкий; записать в README
  стоит.
- **Цена.** `effective_documents` вызывается на каждой пересборке `apply_observability_layers` (reload), не на пути записи.

## Новые находки (все minor, слияние не блокируют)

| # | Важность | path:line | Вход → наблюдаемый выход |
|---|---|---|---|
| N1 | minor (docs) | `plans/.../reports/2.6.md:62,63`; `docs/reports/kimi-2026-12-04/journal/1.5m.md:49` | 1) Строка п.5 таблицы по-прежнему утверждает «Замок 10 с», хотя `:20` говорит «Замок 10 с не подтверждён выводом». 2) П.6 — PASS, а в той же ячейке дополнение: «ответа `journal op=journals` в выписке нет»; строки audit для reload `documents` тоже нет (замечание 5 раунда 1 не учтено). 3) `1.5m.md:49` — «SHA реализации указан в `final.md`», а `:17` — «`final.md` ещё не создан». |
| N2 | minor (UI/наблюдаемость) | `process_manager_process.py:4337-4351` (не менялся) | Спутник `processes.<PM>.documents.factory: ""` при switch → в ответе PM нет `documents_rejected`, WARNING нет. Защита держится (приёмник PM на switch не пересобирается), но оператор об отказе не узнает. По чтению. |
| N3 | minor (quality, скрытое) | `Plugins/io/robot_io/plugin.py` `_forward_job` | Если `client.request` вернёт не `dict`, `result.get` бросит вне `try`: задание не попадёт ни в один счётчик, его не назовёт ни один инцидент (пометку снимет `finally`). Настоящий `DeviceHubClient.request` всегда отдаёт `dict` (`client.py:112,135,137`), поэтому дефект скрытый. По чтению. |
| N4 | minor (наблюдаемость) | `effective_documents` / разрешённые слои | После перечитки разрешённые слои показывают `documents.factory: ''` (`repro_r2_journal.out`, строка RELOAD), а приёмник работает по L1. Так решено в DESIGN п.6а, отказ виден в `documents_rejected` и `stats()`. Но `introspect` по слоям остаётся сырым; читателю нужно знать, что действует «effective». Записать в README `process_module`. |

## Что осталось открытым / ненадёжно

- Находки 6, 7, 8 раунда 1 закрыты по чтению и тестам авторов; свой repro не перезапускал, инъекций не делал.
- Нагрузка — 40 итераций в одном процессе под GIL, с фейковым клиентом. Сборку без GIL (3.13t) не проверял; DESIGN
  прямо опирается на GIL в быстром пути `get_or_create_*`.
- Путь PM при switch проверен только чтением: в `effective_documents` защита есть, но живой switch у PM я не гонял.
- Обёртка фабрики без атрибута с `factory: ""` из спутника даёт `sink: None` и ни одной строки WARNING (`F3 wrapsink:plain`,
  `warnings: []`). По README это незащищённый случай. Было ли выключение плоскости пустой фабрикой тихим и до ветки,
  я не проверял.
- Отчёты `claude_*` (лид и исполнители) не сверял с логами, только отчёты Кими (2.6, 1.5m, P6, for-agents) по
  расхождениям раунда 1.
- Полный набор фреймворка и стенд не запускал (указание координатора).
