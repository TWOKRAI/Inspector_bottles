# После 1.0

`reconfigure` (1.5d), шов смены секции (1.5b), пробный разбор (1.8b), бюджет обхода `data` (1.1e), заметки задачам после 1.0. В 1.0 не делается.

## `reconfigure` в 1.0 (заглушка)

Источник: поправки 13, 73.

- `IJournal.reconfigure(section: dict, /) -> dict` объявлен; до 1.5d отвечает
  `{"applied": [], "needs_restart": [], "rejected": {}, "config_rev": <текущая>}` и не бросает.

## `reconfigure`: форма и коды (1.5d)

Источник: поправки 2, 4, 66.

`IJournal.reconfigure(section: dict, /) -> dict`, не бросает: `{"applied": [путь], "needs_restart":
[путь], "rejected": {путь: код}, "config_rev": str}`; путь — `journals.<имя>.<поле>` или ключ верхнего уровня. Коды:
`unknown_field`, `invalid`, `protected`, `reserved` (имя на `_`). Горячие поля — сразу в этом процессе; поля политики,
холодные, `storages`, `default_storage`, `author_verifier`, удаление журнала — `needs_restart` (политику публикуют только
запуск и смена топологии, Д7); новый журнал на существующем хранилище — `applied`; запрет выше проверяется раньше
(`protected`). Фреймворк зовёт `reconfigure` на **каждую** смену разрешённой секции — `config.reload` и истечение
сессионного слоя L3 (`session_ttl_sec`, умолч. 300 с, `observability_layers.py:37-41`); после истечения журнал и `config_rev`
возвращаются к нижнему слою. Постоянная правка — существующим `observability.persist` (L2). Своей команды настройки нет.
- `section` — это `documents.config`; проходит ту же подготовку, что в фабрике (ленивый импорт из `wiring` внутри метода:
  иначе цикл). `applied` — отличия от действующего состояния; `needs_restart` — отличия холодных полей и полей политики от
  конфига сборки; неизменённый ключ не попадает никуда. `unknown_field` — только ключ не из схемы и не из сборки; изменённый
  `purge_interval_sec` → `needs_restart`. Коды и порядок: `reserved`, `unknown_field`, `invalid`, `protected`, затем
  `needs_restart`. Не-dict → пустой ответ с текущей `config_rev`. `config_rev = config_revision(переданная секция)`, даже если
  часть отвергнута. Повторный вызов с секцией сборки возвращает паспорта и `config_rev` к значениям сборки.
- `protected_floor`, `commands_floor`, `allow_protected_lowering` берутся только из конфига сборки; эти ключи и
  `rejected_overrides` в `section` не действуют; отличие от сборки → `rejected[ключ] = "invalid"`. Отсутствие этих ключей
  в `section` — не отличие.
- Пути: `journals.<имя>.<поле>`; новый журнал в `applied` — `journals.<имя>`. У защищённого понижение, `protected: false`,
  `enabled: false`, смена `storage` → `protected`; паспорт не-dict → `rejected["journals.<имя>"] = "invalid"`. Команды:
  принятая смена — `commands` в `applied`; увод из защищённой цели → `rejected["commands.default" | "commands.routes.<c>"]
  = "protected"`, в том числе когда секция убрала маршрут L1.
- Горячий ключ `commands`: таблица заменяется одним присваиванием; под `_stats_lock`: `command_route_bad` += негодные,
  набор предупреждённых целей очищается (и при добавлении журнала тоже); путь `commands` в `applied`. Слой выше L1 не уводит
  команду из защищённой цели L1 (`routes[c]`, иначе `default`): остаётся L1, `rejected[путь] = "protected"`.
- Пол — `protected_floor` конфига сборки; нет его — значения сборки.

## `reconfigure`: замки и применение

Источник: поправка 66.

- `_states_lock` берётся только на вставку состояния, других замков внутри нет.
- `reconfigure` — целиком под `_reconf_lock` (порядок: `_reconf_lock` → `state.lock` → `_stats_lock`) и внутри
  `_enter()/_leave()`; после `close` ничего не меняет и потоков не создаёт; строки лога — вне замков; очередь не ждёт.
- Объявленный журнал: одно присваивание `state.passport = state.passport.model_copy(update=<горячие поля>)`; холодные поля,
  срок, потолок, замок, воркер и счётчики прежние. Включение `queued`-журнала без воркера: воркер раньше паспорта. Новый
  журнал: `worker` → `delivery` → `passport` → `known=True` последним; объект состояния не заменяется.
- `collapse_events` проходит `_drop_never_collapsed`. При `enabled → false` и смене `collapse_events`/`collapse_sec` серии
  закрываются со сводкой под `state.lock`; писатель серии перечитывает паспорт под замком. Записи, прошедшие проверку
  `enabled` до замены, дописываются; очередь выключенного журнала сливается.
- `reconfigure_applied`, `reconfigure_rejected` растут на число путей; вместе с `policy_rejected` — в `STATS_KEYS`.

## Шов фреймворка (1.5b)

Источник: поправка 66.

- `wire_document_sink`. Базовая секция — `documents` слоя app (`layers.app`), если это dict с непустой `factory`; иначе
  разрешённая (как сегодня). Сток строится из базовой. Если у построенного стока нет вызываемого `reconfigure`, а
  разрешённая секция отличается от базовой, этот сток закрывается (`close`, если есть; отказ `close` — предупреждение с
  именем класса), и сток строится из разрешённой; хука нет. Так чужая фабрика получает слои выше L1, как сегодня (в этом
  случае она вызывается дважды). `purge_interval_sec` фреймворк берёт, как сегодня, из разрешённой секции.
- Есть `reconfigure` → после `bind_process` ставится `layers.documents_apply = <замыкание>`. Аргумент замыкания —
  `documents.config` (нет — `{}`). «Прошлая» засевается копией `config`, отданного фабрике. Равна прошлой — `reconfigure` не
  вызывается, замыкание возвращает `None`. Иначе вызывается `sink.reconfigure`, атрибут берётся в момент вызова; при успехе
  «прошлая» = переданная. После установки замыкание один раз вызывается с разрешённой секцией (старт идёт тем же путём;
  отказ — предупреждение, старт не падает). Сравнивается только `documents.config`; `factory` холодный. Зовёт его общая воронка
  `observability_reload._rebuild_and_apply` под `layers.lock` (дорог четыре: `config.reload`, возврат L3, watcher файла и
  спутника, сброс PM при switch). Исключение не выходит наружу: предупреждение только с именем класса, «прошлая» не
  обновляется, ответ несёт `journal={"error": <класс>}`. `ObservabilityLayers.__getstate__` снимает `documents_apply`.
- Ответ `config.reload` получает ключ `journal` (результат `reconfigure`), только когда он вызывался; `success` команды от
  `rejected` не зависит. При `expanded["journal"]` на дороге `config.reload` — одна запись `_journal_audit("config.reload",
  "documents", reason)`; возврат по сроку и watcher новой записи не пишут. `reason` — `"journal_failed"`, если в `journal`
  есть ключ `error`, иначе `""`; непустой `rejected` запись неуспешной не делает.
- `documents.config.commands.routes` добавляется в `OPAQUE_LAYER_PATHS`: имена команд с точками иначе не истекают. Следствие:
  верхний слой заменяет таблицу маршрутов целиком (это слои фреймворка на процессе; `resolve_journal_config` сливает
  `routes` рекурсивно, 1.5 п. 1).

## Точки подмены и наблюдения для тестов (1.5b)

Источник: поправка 66.

- Сток — результат `wire_document_sink(svc)`; стек — `process_observability_layers(svc)`. L1 — ключ конфига процесса
  `observability_app`; «спутник» в тесте — слой L2, ключ `observability_override`.
- Команда — настоящий обработчик `config.reload` из `BuiltinCommands`; возврат — `sweep_session_ttl(svc)` со сдвинутым
  `layers.clock`.
- Watcher — `make_observability_on_reload(layers=layers)(cfg)`, где `cfg.get(ключ, умолчание)` отдаёт секцию
  `observability`; сброс PM — прямой `apply_observability_layers(layers, origin="switch")`.
- Шпион и бросающая подмена — заменой `sink.reconfigure` после сшивки (стартовый вызов в счёт не входит). Предупреждение
  идёт через `log_warning`/`_log_warning` процесса. Маршрут — `sink.journals()["commands"]["routes"]`.

## Пробный разбор `journal.classify` (1.8b)

Источник: поправки 86, 89.

- `IJournal.classify(fields: dict, /) -> dict` — ничего не пишет, счётчиков не меняет. Ответ:
  `{"group": str, "by": "rule" | "hint" | "none", "rule": int | None, "hint": str, "config_rev": str}`. `rule` — номер
  правила в разобранной таблице (с 0). `hint` — подсказка после укорочения или `""`. Не dict — как `{}`.
- Команда `journal.classify` (`JournalClassifyParams`: `fields: dict`), область `process`; операция `classify` инструмента
  `journal` в `backend_ctl` (только чтение). `NullJournal.classify` — `{"group": "", "by": "none", "rule": None, "hint": "",
  "config_rev": ""}`.

## Бюджет обхода `data` (1.1e)

Источник: поправки 13, 28, 34.

- `TRAVERSAL_BUDGET = 16 * DATA_CAP_BYTES` (131 072): +1 за узел, плюс длина строки или `bytes`, плюс длина каждого ключа.
  Превышение → `data = {"_truncated": True, "_bytes": 0, "_head": ""}`, `data_normalized` +1, запись не теряется.
- В пределах бюджета форма прежняя: `{"_truncated": True, "_bytes": <настоящий размер>, "_head": <начало>}`.
**Цена.** Каждое значение внутри `data` (контейнер и лист; сам корневой `data` — нет) стоит 1. Сверх того: `str`, `bytes`,
`bytearray` — длина; `memoryview` — `nbytes`, до `tolist()`; `int` — `bit_length() // 4`, до приведения; значение,
ушедшее в `str(v)`, — длина результата; ключ словаря — длина строки ключа. Превышение — строго больше
`TRAVERSAL_BUDGET`.

**Края.** `data = {"s": "x" * 131070}` — в пределах: `_bytes` 131079. `"x" * 131071` — сверх: `_bytes` 0, `_head` пуст.
`data = {"r": [b"a" * 70_000] * 2}` — сверх. `data_normalized` — плюс 1 к уже посчитанным приведениям.

**Что бюджет не ограничивает (1.0).** `str()` на общих кортежах внутри ключа или `set`; `summary` и `event`; пачка из N
записей платит N раз; `array.array` разворачивается `tolist()` до счёта. Строка длиннее ~128 КБ теряет весь `data`
вместе с `_head`.

## Прочее, что не в 1.0

Источник: поправки 34, 49.

- Направление 3.4 (не литерал): порт `IReadGuard.check(request) -> {"allow": bool}`, ключ
  `JournalSinkConfig.read_guard = {"factory", "config"}` (как `author_verifier`); нет ключа — читать можно всем;
  `credential` в `JournalReadParams` и в параметрах `journal.journals` — аддитивно с 3.1 п. 4.
- Задачи 1.1e и 4.3 — после 1.0.
- 2.4: фильтры раздела отказов — `op`, `reason_code`, `origin`, `process` (сверить, что фильтры берутся из
  `capabilities.filter`). Поведение на `denied` — `screen.md`.
- 1.5b: тест на настоящих объектах — `config.reload` меняет маршрут.

## Заметки задачам после 1.0

Источник: поправки 86, 89.

- 2.2: дерево групп слева, щелчок — отбор `prefix`; щелчок по заголовку колонки шлёт `order` в хранилище; сортировка одной
  страницы — только при `unsupported`. В 1.0 колонка «Группа» показывает заголовок из каталога, простой
  выбор группы — 2.1a; дерево — 2.2.
- 2.4: фильтры из `capabilities`; строка поиска — только если хранилище умеет `text`.
- 2.5: живой хвост через несколько хранилищ — по `pos` каждого хранилища; `ts` — только порядок внутри страницы.
- 3.4: права чтения — по паре «журнал + префикс группы»; каталог и правила защищённых журналов — только L1.
- 5.2, 5.4 (2.0): журналы `log`, `error`, `stats`; группа — правилом по `source` с окончанием `.*`.
- Новые направления без карточек: 2.9 виды окна (~0,5M), 5.11 текст в SQL — FTS5 `unicode61` (~0,6M), 5.12
  `journal.regroup` (~0,4M), 5.13 счёт по группам — способность `count` (~0,3M).
