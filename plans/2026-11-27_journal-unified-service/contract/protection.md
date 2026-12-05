# Защита

Защищённые журналы (задачи 1.5a, 1.5m) и порт проверки автора. Кто и как читает защиту при `reconfigure` - `after-1.0.md`.

## Запрет ослаблять защищённые

Источник: поправки 2, 4, 66, 73.

У журнала с `protected: true` в L1 слой выше L1 (рецепт, спутник, `reconfigure`)
не может понизить `retention_sec`/`cap_rows`, поставить `protected: false` или `enabled: false`. Отвергнутое не применяется,
остаётся L1; строка `rejected_overrides` (`{"journal", "field", "layer": "recipe"|"companion"|"runtime", "kind":
"lower"|"unprotect"|"disable"|"invalid"}`, без значения), `policy_rejected` +1, строка лога. Повышать можно.
- Слой строки бывает и `"process"` (сверка при сборке, ниже).
- «Ниже»: `keep(v) = +∞ при None, иначе v`; понижение ⇔ `keep(новое) < keep(L1)`: при `None` в L1 любое число — понижение,
  `0` — наименьшее; негодное — `kind="invalid"`.
- Разрешение — `JournalSinkConfig.allow_protected_lowering: bool = False`, берётся **только из L1**; выше L1 — `invalid`.

## Ключи конфига и разрешение

Источник: поправки 66, 83.

- `JournalSinkConfig` += `allow_protected_lowering: bool = False`, `protected_floor: dict = {}`, `commands_floor: dict = {}`,
  `rejected_overrides: list = []`; `make_journal_sink` передаёт их все четыре.
- `resolve_journal_config` кладёт ключи в `result["config"]` и только когда они непусты. `protected_floor` — значения L1 (не
  рецепта) для каждого `protected: true` (состав - раздел «Пол»). `commands_floor` — `commands.routes` из L1. Одноимённые ключи из `recipe_l2`
  отбрасываются; `allow_protected_lowering` из `recipe_l2` даёт строку `{"journal": "", "field":
  "allow_protected_lowering", "layer": "recipe", "kind": "invalid"}`.
- Нет паспорта у имени из пола: строка `{"journal": n, "field": "", "layer": "process", "kind": "invalid"}`.

## Пол

Источник: поправки 73, 83.

- Пол: `protected_floor[имя]` = `{retention_sec, cap_rows, storage, delivery, queue, retry, enabled: true, collapse_events,
  collapse_sec, exclude_ops}`, значения L1 как их примет сток (после разбора по полю; `collapse_events` без `admit`/`outcome`;
  `storage` — разрешённое имя). `protected` сверяется отдельно, вид `unprotect`.
- Рецепт у защищённого журнала не меняет:
  - `storage`, `delivery`, `queue`, `retry`, `collapse_events`, `collapse_sec`, `exclude_ops` — вид `invalid`;
  - `protected` — вид `unprotect`;
  - `enabled` — вид `disable`.
- `retention_sec` и `cap_rows` рецепту нельзя только понизить (вид `lower`); повышать можно.
- Отвергнутое остаётся из L1, строка `{"journal", "field", "layer": "recipe", "kind": "invalid"}`; у видов `lower`,
  `unprotect`, `disable` форма та же со своим `kind`.
- У незащищённого журнала рецепт эти поля меняет.
- Рецепт при защищённых в L1: отличие `default_storage` или `storages.<s>` (s — хранилище защищённого) → L1, одна строка
  `{"journal": "", "field": "default_storage" | "storages.<s>", "layer": "recipe", "kind": "invalid"}`. Новое хранилище можно.
  Не-dict `storages` слоя выше L1 этим правилом не трогается: `resolve` не бросает и строки не даёт, сборка бросает и
  откатывается («Откат сборки к L1»).

## Структура секции и строки отказа

Источник: поправки 66, 83, 100.

- Пока в L1 есть защищённый журнал: не-dict на месте `documents`, `journals`, паспорта этого журнала и замена `factory` из
  `recipe_l2` отбрасываются (остаётся L1), строка `kind="invalid"`; не-bool в `enabled`/`protected` и негодное число —
  `kind="invalid"`. Не-dict `config` — с защищённым и без (раздел «Откат сборки к L1»).
- Строки отказа — по одной на отвергнутое поле. Вид → поле: `lower` → `retention_sec` | `cap_rows`; `unprotect` →
  `protected`; `disable` → `enabled`; смена `storage` → поле `storage`, вид `invalid`. Паспорт не-dict → `{"journal": <имя>,
  "field": "", "kind": "invalid"}`. Не-dict `documents`/`config`/`journals` и чужая `factory` → `{"journal": "", "field":
  "documents" | "config" | "journals" | "factory", "kind": "invalid"}`. `recipe_l2 is None` — слоя нет, строки нет.
- `allow_protected_lowering: true` в L1 разрешает только понижение `retention_sec`/`cap_rows`; `protected`, `enabled`,
  `storage`, прочие поля пола, структура и маршруты запрещены.
- `policy_rejected` = длина `rejected_overrides` при сборке; на каждый отказ — строка лога без значения.
- Предупреждения `publish_policy` по строкам `rejected_overrides` - `seam.md`.
- `stats()["rejected_overrides"]` — копия строк отказа, всегда список; `STATS_KEYS` и `stats()` += `policy_rejected`,
  `rejected_overrides`.

## Откат сборки к L1

Источник: поправка 100 (решение А; решение лида 2026-12-01). С защищённым журналом в L1 и без.

- `resolve_journal_config` при `recipe_l2 is not None` и фабрике `SINK_FACTORY` кладёт в `result["config"]["l1_fallback"]`
  конфиг из одного L1 (`resolve_journal_config(l1, None)["config"]`, сам без `l1_fallback`). `config` слоя выше не dict при
  dict в L1 → результат — конфиг L1 сразу, строка `""/config/invalid`.
- `make_journal_sink` снимает `l1_fallback` и собирает журнал из остального. Сборка бросила → открытые хранилища закрыты,
  журнал собирается из `l1_fallback`: `rejected_overrides == [{"journal": "", "field": "build", "layer": "recipe", "kind":
  "invalid"}]`, `policy_rejected == 1`, одна строка WARNING `журнал: сборка со слоем выше L1 не удалась (<имя класса>) —
  собран из L1` (без сообщения и значений). Сборка из L1 тоже бросила → её исключение выходит наружу, как сегодня (1.5e).
  Нет `l1_fallback` (слоя выше нет, прямой вызов фабрики) — как сегодня.
- `config_rev` успешной сборки — ревизия секции, как отдана фабрике (вместе с `l1_fallback`), та же, что у `publish_policy`.
  `config_rev` журнала отката — ревизия `l1_fallback`: с политикой, опубликованной по полной секции, ревизии не совпадают →
  П3 (`retention.md`): шире из двух. При не-dict `storages` не публикуется ничего: в хранилищах прежняя политика или
  никакой.
- Сборка, упавшая после открытия хранилищ, закрывает каждое открытое. Сегодня так только при отказе default-хранилища;
  исключение в `Journal(...)` оставляло их открытыми (проба r98 C: открыто 2, закрыто 0).
- После упавшей первой попытки (проба r98 `probe5.py`): потоков нет — воркеры очередей стартуют на первой записи; текущий
  журнал процесса не тронут (его ставит только `bind_process`); проверяющий автора строится до `Journal(...)`, закрытия у
  него нет — объект уходит сборщику мусора (по коду); файл SQL-хранилища первой попытки остаётся (его уже создала публикация
  политики запускателем, по коду); побочный эффект бросившей фабрики (файл, поток) закрыть нечем, как и сегодня; бросает
  фабрика самого L1 — её эффект повторяется во второй попытке.
- Откат — только когда сборка бросает. Без исключения: не-default хранилище не поднялось — его журналы теряют записи
  (`lost_sink`, проба r98 G; защищённый там держит правило `storages.<s>` раздела «Пол»); проверяющий не построился —
  `no_verifier`.
- Поле паспорта, которое потребитель не принимает, отвергается по полю, без отката (прочий рецепт остаётся): `queue` больше
  `2**63 - 1` (`deque` такой ёмкости не строится, `OverflowError` ронял сборку); `retry` больше 10 (паузы 0.05/0.2/0.8 с:
  худшая пачка ждёт 6.65 с; умолчание 3, больше 3 нигде не стоит; огромный `retry` держал воркер на сбойной пачке без
  конца). Умолчание поля, `passport_bad_values` +1, строка «паспорт <имя>.<поле> негоден — умолчание поля». Границы — `le`
  в схеме `JournalPassport`; её же читают `publish_policy` и пол. Прочие поля паспорта и ключи секции сборку не роняют:
  перебор 16 негодных значений на поле и на 13 ключей бросил только на `queue`.

## Чего 1.5a не закрывает

Источник: поправка 100.

- Чужая `factory` из рецепта без защищённого в L1: откат живёт в `make_journal_sink`, до чужой фабрики не доходит (её
  отказ — `diagnostics.md`, «Плоскость объявлена, но не собрана»).
- Команда `journal.record` (`backend_ctl`) пишет в любой журнал по имени: это писатель, не слой настройки.
- Сбой первой записи (проба r98 F): поток воркера очереди не стартовал → `record` 0, запись не посчитана ни записанной,
  ни потерянной (`accepted 1`, `lost_sink 0`), `close` пишет `RuntimeError` (`batch_drain.py:431`: `join` нестартовавшего
  потока). Дефект фреймворка, не 1.5a.
- Откат отбрасывает и журналы рецепта; при `undeclared: reject` запись в них отклоняется (`undeclared_rejected`, не
  `dropped`).

## Прежние тесты при 1.5a

Источник: поправка 100; проба на копии пакета вне дерева, 2026-12-01.

- Границы `queue` и `retry`: 0 красных из 744 (`Services/journal/tests`, `test_build_characterization.py`,
  `backend_ctl/tests/test_journal_tools.py`); `retry` больше 3 нет ни в тестах, ни в конфигах.
- `journals()["commands"]["ignored"]` бывает только при `protected_floor`; 4 литерала таблицы (`test_command_routes.py:418`,
  `test_classify_hazards.py:302`, `test_command_events_hazards.py:380`, `test_groups.py:272`) его не видят.
- `l1_fallback` есть при любом рецепте поверх L1, и без защищённого: 10 прежних тестов сравнивают секцию целиком (2 в
  `Services/journal/tests`, 8 в `test_journal_launch_config*.py`); правится только ожидание. Прогон с прообразом
  `l1_fallback`: `10 failed, 746 passed` — `test_retention_policy.py::test_resolve_is_pure_and_merges`,
  `test_policy_hazards.py::test_old_form_recipe_over_app_without_storages_is_whole`, 7 в `test_journal_launch_config.py`,
  1 в `test_journal_launch_config_hazards.py`; у всех 10 расходится только `config`.
- Прочие правила разрешения срабатывают только при защищённом в L1 или ключе «только L1» в рецепте; прежние тесты передают
  такие ключи через L1 (`test_purge_safeguard*.py`), защищённый журнал собирают без `resolve`
  (`test_command_coverage.py:171`).
- Рецептов с секцией `documents` нет: в снимках сборки меняется только `protected_floor`, `l1_fallback` там нет.

## Инъекции 1.5a

Источник: поправка 100 (из карточки). Каждая инъекция → красный названного теста `test_protected_policy.py`.

- «ниже» без `None = +∞` → `test_recipe_cannot_weaken_protected_passport`.
- Сверка с полом только в `resolve` → `test_journal_clamps_protected_passport_without_resolve`.
- Сверка с полом по неравенству для срока → `test_raise_allowed_and_survives_journal_build`.
- Проверка рецепта до перевода старой формы → `test_recipe_cannot_replace_structure_or_move_storage`.
- «Цель без маршрута» только по `tag` → `test_recipe_route_cannot_leave_protected_default`.
- Путь `commands` сверяется только на уход из защищённой → `test_recipe_cannot_move_unknown_or_replace_commands`.
- `queue` без `le`; откат без закрытия хранилищ первой попытки → `test_recipe_build_failure_falls_back_to_l1`.
- Набор непрочитанных маршрутов не пополняется → `test_recipe_route_cannot_leave_protected_tag`.

## Только слой приложения (L1)

Источник: поправки 73, 74, 78, 100.

Эти ключи берутся только из L1: `allow_protected_lowering`, `protected_floor`, `commands_floor`,
`clock_gap_max_sec`, `ts_past_max_sec`, `ts_future_max_sec`, `undeclared`, `author_verifier`, `l1_fallback` — девять ключей.
- Из рецепта → строка `{"journal": "", "field": <ключ>, "layer": "recipe", "kind": "invalid"}`; значение — L1, нет ключа в
  L1 — нет и в результате.
- `author_verifier` (решение В): до 1.5a рецепт сливается с ним как с любым ключом (`policy._merge`): `null` снимает
  проверяющего (все записи `author_check=""`), `{factory: …}` подменяет фабрику, `{}` ничего не меняет; `make_journal_sink`
  читает итог (`wiring.py:68-69`, `121-123`). После 1.5a фабрика видит только значение L1.

## Сборка журнала: сверка с полом

Источник: поправка 73.

- Сборка журнала: паспорт каждого имени из `protected_floor` сверяется с полом. `retention_sec`/`cap_rows` берутся из
  пола, только если в паспорте они НИЖЕ (и нет `allow_protected_lowering`); повышенные остаются. Прочие поля пола и
  `protected` берутся из пола при любом отличии. На отличие —
  строка со слоем `"process"` и видом по полю (`lower`, `disable`, `unprotect`, иначе `invalid`),
  `policy_rejected` +1. Имя из `protected_floor` защищено, что бы ни говорил паспорт: `protected: false` → `true`, вид
  `unprotect`. Понижение срока и потолка разрешает только `allow_protected_lowering` конфига сборки.

## Маршрут отказов защищённого прибора

Источник: поправки 66, 97, 100.

- «Защищённый» — имя есть в `protected_floor` конфига сборки. Защищённой бывает только цель типа `str`: сначала
  `isinstance(цель, str)`, потом `цель in protected_floor` (нехешируемый `tag` дал бы `TypeError`, его глотает
  `command_observer`, и отказ пропал бы).
- Цель без маршрута — та, что команда получила бы без `commands.routes[команда]`: для `unknown_command` — непустой
  `commands.unknown`, иначе `tag`, иначе `default`; для прочих — непустой `tag`, иначе `default`. Если эта цель защищённая,
  действует `commands_floor[команда]`, когда он есть, иначе она; `commands.routes` слоя выше L1 для такой команды не
  читается. `commands_floor[c]` читается как значение `commands.routes`: строка — журнал; `""` и `false` — «не писать»
  (`command_route_off` +1); прочее — как нет элемента. Нет `protected_floor` — порядок 1.3e.
- Непрочитанный маршрут (решение Г): цель без маршрута защищённая, `routes[c]` есть и не равен действующей цели → WARNING
  один раз на команду на журнал процесса: `маршрут отказов команды %r не читается: цель защищённая, пишется в %r` (команда
  и действующая цель; значение маршрута не печатается). `journals()["commands"]["ignored"] = {команда: действующая цель}`
  тех же команд (`""` — «не писать»); пока их нет, ключа нет. Набор — под `_stats_lock`; в него попадает только ключ
  `routes`, он не длиннее таблицы.
- Цель пути `commands`: `default` — его значение; `routes.<c>` — значение (`false` — `""`, нет ключа — цели нет); `unknown`
  — непустой `unknown`, иначе `default` (сверяется после `default`). Значение `default` и `unknown` — как разбирает
  `build_routes`: строка; прочее (`null`, `false`, число, список) равно `""`. Слой выше L1 не меняет цель пути, если в L1 или после
  слияния она — защищённый журнал: значение пути — из L1 (не было ключа — не появляется), одна строка `{"journal",
  "field": "commands.default" | "commands.unknown" | "commands.routes.<c>", "layer": "recipe", "kind"}`. Цель L1
  защищённая → `kind="disable"`, `journal` — она; иначе (новая защищённая цель, решение Б) → `kind="invalid"`, `journal`
  — новая цель. Цель не изменилась — не отказ.
- Пока в L1 есть защищённый журнал: не-dict на месте `commands` или `commands.routes` из слоя выше L1 отбрасывается
  (остаётся L1), строка `{"journal": "", "field": "commands" | "commands.routes", "layer": "recipe", "kind": "invalid"}`.
- `tag` (`observe_tag` метаданных обработчика) задаёт только код; слой настройки его не задаёт, у неизвестной команды
  обработчика и `tag` нет. Других путей настройки к записи в журнал, кроме `commands`, нет (`groups`, `classify` журнал не
  выбирают).

## Спутник рецепта (задача 1.5m)

Источник: поправка 83.

- Спутник рецепта не меняет у защищённого журнала `documents.factory`, `storages.<его хранилище>`, `default_storage`,
  `protected_floor`. `observability.commands.observe: false` действует, но назван в отчёте плоскости и строкой лога.

### Где применяется защита (задача 1.5m-fix, ADR-PM-071)

- Защиту применяет сборка приёмника процесса (`wire_document_sink`), а не сборка слоя: любой писатель L2 (boot, switch,
  перечитка спутника, watcher, `observability.persist`, путь оркестратора) и слой сессии L3 проходят её одинаково.
- Политику даёт только фабрика слоя L1, атрибутом `resolve_layers`; фабрика, названная слоем выше, не спрашивается.
  Другое имя той же фабрики и обёртка через `functools.wraps` защищены; обёртка без атрибута — нет.
- `layer` строки отказа: `recipe` — долька рецепта (и строки, которые положил в L1 запускатель); `companion` — L2
  отличается от дольки рецепта (спутник; нарушения в обоих сразу — `companion`); `runtime` — в слое сессии есть
  `documents` (L2 и L3 сливаются, все строки — `runtime`); `process` — сверка журнала с полом при сборке.
- Политика отказала (фабрика L1 не импортируется, бросила, вернула не dict) — `documents` слоёв выше сняты целиком,
  приёмник из L1, `document_plane_report(...)["documents"]["overlay_dropped"] = "<ИмяКласса>"`.
- L2 и `layers.resolve()` несут сырую долю; строки отказа перечитки — в ответе `config.reload` (`documents_rejected`,
  `documents_overlay_dropped`), в `stats()` приёмника — после следующей сборки.

## Порт проверки автора

Источник: поправки 2, 7, 11, 13, 90.

**Порт проверки автора (1.1a; 3.1/3.2 наполняют без правки `IJournal` и конверта).** `IAuthorVerifier` (`Protocol`,
`runtime_checkable`): `verify(request: dict, /) -> dict`. Запрос `{"credential": значение писателя или None, "author",
"origin", "journal", "event", "op", "subject": str, "ts": float, "group": str}`; ответ `{"check": str}`, прочие ключи в 1.0 не читаются.
Конфиг `JournalSinkConfig.author_verifier` = `{"factory": "модуль:атрибут", "config": {}}`, умолчание `{}`; разбор
`resolve_factory`, вызов `factory(config)`.
- Нет проверяющего → `author_check=""`, `verify` не зовётся. Есть → зовётся на каждой принятой записи на потоке писателя;
  `check` из принятого набора (раздел ниже) → `author_check`. Бросил, вернул не dict или `check` вне
  набора → `author_check = "verifier_failed"` (`AUTHOR_CHECK_VERIFIER_FAILED`), `verifier_failed` +1. Фабрика не построила
  проверяющего → `"no_verifier"` у всех записей и строка лога. `credential` снимается всегда и никуда не пишется. Из-за
  проверки автора запись не отклоняется никогда; отказы по имени на `_`, `enabled` и `close` — свои (`write.md`).
- Запрос `IAuthorVerifier.verify` несёт ключ `"group"`: `_check_author` кладёт `"group": envelope["group"]` — подсказку писателя, не итог. Все ключи запроса: `credential`, `author`, `origin`, `journal`, `event`, `op`, `subject`, `ts`, `group`.
- `ts` проверяющий получает до замены по окну `ts` (`write.md`).
**Порт проверки автора, края.** Запрос — ровно названные выше ключи, значения конверта после разбора входа, `credential` — объект
писателя как есть. Принимаются `"", ok, no_pass, expired, bad_signature, no_verifier`; прочее, в том числе `verifier_failed` и
не-строка, → `verifier_failed`. `author_verifier: {}` — проверяющего нет. Нет `factory`, не разрешилась, бросила или вернула не
`IAuthorVerifier` → `no_verifier`, построение журнала не падает. Для отклонённых записей (`_`, выключен, закрыт, негоден)
`verify` не зовётся. Строка лога об отказе проверяющего или его фабрики несёт только имя класса исключения: ни сообщения,
ни `repr`, ни `config`, ни запроса.
- Отказ `verify` и отказ фабрики пишутся в лог (по разу на журнал, только имя класса исключения).
- Счётчик `verifier_failed` растёт только при `author_check == "verifier_failed"`; при `no_verifier` не растёт.
- «`credential` как есть» — тот же объект, без копии.
- `verify` зовётся и тогда, когда хранилище журнала не поднялось (запись уходит в `lost_sink`); для отклонённых — нет.
- Запись, сделанная из `verify` того же потока, получает `author_check = "verifier_failed"`, счётчик `verifier_failed` растёт,
  `verify` для неё не зовётся (иначе рекурсия). Это исключение из «бросил, не dict, `check` вне набора».
- `verify` зовётся одновременно из многих потоков и обязан быть потокобезопасным. Обе строки — в docstring `IAuthorVerifier`.

## Литералы тестов защиты

Источник: поправка 83.

L1: фабрика стока; `default_storage: main`; `main`, `hot` — SQL во временной папке; `audit {storage: main, retention_sec:
31536000, cap_rows: 1000, protected: true}`; `device_command {storage: hot, delivery: queued, queue: 4096, retention_sec:
7776000, cap_rows: 500000, protected: true, collapse_events: [refuse], exclude_ops: [jog_hold]}`; `user_action`,
`command_refusal` — `{storage: hot, delivery: queued}`; `commands: {default: command_refusal}`. Строки — слой `recipe`.

1. lower: `audit {retention_sec: 2592000, cap_rows: 10}` → 31536000 и 1000; строки `audit/retention_sec/lower`,
   `audit/cap_rows/lower`; `policy_rejected == 2`; после `publish_policy` `policy()["journals"]["audit"] ==
   {"retention_sec": 31536000.0, "cap_rows": 1000}`.
2. unset: L1 `audit` без срока и потолка, рецепт `{315360000, 0}` → паспорт `None, None`, 2 строки `lower`. L1 срок 100,
   рецепт 0 → 100, `lower`; рецепт -1 → 100, `invalid`.
3. unprotect: `audit {protected: false, enabled: false}` → `True, True`; строки `protected/unprotect`, `enabled/disable`.
   `enabled: null` → `True`, `enabled/invalid`.
4. structure, каждое плечо отдельно, одна строка, L1 на месте: `journals.audit: null` → `audit/""`; `factory: "x:y"` →
   `""/factory`; `audit.storage: hot` → `audit/storage`; `default_storage: hot` → `""/default_storage`;
   `storages.main.factory: Services.journal.memory_storage:make` → `""/storages.main`; все `invalid`. КОНТРОЛЬ: новое
   `storages.extra` принято без строк.
5. old form: рецепт `{config: {retention_sec: {audit: 1}, db_path: other.db}}` → срок 31536000, `db_path` L1; строки
   `audit/retention_sec/lower`, `""/storages.main/invalid`.
6. поля: `device_command {collapse_events: [], collapse_sec: 3600, exclude_ops: [move], delivery: sync, queue: 1, retry: 0}`
   → паспорт собранного журнала `[refuse], 60.0, [jog_hold], queued, 4096, 3`; 6 строк `invalid`. КОНТРОЛЬ: те же у
   `user_action` применены.
7. raise: `audit {retention_sec: 315360000, cap_rows: 2000}` → в результате и в `passport("audit")` собранного журнала
   315360000 и 2000; `policy_rejected == 0`; ключа `rejected_overrides` в конфиге нет; `protected_floor["audit"] ==
   {retention_sec: 31536000.0, cap_rows: 1000, storage: main, delivery: sync, queue: 1024, retry: 3, enabled: true,
   collapse_events: [], collapse_sec: 60.0, exclude_ops: []}`. Плечо: L1 `allow_protected_lowering: true`, рецепт
   `{2592000, 10}` → паспорт 2592000, 10; `policy_rejected == 0`.
8. secret: `audit {retention_sec: 1, exclude_ops: [SECRET9137]}`, `storages.main.config.db_path: SECRET9137.db`; после
   `resolve`, `publish_policy`, сборки "SECRET9137" нет ни в логах, ни в `stats()["rejected_overrides"]`. КОНТРОЛЬ:
   `publish_policy` дал 3 WARNING с `retention_sec`, `exclude_ops`, `storages.main`.
9. only L1: девять ключей из рецепта (`allow_protected_lowering: true`, `author_verifier: null`, остальные — любое
   значение) → 9 строк `""/<ключ>/invalid`, значения L1 (`l1_fallback` — из L1 по правилу отката). Плечо В: L1 `author_verifier` — фабрика из модуля теста,
   проверяющий отвечает `{"check": "ok"}`; рецепт `{author_verifier: {factory: "nosuch_mod:make"}}` → в результате значение
   L1, строка `""/author_verifier/invalid`; после сборки запись в `user_action` несёт `author_check == "ok"`. КОНТРОЛЬ:
   ключ в L1 разрешает срок и потолок, `protected: false` всё равно отвергнут.
### Литералы маршрутов и сборки

L1 и формы строк — те же; нумерация продолжается.

10. routes, тег `device_command`: (а) рецепт `{x: ""}`, в L1 маршрута нет → запись в `device_command`; до первого отказа
    `"ignored" not in journals()["commands"]`; после двух отказов `x` — ровно одна строка WARNING с `'x'` и «не читается»,
    `journals()["commands"]["ignored"] == {"x": "device_command"}`; (б) L1 `{x:
    command_refusal}`, рецепт `{x: ""}` → в `command_refusal`; (в) L1 `{y: device_command}`, рецепт `{y: ""}` → значение L1,
    строка `device_command/commands.routes.y/disable`; (г) L1 `default: device_command`, рецепт `default: ""` → значение L1,
    поле `commands.default`. КОНТРОЛЬ: маршрут L1 для команды без тега действует.
    floor_reaches: рецепт `{journals.device_command.retention_sec: 1, commands.routes.x: command_refusal}` →
    `policy_rejected == 1`; отказ `x` с тегом: после `flush` 1 запись в `device_command`, 0 в `command_refusal`.
11. clamp без `resolve`: пол `verdict` = `{315360000.0, None, main, sync, 1024, 3, true, [], 60.0, []}`; паспорт `{storage:
    main, protected: true, enabled: false, exclude_ops: [x], collapse_events: [set], retention_sec: 1}` → `record > 0`;
    `enabled True, exclude_ops [], collapse_events [], retention_sec 315360000.0`; `policy_rejected == 4`, у 4 строк `layer ==
    "process"`. Плечо: паспорта нет → `passport("verdict")["protected"] is True`, `policy_rejected == 1`. КОНТРОЛЬ: без пола
    паспорт как дан.
12. routes без обхода (поправка 97), каждое плечо отдельно:
   (а) L1 `{default: command_refusal, unknown: device_command}`, рецепт `{commands: {unknown: ""}}` → `unknown` из L1, строка
   `device_command/commands.unknown/disable`; (б) L1 `{default: device_command}`, рецепт `{commands: {unknown:
   command_refusal}}` → ключа `commands.unknown` в конфиге нет, та же строка; (в) L1 `{default: device_command}`, рецепт
   `{commands: {routes: {z: ""}}}` → строк отказа нет, отказ `z` без тега: после `flush` 1 запись в `device_command`; (г) L1
   `{default: command_refusal, unknown: device_command}`, рецепт `{commands: {routes: {nosuch: ""}}}` → отказ
   `unknown_command` `nosuch`: 1 запись в `device_command`; (д) L1 `{default: device_command}`, рецепт `{commands: null}` →
   `commands.default == "device_command"`, строка `""/commands/invalid`; L1 `{default: device_command, routes: {y:
   command_refusal}}`, рецепт `{commands: {routes: null}}` → маршрут `y` из L1, строка `""/commands.routes/invalid`.
   (е) (поправка 100) L1 `{default: command_refusal, unknown: user_action}`, рецепт `{commands: {default: audit, unknown:
   device_command, routes: {x: device_command}}}` → `default` и `unknown` из L1, маршрута `x` нет; строки
   `audit/commands.default/invalid`, `device_command/commands.unknown/invalid`, `device_command/commands.routes.x/invalid`;
   (ж) L1 `{default: device_command, unknown: user_action}`, рецепт `{commands: {unknown: ""}}` → `unknown ==
   "user_action"`, строка `device_command/commands.unknown/invalid`; (з) L1 `{default: device_command, unknown:
   user_action}`, рецепт `{commands: {unknown: 5}}` → `unknown == "user_action"`, строка
   `device_command/commands.unknown/invalid`.
   КОНТРОЛЬ: L1 `{default: command_refusal, unknown: user_action}`, рецепт `{commands: {unknown: command_refusal, routes: {z:
   ""}}}` → значения рецепта приняты, строк отказа нет; отказ `z` без тега не пишется, `command_route_off == 1`. L1
   `{default: device_command}`, рецепт `{commands: {unknown: device_command}}` → принято, строк отказа нет (цель та же).
13. откат сборки (поправка 100), каждое плечо отдельно; «счётная» фабрика — фабрика теста: хранилище в памяти, считает
    `close`. Строка отката — `{"journal": "", "field": "build", "layer": "recipe", "kind": "invalid"}`.
    (а) L1 литералов, рецепт `{storages: null, journals: {user_action: {retention_sec: 5}}}` → журнал собран,
    `passport("audit")["protected"] is True`, `passport("user_action")["retention_sec"] is None` (рецепт не применён
    целиком), `stats()["rejected_overrides"] == [строка отката]`, `policy_rejected == 1`, одна строка WARNING с
    `ValueError`; то же для `storages: []` и `"x"`.
    (б) L1 без `protected`, `storages` по порядку `hot`, `main` — счётные, `default_storage: main`; рецепт `{storages: {main:
    {factory: "nosuch_mod:make"}}}` → журнал из L1, строка отката, WARNING с `ModuleNotFoundError`; до второй сборки `close`
    = 1. (в) то же L1, `wiring.Journal` подменён бросающим при первом вызове → до второй сборки `close` = 2, журнал из L1.
    (г) L1 с `main: {factory: "nosuch_mod:make"}`, любой рецепт → `make_journal_sink` бросает `ModuleNotFoundError`.
    (д) по полю, без отката: `journals.user_action.queue: 10**20` → `passport("user_action")["queue"] == 1024`;
    `journals.user_action.retry: 11` → 3; в каждом плече `passport_bad_values == 1`, строки отката нет. КОНТРОЛЬ: `queue:
    2**63 - 1` и `retry: 10` приняты, `passport_bad_values == 0`.
    (е) рецепт `{config: null}`, L1 без `protected` → `resolve` отдаёт конфиг L1 и строку `""/config/invalid`.
    (ж) L1 литералов, рецепт `{journals: {user_action: {retention_sec: 5}}}`, `publish_policy(resolved)`, сборка →
    `stats()["storages"]["hot"]["policy_current"] is True`, строки отката нет.
