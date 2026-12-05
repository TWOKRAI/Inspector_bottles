# Ревью ветки feat/kimi-journal, раунд 1 (стадия 5, branch review)

Дерево: `.claude/worktrees/kimi-journal`, база `25df08c13`, 13 коммитов (`484dc47c9`…`15275348c`).
Ревьюер: reviewer (Opus). Код не правил, коммитов нет. В конце `git status --short` пуст.

## Вердикт: CHANGES REQUESTED (итерация 1 из 2)

Блокеры: защита спутника обходится тремя воспроизведёнными входами (псевдоним фабрики, обёртка, путь PM при switch),
повторное разрешение теряет строки отказа рецепта. Major: маркер observe расходится с фактом; state robot_io
публикуется из двух потоков без порядка (счётчик в state откатывается); две из пяти моих инъекций P6 и одна инъекция 1.5m
дают зелёный результат.

## Прогоны (все через machine_gate, сессия claude-journal)

- `process_module/tests/test_journal_companion_protection.py` + `test_observability_companion.py` +
  `test_command_observer_seam.py` + `test_journal_seam.py` (cwd `multiprocess_framework/modules`, light):
  `79 passed, 1 warning in 1.80s`.
- `Plugins/io/robot_io/tests` (medium): `31 passed, 1 warning in 2.57s`.
- `ruff check -q` по шести изменённым .py: exit 0.
- `sentrux check .` (CLI): exit 1, `✗ [Error] no_god_files: 4 god file(s)` — все четыре вне диффа
  (`Services/device_hub/...`, `Services/journal/tests/test_command_origin.py`). Нарушений слоёв sentrux не показал.
- Скрипты воспроизведения: `C:\Users\INNOTECH\AppData\Local\Temp\claude\s\486030112479\scratchpad\rv\repro_p1_p2.py`
  (вывод `repro_p1_p2.out`), `...\rv\repro_r1.py`, `...\rv\wrapsink.py`, предсказания инъекций
  `...\rv\inject_predictions.txt`, патчер `...\rv\inject.py`.

## Находки

| # | Важность | path:line | Вход → наблюдаемый выход |
|---|---|---|---|
| 1 | blocker (spec) | `process_manager_module/process/process_manager_process.py:4337-4344` | Спутник `processes.<PM>.documents.factory: ""` → `_compose_own_recipe_layer` (switch у PM) → L2 PM `documents = {'factory': ''}`. Защита стоит только в `compose_recipe_layer`; PM идёт через `compose_over_base` мимо неё. Докстринг `compose_recipe_layer` (`observability_companion.py:222-228`) утверждает обратное. В 1.0 журнал на ходу не пересобирается, поэтому сейчас лжёт readback слоёв PM; живым дефектом станет с 1.5b/1.5d. |
| 2 | blocker (spec) | `configs/observability_companion.py:275`, `Services/journal/policy.py:93,106` | L1 процесса уже разрешён запускателем с отказом рецепта `default_storage`; спутник `factory: ""` → итоговые `rejected_overrides` = только `[factory]`, строка `default_storage` пропала. Повторное разрешение снимает `_DERIVED` у L1, а список L2 заменяет список L1. Приёмка «`policy_rejected` +1» нарушена: было 1, стало 1. Без отказа в спутнике строка L1 сохраняется (контроль). |
| 3 | major (architecture) | `configs/observability_companion.py:258-270` | L1 `factory: "Services.journal:make_journal_sink"` (тот же объект функции, реэкспорт `Services/journal/__init__.py:17`; `resolve_factory(...) is ...` → `True`) + спутник `factory: ""` → собранная фабрика `''`; спутник `command_refusal.protected: False` → `{'protected': False}` принят. То же для обёрток `wrapsink:plain` и `wrapsink:wrapped` (`functools.wraps`). Обход снимает и защиту 1.5a: `policy.py:78,88` тоже сравнивают строку. Фреймворк держит две строки `Services.*` и импортирует `Services` динамически — DESIGN 1.5m запрещал фреймворку импортировать `Services`. |
| 4 | major (architecture) | `configs/observability_companion.py:275-277`; `core/process_module.py:733-736`; `commands/builtin_commands.py:2514-2520` | Resolver бросает или не импортируется → на boot ERROR `спутник рецепта не прочитан (...): resolver boom`, L2 = `{}`: пропал весь спутник, и `log_level: DEBUG` тоже. На `config.reload {observability_recipe_reload: true}` → `success=False`, `reason='слой рецепта не перечитан: resolver boom'`, L2 прежний. Отказ закрытый, но слишком широкий: сбой журнала роняет соседние секции (принцип 5). Текст ошибки называет не ту причину: спутник прочитан, упал resolver. |
| 5 | major (architecture) | `managers/observability_wiring.py:1465,1504,1380` | Boot `commands.observe=false`, затем публичный `set_observers_enabled(True)` → отчёт `{'observe': False, ...}`, факт `_observers_enabled=True`. Менеджер со `__slots__` → `switch(False)` выполнен (факт `False`), но строка `commands.observe не применён (AttributeError)`, строки «выключены» нет, отчёт пуст. |
| 6 | major (IPC/concurrency) | `Plugins/io/robot_io/plugin.py:172-182, 319-335` | Поток производителя публикует state при вытеснении; одновременно форвардер публикует при `no_client`. Первая публикация задержана в `merge` → регистр `jobs_dropped=2`, порядок публикаций `[1, 2]`, последняя в state `1`. Счётчик в state откатывается до следующей публикации. Появилось в P6: раньше вытеснение state не публиковало. |
| 7 | major (tests) | `Plugins/io/robot_io/tests/test_loud_drops.py` | Инъекция B (`_count_dropped` без замка) → `4 passed`; инъекция D (форвардер `popleft` без замка) → `4 passed`. Замки на двух из трёх путей ничем не охраняются. Предсказание до прогона: красных нет; совпало. |
| 8 | major (tests) | `tests/test_journal_companion_protection.py` | Инъекция F (цикл WARNING в `_resolve_journal_companion` отключён) → `11 passed`. DESIGN п.3 «каждая строка — один WARNING» не проверен. Boot проверяется харнессом `_refresh`, не `ProcessModule._apply_boot_observability_layers`. Путь switch ребёнка (`builtin_commands.py:2468-2500`) и путь PM не покрыты. |
| 9 | minor (architecture) | `tests/test_journal_companion_protection.py:12` | `from Services.journal.policy import resolve_journal_config` — единственный тест под `multiprocess_framework/**/tests` со статическим импортом `Services` (`git grep`). Соседи берут resolver строкой (`test_document_sweeper_thread.py:262`). sentrux это не отметил. |
| 10 | minor (quality) | `configs/observability_companion.py:287`, `policy.py:147` | Отказ спутника печатается как `отказ слоя recipe` (`_row` всегда пишет `layer: "recipe"`). Оператор пойдёт править рецепт, а значение лежит в спутнике. |
| 11 | minor (quality, старое) | `Plugins/io/robot_io/plugin.py:259-269` | Shutdown между `if self._client is None` и `self._client.request` → `hub_errors=1`, `last_error="'NoneType' object has no attribute 'request'"`, инцидент `AttributeError`. Сбой останова записан как сбой хаба. |

Инъекции, которые совпали с предсказанием и подтверждают тесты: P6 A (новый замок в `_enqueue`) →
`1 failed` `test_interleaved_evictions...`; C (без голоса `no_client`) → `1 failed` `test_no_client...`; E (без
`_publish_state` в `_report_dropped`) → `1 failed` `test_no_client...` (`IndexError`). После каждой инъекции исходник
восстановлен копией; `git diff --exit-code` по `plugin.py` и `observability_companion.py` → CLEAN.

Спека 1.5m: пункты «оба пути» и «+1» не выполнены (находки 1, 2). Пункты observe (строка, отчёт, контроль true/нет ключа)
выполнены и проверены тестами. «На пути записи работы не прибавилось» — по чтению верно: разрешение только на boot/reload.

## П.1 — защита спутника: рекомендация

Ваш замысел (фабрика L1 объявляет `resolve_layers(l1, l2) -> section`, фреймворк берёт его у фабрики L1, строк
`Services` нет, при неимпортируемой фабрике L1 `documents` спутника отбрасывается с WARNING) — **поддерживаю, с пятью
поправками**:

1. **Политику берём только у фабрики L1.** Фабрика L2 политику не выбирает, иначе спутник подставит фабрику с мягким resolver.
   Сейчас условие срабатывает и по фабрике рецепта (`observability_companion.py:270`); при фиксированном resolver это
   безвредно, при атрибутном протоколе — дыра.
2. **Сторона Services тоже без строки.** `policy.py:78,88` сравнивают `factory == SINK_FACTORY`. При псевдониме фреймворк
   вызовет resolver, а resolver сам решит «не журнал» и вернёт слияние без защиты (repro 1B: `protected: False` прошёл).
   `resolve_layers` должен считать L1 журналом по построению и канонизировать строку фабрики. Атрибут вешать лениво
   в `wiring.py` (`policy.py` импортирует `wiring` — прямой импорт даст цикл).
3. **Строки отказа L1 сохраняются.** Протокол получает уже разрешённый L1 (прототип кладёт в L1
   `resolve_journal_config(L1, рецепт)`). Он обязан дописать строки спутника к строкам L1, а не заменить их (находка 2).
   В строке писать `layer: "companion"` (находка 10).
4. **Одна точка для всех писателей L2.** Вызов перенести в `compose_over_base` (общий для boot, refresh, switch ребёнка и
   PM) с L1 параметром, либо явно звать из `_compose_own_recipe_layer` (находка 1). Отдельно решить L3:
   `config.reload {"observability": {"documents": {"factory": ""}}}` сейчас лежит в сессии и показывается в
   разрешённых слоях (проба `1.5m-brief.md`).
5. **Узкий отказ.** Resolver бросил или фабрика L1 не импортируется → из L2 снимается только `documents`, WARNING
   называет фабрику и тип исключения (без значений), остальные ключи спутника применяются. На refresh — `success=True`
   и поле с отброшенной секцией, а не `success=False` для всего слоя (находка 4).

Почему атрибут лучше декларативного `documents.policy: "пакет:resolver"` в L1:
- Атрибут привязан к объекту кода: псевдоним импорта даёт тот же объект, `functools.wraps` копирует `__dict__`
  (repro: `True`). Обёртка без `wraps` защиты не получает — это честно: чужая фабрика отвечает за свою политику.
- Ключ `policy` — снова строка: дрейф `factory`/`policy` (журнал без `policy` молча не защищён), обход псевдонимом,
  исполняемый путь из конфига и новый ключ «только L1», который фреймворку придётся охранять на всех слоях.
  Нужна миграция каждого `system.yaml`. Плюс ключа один — видимость в introspect; её даёт и строка отчёта
  «политика слоёв: <фабрика>».

Последствия: правка `Services/journal/{wiring,policy}.py`, `observability_companion.py`, `process_manager_process.py`
(или `compose_over_base`), новый публичный контракт фреймворка — запись ADR в `process_module/DECISIONS.md`
(решение переживает задачу: утвердить lead/cto). Вызовы `resolve_journal_config` в прототипе
(`orchestrator_hooks.py:49-70`, `launch.py`) — слой приложения, им прямой импорт `Services` разрешён; трогать не обязательно,
но в общем протоколе одна функция на систему надёжнее. Тесты: псевдоним, `wraps`, обёртка без атрибута, resolver
бросает, фабрика L1 не импортируется (секция снята, прочее применено), switch ребёнка, switch PM, строки L1 сохранены.

## П.2 — маркер `_observability_observe_applied`: рекомендация

Правка:
- `command_module/interfaces.py`: в `ICommandManager` абстрактное свойство `observers_enabled -> bool`
  (`Pre:` нет; `Post:` значение последнего `set_observers_enabled`, умолчание `True`).
- `core/command_manager.py`: `@property observers_enabled`, читать `self._observers_enabled` под `_observers_lock`.
  Контрактный тест в `command_module/tests/contract/`.
- `observability_wiring.py`: убрать `setattr`/`_COMMAND_OBSERVE_APPLIED_ATTR`. `apply_command_observe_switch` после
  `switch(enabled)` читает `getattr(command, "observers_enabled", None)`; строку «выключены» писать, когда прочитано
  `False`. `document_plane_report` добавляет `commands` только при `observers_enabled is False`; у менеджера без свойства
  (MagicMock, старые реализации) отчёт прежний.
- Итог: отчёт показывает факт, в том числе выключение из кода, а не из конфига; ложного «не применён (AttributeError)»
  больше нет. Затронуты README/DECISIONS `command_module` (публичный API) и mock в `plugin_test_bench.py`
  (`MagicMock().observers_enabled is False` → `False`, отчёт прежний).

## П.3 — R1: shutdown снимает ждущие задания молча

Воспроизведено на настоящем `RobotIoPlugin` (`repro_r1.py`): 3 задания в deque → `shutdown` → deque `0`,
`jobs_dropped=0`, `last_dropped_job=''`, инцидентов `0`, health `[]`, только INFO
`RobotIoPlugin v2: shutdown (forwarded=0, dropped=0, remaining_in_deque=3)`. Повторный `shutdown` → `remaining_in_deque=0`.

Кто и когда зовёт (по чтению): `PluginOrchestrator.request_stop` (`plugin_orchestrator.py:313-332`, запись `plugins-stop`
первой в фазе 2) → ожидание воркеров `_WorkersStop.join_until` → `stop_all_workers(timeout=остаток)`
(`process_lifecycle.py:192-200`) → `PluginOrchestrator.shutdown` (`:280-311`) → `_do_shutdown` → `RobotIoPlugin.shutdown`.
`RobotIoPlugin` не переопределяет `request_stop`; форвардер видит стоп только через `stop_event` в начале цикла.
Задание, уже взятое форвардером (`popleft`), всегда доходит до запроса или громкого отказа. Если `join` не уложился и
форвардер жив во время `shutdown`, возможен TOCTOU `_client` (находка 11, воспроизведено). Форвардер на паузе
(`pause_event`) копит задания, и `shutdown` их молча стирает.

Варианты (в этой ветке не чинить):

| Вариант | Цена | Срок останова | Гонка enqueue/shutdown | Двойной счёт |
|---|---|---|---|---|
| **A. Громкая отмена.** Под замком: `pending = list(deque)`, `clear`, `jobs_dropped += len`, `queue_len=0`, флаг `_closed`. Вне замка: один инцидент `robot_io.forward.cancelled` (число + первые N подписей), `last_dropped_job`, одна публикация state. `_enqueue` после `_closed` → громкий отказ «после останова». | мало (~25 строк, 4 теста) | не растёт | закрыта флагом под тем же замком | нет: задание либо в deque (отмена), либо у форвардера (его счёт); повторный shutdown видит 0 |
| **B. Ограниченный drain + A для остатка.** На стопе форвардер шлёт до опустошения или до срока (напр. 2 с), остаток — как A. | средне | + до срока drain; без срока до `maxlen × 1 с` таймаута хаба; срок обязан быть меньше остатка сегмента `work`, иначе `join_until=False` и воркер брошен | как A, плюс форвардер жив во время закрытия | нет при общем замке |
| **C. Передать или сохранить задания** (вернуть хабу, восстановить после рестарта). | высоко | зависит от хаба | — | риск при повторе после рестарта |

Рекомендация: **A** отдельной задачей сейчас (вместе с локальной копией `client = self._client` на итерацию — находка 11).
**B** — только по решению владельца: робот продолжает двигаться после «Стоп» линии; это вопрос безопасности, а не
кода. Порядок остановки `devices` относительно процесса с `robot_io` для B не проверен. Если хаб уже остановлен, каждый
запрос drain ждёт таймаут 1 с.

## П.4 — расхождения отчётов с логами (отчёты не правил)

Сводку составил помощник (Haiku, log-reader); решающие строки 1–3 ниже я перечитал сам.

**`plans/2026-11-27_journal-unified-service/reports/2.6.md`:**
1. «line_sim остановлен через порт 8766» (`2.6.md:89`, `2_6_live_observations.txt:60,107`) — все четыре
   `2_6_line_sim_stop*.txt`: `{'accepted': False, 'mode': 'graceful', 'elapsed_s': 0.0, 'pm_gone': False, ...}`.
   Кроме того, `2_6_line_sim_final.out:7-8` (16:28:57): `bind/listen failed: [WinError 10048]`,
   `не удалось поднять SocketChannel на 127.0.0.1:8766` — у повторного line_sim порта 8766 не было вовсе, порт держал
   прежний живой экземпляр. Ср. урок `feedback_backend_driver_needs_connect_before_shutdown.md`.
2. «Все дети exited» после первой остановки (`2_6_live_observations.txt:58-59`) — `2_6_prototype.out:2531`
   `shutdown: операция жизненного цикла не завершилась к сроку infra_s`, `:2535` `stop summary: ... not reported/lost:
   ['draw', 'gui', 'layout', 'line', 'maskview', 'phone', 'pult']`. Файл `2_6_prototype.out` git-игнорирован, в ветке
   только `.gz`.
3. П.5 «Замок 10 с» — вывода 10-секундного замка нет. `lock_2_6.py:8` по умолчанию `2.0` с, аргумент не записан;
   `2_6_lock.txt` (`LOCKED`/`RELEASED`, без времени) — по выписке это незасчитанный первый прогон. Во время замка записан
   probe `user_action`, а спека п.5 требует вердикт → по спеке FAIL, не PARTIAL.
4. Спека требует «9 пунктов PASS/FAIL; FAIL → автор задачи». PARTIAL у пунктов 2, 5, 8 — исход вне спеки; по существу это
   FAIL (не доказаны «Дальше», ячейка «Приборы», вердикт под замком), и цепочка FAIL не запущена.
5. П.6 PASS «audit содержит … config.reload»: в выписке после `config_reload_verified documents...` стоит «Запись в audit
   этим прогоном ещё не проверена»; в блоке [Audit] есть `rebuild(keys=[log_level] … config.reload)`, а строки audit для
   reload `documents` нет. «Аудит о каждой изменяющей команде» для этой команды не показан.
6. Все числа пунктов 1, 4, 5, 7, 9 (0,281; 0,030; 0,317+0,039; 1095; `58d771b26979`; `unclassified=1`) есть только в
   ручной выписке `2_6_live_observations.txt`; сырого вывода MCP нет, логи процессов `stand26/` git-игнорированы.
7. По выписке помощника (сам не перечитывал): `2_6_line_sim.out` около 16:00 — `robot: unresponsive — heartbeat timeout
   7486.9с`, `ПОТЕРЯ СООБЩЕНИЯ: очередь 'system' процесса-получателя 'robot' переполнена`, рестарты `robot`/`line` не
   подтвердились. Стенд около двух часов был деградирован; отчёт не говорит, какие пункты сняты на нём.
8. Не объяснено: `total_rejected=1095` при `verdicts_written=1, verdicts_unwritten=0`.

**`docs/reports/kimi-2026-12-04/journal/1.5m.md`:**
9. «SHA реализации указан в `final.md`» — файла `final.md` в `docs/reports/kimi-2026-12-04/journal/` нет (то же в
   `P6.md:16`, `for-agents.md:5`).
10. «Первый полный прогон … 1 failed, 758 passed» — лога нет: `1_5m_services_journal.txt` содержит только
    `759 passed`. «`git diff --exit-code` … кодом 0» после инъекций — лога нет.
11. «статического импорта `Services` во фреймворке нет» — верно для кода, но новый тест фреймворка импортирует
    `Services` статически (находка 9). «Оба пути» закрыты — путь PM не закрыт (находка 1).
12. `1_5m_process_module.txt` (`4128 passed`) снят до двух исправлений; отчёт это признаёт, но статус DONE опирается на
    него. Остальные числа 1.5m совпали с логами (red 7/3, green 10, neighbors 68, инъекции 5/5 и 4/6, final 20).

**`docs/reports/kimi-2026-12-04/journal/P6.md`:**
13. Цитируемые `logs/p6_inject_no_voice.txt` и `logs/p6_inject_new_lock.txt` git-игнорированы, в ветку не вошли (на диске
    есть: `3 failed` и `3 passed`, совпадает).
14. «Голос и state вне замка» — верно, но о публикации state из двух потоков ни слова (находка 6). Остальные числа P6
    совпали (3/3/30/31/4, инъекция `1 failed, 3 passed` с `исходное 0` вместо `исходное 1`).

`review.md`: R1 воспроизведён, совпадает. R2 и R3 у автора помечены как гипотезы по чтению — теперь воспроизведены
(находки 5 и 3).

## Что осталось открытым / ненадёжно

- Путь switch ребёнка (`builtin_commands.py:2468-2500`) с бросающим resolver я не прогонял: вывод «L2 = долька рецепта
  без спутника» — по чтению кода.
- Порядок «request_stop → join воркеров → shutdown» — по чтению докстрингов `plugin_orchestrator.py:313-320` и
  `observability_wiring.py:200`, живьём не проверен.
- Находка 1 в 1.0 даёт только ложный readback: журнал PM на ходу не пересобирается (поправка 73). Бьёт ли это по
  чему-то живому сейчас — не проверено.
- Вывод «сам `policy_rejected` у живого `Journal` станет 1 вместо 2» в находке 2 сделан по слоям, а не по `stats()`
  собранного `Journal`.
- Гонка state (находка 6) воспроизведена управляемым `merge`; на живом `StateProxy` не мерил, потокобезопасен ли сам
  `merge`.
- Пункты 7, 8 раздела П.4 и все строки 2.6, кроме 1–3, взяты из выписки помощника; MCP-сессию 2.6 повторить нельзя.
- qex, serena, codegraph, graphify не использовал: поиск — `git grep`/Grep в дереве ветки. sentrux CLI запущен, MCP
  sentrux — нет.
- memory hits: `scripts/memory/search.py journal companion protection resolver` и `robot_io shutdown drop queue` →
  `feedback_backend_driver_needs_connect_before_shutdown.md` (объясняет `accepted: False`),
  `feedback_do_shutdown_on_unbooted_plugin_is_a_silent_noop.md`, `feedback_framework_tests_cannot_import_prototype.md`.
- Решение по П.1 (новый контракт фреймворка) переживает задачу: утверждать lead/cto, запись ADR.
