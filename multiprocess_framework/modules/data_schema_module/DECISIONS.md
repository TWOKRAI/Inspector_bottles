# DECISIONS.md — `data_schema_module`

Локальные архитектурные решения модуля. Глобальные правила фреймворка — в [`../../DECISIONS.md`](../../DECISIONS.md).

---

## ADR-DS-001 (was ADR-120): Удаление `_compat.py`
- Дата: 2026-04-09
- Статус: принято
- Контекст: Файл реэкспортировал символы для «старого» API; grep по текущий каталог не показал внешних импортов из `_compat`. Все потребители используют `from data_schema_module import …`.
- Решение: Удалить `_compat.py`; публичный контракт остаётся в `__init__.py` и канонических пакетах.
- Причина: Меньше мёртвого кода и дублирования путей импорта.
- Отклонённые альтернативы: Оставить файл «на всякий случай» — отклонено.

---

## ADR-DS-002 (was ADR-121): Удаление shim-директорий и re-export файлов
- Дата: 2026-04-09
- Статус: принято
- Контекст: После рефакторинга v2.0 остались переходные обёртки: `fields/`, `utils/`, `registry/register_discovery.py`, `registry/registers_scanner.py`, `storage/file_storage.py`, тонкие re-export в `extensions/storage_manager.py` и `extensions/process_data_container.py`. Дублировали канонические пути (`core/`, `serialization/`, `container/`, `registry/discovery.py`, `storage/`).
- Решение: Удалить shims; внутренние импорты и тесты перевести на канонические модули. Функция `_class_name_to_snake` перенесена в `registry/discovery.py` (раньше только в `registers_scanner.py`). `FileStorage` в `storage/__init__.py` импортируется из `serialization/file_storage.py`.
- Причина: Однозначные пути, меньше файлов и расхождений с `core/`.
- Отклонённые альтернативы: Оставить shims бессрочно — отклонено.

---

## ADR-DS-003 (was ADR-122): Удаление `tests_backup/`
- Дата: 2026-04-09
- Статус: принято
- Контекст: Устаревшие тесты со старыми путями (`fields/register_base` и т.д.).
- Решение: Удалить каталог целиком; регрессии покрыты актуальными тестами в `tests/`.
- Причина: Шум и ложное ощущение покрытия.
- Отклонённые альтернативы: Починить backup-тесты — отклонено (дублирование).

---

## ADR-DS-004 (was ADR-123): `extensions/` — только явный импорт
- Дата: 2026-04-09
- Статус: принято
- Контекст: Расширения (versioning, factory, tools, metrics-shim к `core.metrics`, api-обёртки) не входят в top-level `data_schema_module.__init__`.
- Решение: Сохранить `extensions/` для опциональных компонентов; `StorageManager` и `ProcessDataContainer` импортировать из `data_schema_module.storage` (реализация в `storage/`), не через удалённые shim-файлы в `extensions/`.
- Причина: Зависимости от `process_module` и др. остаются изолированными; ядро без лишних side effects при `import data_schema_module`.
- Отклонённые альтернативы: Реэкспорт StorageManager снова в корень пакета — отклонено (нарушает слойность).

---

## ADR-DS-005: Декомпозиция `interfaces.py` по sub-package'ам
- Дата: 2026-05-11
- Статус: принято
- Контекст: До этой даты все 17 Protocol/ABC контрактов жили в одном корневом `interfaces.py` (594 LOC). Это удобно для импорта (`from data_schema_module import ISchemaRegistry`), но плохо для понимания границ: `IVersionManager` сидит рядом с `ISchema` и `IRegisterStorage`, у каждого слоя нет своего «лица». Также при добавлении нового интерфейса непонятно, куда его класть концептуально — все попадает в один monolith.
- Решение: Контракты разнесены по sub-package'ам по принципу «контракт живёт там же, где его реализация»:
  - `core/interfaces.py` — `ISchema`, `ISchemaAdapter`, `HasBuild`, `IDataValidator` (фундамент без внешних зависимостей).
  - `registry/interfaces.py` — `ISchemaRegistry`, `ISchemaManager` (реестр + legacy).
  - `serialization/interfaces.py` — `IDataConverter`, `ISchemaStorage`, `IAsyncSchemaStorage` + legacy aliases `IRegisterStorage` / `IAsyncRegisterStorage`.
  - `storage/interfaces.py` — `IStorageManager` (зависит от `process_module`).
  - `versioning/interfaces.py` — `IVersionManager` (зависит от `config_module`).
  - `tools/interfaces.py` — `IVisualizationFormatter`, `IDocumentationFormatter`, `ISchemaVisualizer`, `ISchemaDocumentationGenerator`.

  Корневой `interfaces.py` (86 LOC) превращён в **агрегатор-фасад**: реэкспортирует все 17 контрактов из sub-package'ов. Импорты `from data_schema_module.interfaces import ISchemaRegistry` продолжают работать без изменений в потребляющем коде. Внутренние импорты внутри модуля переписаны на локальные пути (`from .interfaces import ISchemaManager` в `registry/schema_registry.py`, `from ..core.interfaces import HasBuild` в `container/config_converters.py` и т.п.) — это разрешает проблему циклической инициализации при загрузке корневого `interfaces.py`.

  Backward compat: `core/interfaces.py` теперь содержит только 4 core-контракта (не 17 как раньше). Старые потребители `from data_schema_module.core.interfaces import ...` для не-core контрактов сломаются — но в кодовой базе таких импортов нет (проверено grep'ом перед изменением); единственным внутренним потребителем был `core/__init__.py`, обновлён.

- Причина: Каждый слой получил своё «лицо контракта»; добавление нового интерфейса теперь однозначно — кладётся туда, где его реализация. Корневой `interfaces.py` всё ещё работает как единая точка импорта (R-1 «единый канал»), но за ним стоит структурированная декомпозиция. Подготавливает почву для возможного будущего carve-out `tools/` в отдельный top-level модуль (его контракты уже изолированы).
- Отклонённые альтернативы:
  - **Оставить монолит** — терпимо, но затрудняет понимание границ и добавление нового интерфейса.
  - **Полностью удалить корневой `interfaces.py`** — сломает 43 файла-потребителя с импортами `from data_schema_module.interfaces import ...`. Стоимость миграции не окупается выигрышем.
  - **Использовать `__getattr__` (PEP 562) в корневом `__init__.py`** — lazy-loading через `__getattr__` сокращает import-time, но добавляет неявность; для interfaces (легковесные Protocol/ABC) overhead отсутствует.

---

## ADR-DS-006: Фасадный импорт — единственный канал для core-символов
- Дата: 2026-05-11
- Статус: принято
- Контекст: До этой даты потребители вне `data_schema_module/` импортировали core-символы (`SchemaBase`, `RegisterBase`, `FieldMeta`) и через корневой фасад, и через прямые пути в подпакеты: `from multiprocess_framework.modules.data_schema_module.core.field_meta import FieldMeta` и т.п. (11 файлов в `multiprocess_prototype/`, `Services/`, `multiprocess_framework/modules/process_module/tests/`). Это создавало лишние file-to-file edges в DSM и нарушало правило R-1 «единый канал импортов»: при reorg core/ потребители ломались напрямую, минуя фасад.
- Решение: Для core-символов, объявленных в корневом `__init__.py.__all__` (`SchemaBase`, `RegisterBase`, `FieldMeta`, `FieldRouting`, `register_schema`, `DataConverter`, …), фасадный импорт через корень модуля — **единственный разрешённый канал** из кода вне `data_schema_module/`. Прямые импорты `from data_schema_module.core.X import Y` для public API запрещены.

  Sed-миграция 11 файлов выполнена: `from data_schema_module.core.field_meta import FieldMeta` → `from data_schema_module import FieldMeta` (то же для `core.schema_base import SchemaBase/RegisterBase`).

  Исключения (где прямой подпакет-импорт обязателен — это **opt-in зависимости** по ADR-DS-004):
  - `from data_schema_module.storage.storage_manager import StorageManager` — зависит от `process_module`, не в корневом фасаде.
  - `from data_schema_module.extensions.versioning import VersionManager` — зависит от `config_module`.
  - `from data_schema_module.extensions.factory import ModelFactory` — динамическая фабрика, opt-in.
  - `from data_schema_module.extensions.models import ComponentDNA, BaseComponentModel` — модели компонентов.
  - `from data_schema_module.extensions.tools import SchemaVisualizer, SchemaDocumentationGenerator` — визуализация.

  Внутренние импорты внутри `data_schema_module/*` (относительные `from .core.field_meta import ...` или `from ..core.X import Y`) — нормальное явление, правило не касается них.

- Причина: Единый канал импортов даёт три полезных свойства:
  1. **Стабильный публичный контракт** — реорганизация подпакетов (move/rename внутри `core/`) не ломает потребителей.
  2. **Меньше file-to-file edges в DSM** — sentrux modularity улучшается.
  3. **Соответствие R-1 фреймворка** — то же правило применяется ко всему `multiprocess_framework`.

- Отклонённые альтернативы:
  - **Запретить вообще все прямые импорты подпакетов** (включая extensions/storage) — нарушает ADR-DS-004, делает зависимость от `process_module` неявной.
  - **Не вводить правило, оставить как есть** — те же файлы при следующем рефакторинге снова разбредутся по прямым путям; cleanup без правила = временная мера.
  - **Lint-rule на CI** — преждевременно; рекомендация в DECISIONS + grep в `validate.py` достаточны на этом этапе.

---

## ADR-DS-007: Канонический `deep_merge` — единственная реализация deep-merge словарей

- Дата: 2026-07-11
- Статус: принято
- Контекст (C5 / дубль D3 аудита дублирования): в проекте жили три независимые
  реализации глубокого слияния словарей:
  1. `data_schema_module.merge_with_defaults` — shallow-copy defaults, overlay по ссылке;
  2. `config_module.tools.deep_merge` — самопровозглашённый «канон» с deepcopy,
     `copy_base` и `list_strategy` (самый generic);
  3. `multiprocess_prototype…schemas._deep_merge` — `dict(base)` shallow, без опций.

  Наблюдаемый `==`-контракт у всех трёх совпадает (приоритет overlay, рекурсия
  вложенных dict, замена списков и скаляр↔dict, None перезаписывает). Отличались
  только семантикой копирования (shallow vs deepcopy → aliasing вложенных ссылок).

- Решение: единственный источник истины — **`deep_merge`** в
  `core/helpers.py` (сигнатура перенесена без изменений из config-версии:
  `deep_merge(base, overlay, *, copy_base=True, list_strategy="replace")`).
  Остальные — тонкие делегаты с сохранёнными сигнатурами и импорт-путями:
  `merge_with_defaults` (deep=True → `deep_merge(defaults, data)`; deep=False
  shallow-путь оставлен как есть), `config_module.tools.deep_merge`,
  `schemas._deep_merge`.

- Причина выбора data_schema (а не более generic config-версии): `config_module`
  уже импортирует из `data_schema_module` (`config.py` → `merge_with_defaults`).
  Канон в config заставил бы `data_schema` импортировать config → **цикл модулей**.
  Слой диктует: примитив живёт в нижнем модуле, верхние делегируют вниз.

- Поглощённые различия: shallow→deepcopy. Раньше `merge_with_defaults(proc_dict,
  DEFAULT_PROCESS_SCHEMA)` разделял вложенные ссылки с модульной константой
  `DEFAULT_PROCESS_SCHEMA` (латентный aliasing-риск). Канон делает deepcopy —
  результат полностью изолирован; `==`-контракт не изменён, все тесты зелёные
  без правок ожиданий (1100 passed). `list_strategy="append"` теперь доступен
  всем потребителям.

- Отклонённые альтернативы:
  - **Канон = `config_module.tools.deep_merge`** (по «самый generic») — создаёт
    цикл config↔data_schema, отклонено.
  - **Новый нейтральный модуль под merge** — избыточно для одной функции;
    задача требовала выбрать одну из трёх существующих.
  - **Удалить старые пути импорта** — нарушает обратную совместимость (20+
    call-sites), отклонено в пользу тонких делегатов.
  - **Оставить `state_store` `_deep_merge_inplace`** вне scope — сознательно: это
    path-based tree-merge с генерацией Delta (граница жизненного цикла, N2
    аудита), не общий примитив-словарь.

---

## ADR-DS-008: UI-hints каталог FieldMeta (`ui_group`/`ui_order`/`ui_hidden`) — без отдельного `ui_widget`

- Дата: 2026-07-11
- Статус: принято
- Контекст (D-6 / NEW-5, `plans/current-path/review-2026-07-11.md`): для декларативной
  генерации форм из схемы (`build_form_for_schema`,
  `multiprocess_prototype/frontend/forms/form_builder.py`) не хватало трёх presentation-hints
  на уровне поля: группировка (`ui_group`), порядок (`ui_order`) и «не показывать в
  конкретной форме» (`ui_hidden`). Спецификация задачи также называла четвёртый
  hint — `ui_widget` (widget-подсказка для резолвера kind в
  `forms/factory/kinds.py`). Однако `FieldMeta` уже содержит атрибут `widget`
  (`core/field_meta.py`), который решает ровно эту задачу и был выделен как
  «единственный источник widget→kind» отдельным более ранним рефакторингом
  (коммит `09191e37`: «дублирование widget→kind маппинга в FieldMeta и factory —
  единый источник обязателен»; до этого поле называлось `ui_hint`, переименовано
  в `widget` коммитом `f959b505`).
- Решение:
  1. Добавлены три новых **аддитивных** слота `FieldMeta`: `ui_group: str | None
     = None`, `ui_order: int | None = None`, `ui_hidden: bool = False`.
     Прокинуты в `to_dict()`. Дефолты не меняют поведение существующих схем.
  2. `FieldInfo` (`registers_module/core/field_info.py`) получил
     convenience-свойства `ui_group`/`ui_order`/`ui_hidden`/`ui_widget`,
     зеркалящие существующий паттерн `title`/`min_value`/`max_value`/`unit`.
     `ui_widget` — **не новый атрибут FieldMeta**, а свойство-алиас, читающее
     `meta.widget`.
  3. `_resolve_kind` (`forms/factory/kinds.py`) уже читал `meta.widget` как
     приоритетную подсказку (шаг 0 резолва) — усилен: неизвестное значение
     теперь логирует `WARNING` перед graceful fallback на type-dispatch (было —
     молчаливый fallback).
  4. Новый публичный хелпер `build_form_for_schema(schema_cls, parent=None,
     **kwargs)` (`multiprocess_prototype/frontend/forms/form_builder.py`)
     использует все четыре hints и делегирует построение существующему
     `build_form_for_register` — `CardsFieldFactory`/builders (7a) не
     переписываются и не дублируются (freeze-tier 7b/7c/7d по вердикту G2,
     `plans/2026-07-06_constructor-master/e4-forms-mechanism-diff.md`, не
     затронут).
- Причина: заводить отдельный `FieldMeta.ui_widget` означало бы воспроизвести
  ровно тот дубль widget→kind-подсказки, который проект уже устранял ранее
  (см. контекст выше) — два параллельных поля с одинаковым назначением рано
  или поздно разойдутся (один задан, другой — нет; который выигрывает?).
  `widget` уже покрыт тестами (`TestFieldMetaWidgetAliases`,
  `TestResolveKind`) и живёт на прод-пути. `ui_widget` как свойство-алиас на
  `FieldInfo` даёт нужное имя для документации/`build_form_for_schema` без
  второго источника истины.
- Отклонённые альтернативы:
  - **Завести `FieldMeta.ui_widget` как отдельный атрибут, `widget` —
    deprecated-алиас** — отклонено: `widget` используется в проде
    (`pilot_widgets`, характеризационные тесты F.5), миграция всех сайтов
    ради переименования не входит в объём NEW-5 и не даёт функциональной
    ценности.
  - **`ui_hidden` = алиас `FieldMeta.hidden`** — отклонено: `hidden` управляет
    видимостью на уровне модели вместе с `access_level`
    (`is_visible(access_level)` — доступ к данным), а `ui_hidden` — чисто
    presentation-фильтр конкретной сгенерированной формы (поле может быть
    видимым/редактируемым в модели, но не нужным в ЭТОЙ форме). Смешение
    привело бы к тому, что скрытие поля в одной форме случайно скрывало бы
    его в другой.
  - **Группировка через новый API вместо переиспользования `category`** —
    отклонено: `build_form_for_register` уже умеет группировать по
    `FieldInfo.category` в `QGroupBox`; `build_form_for_schema` подменяет
    `category` на `ui_group` (`dataclasses.replace`) только для рендера —
    ноль нового кода группировки, ноль риска рассинхронизации двух
    параллельных реализаций.

---

## ADR-DS-009: `core/metrics.py` — заморозка S-27 с голосом и потолком
- Дата: 2026-08-26
- Статус: принято
- Контекст (Ф5 плана `plans/observation-port/plan.md`, Task 5.1/5.4): `MetricsCollector`
  (`core/metrics.py`) — самостоятельный in-memory сборщик чисел, не связанный ни со
  `StatsManager`, ни с портом наблюдений Ф5. План изначально считал его без боевых
  вызывающих; инвентарь Task 5.1 это опроверг — **14 боевых сайтов**
  (`factory/model_factory.py` — 9, `registry/schema_registry.py` — 5), а замеры
  воспроизведения 2026-08-26 показали: глобальный `_metrics_collector` наполнен уже
  на импорте (22 счётчика `data_schema.schema_registered_*`), `_timings` растёт на
  каждый `record_timing` без потолка (~35 байт/запись), а читателей `get_metrics()` и
  вызовов `reset()` в боевом коде — ноль. Правила проекта («FREEZE, не KILL»,
  «неиспользуемый путь — тоже контракт») запрещают тихое удаление; хозяин решил
  заморозить механизм явно, а не оставлять немым накопителем без потолка.
- Решение:
  1. `TIMINGS_CEILING = 1000` — литерал-потолок записей `_timings` НА КЛЮЧ (модульная
     константа, не расчёт из кода под тестом).
  2. При упоре в потолок отбрасывается НОВАЯ запись (старые остаются) — у тайминга
     нет «последнее важнее», а усечение хвоста даёт стабильную по времени выборку
     начала вместо дрейфующего скользящего окна; отбрасывание старых стоило бы
     O(n)-сдвига списка на каждой записи горячего пути.
  3. Потеря считается явно (`self._timings_dropped[key]`) и видна публично через
     `get_metrics()["timings"][key]["dropped"]` — не молчит.
  4. Голос `DEBUG` (не `WARNING` — понижено правкой по ревью Ф5, S7: голос звучит на
     ИМПОРТЕ пакета, то есть по одной строке на каждый процесс сборки и на любой CLI,
     импортирующий модуль, а сообщает СТАТИЧЕСКИЙ факт кода, а не рантайм-происшествие;
     всегда-истинный `WARNING` приучает не читать `WARNING`'и) «…никто не читает…»
     звучит РОВНО один раз за жизнь экземпляра через дверь `_fallback.FallbackLogger(__name__)`
     (с 2026-11-12; до того — `get_std_logger(__name__)`; не голый `logging.getLogger` — та
     же причина, что у Ф6.2/Ф6.3: у stdlib-root в процессах фреймворка нет хендлеров).
  5. `record_metric` перестал значить «перезаписать» и стал counter-семантикой
     (`prev_value + value`), как `increment` — три `record_metric(name, 1)` дают
     `value == 3`. Проверено перед правкой: ни один боевой сайт и ни один
     существующий тест репозитория не вызывает `record_metric`/`MetricsCollector.
     record_metric` напрямую — все 14 боевых вызывающих идут через
     `record_timing`/`increment_metric`, так что смена семантики никого не задела.
  6. Экземпляр потокобезопасен (`RLock` на всё мутируемое состояние, включая флаг
     голоса) — глобальный `_metrics_collector` общий на процесс.
  7. Логгер подтягивается **лениво** (с 2026-11-12 — `FallbackLogger.resolve()` внутри
     `_std_logger()`; прямого импорта `logger_module` в файле нет, ни на уровне модуля, ни
     в теле функции; до того — ленивый импорт `get_std_logger` там же):
     `core/metrics.py` грузится как часть `core/__init__.py`, то есть на
     LAYER 0 инициализации `data_schema_module`, а `logger_module` (через
     `configs/logger_manager_config.py` → `channel_routing_module`) на этом же
     старте тянет `from ...data_schema_module import SchemaBase` — модульный импорт
     `get_std_logger` здесь даёт тот же цикл «partially initialized module», что уже
     описан в whitelist `test_std_logger_guard.py` для `registry/discovery.py` и
     `registry/process_registry.py` (проверено воспроизведением: fresh `import
     data_schema_module` падает `ImportError`, если импорт не отложен до первого
     вызова).
- Шов `data_schema_module -> logger_module` через дверь (2026-11-12, ветка
  `fix/framework-acyclicity`): `core/metrics.py` и `core/field_meta.py` пишут через
  `_fallback.FallbackLogger(__name__)`, прямых импортов `logger_module` у них нет
  (страж — `tests/test_logger_seam_no_direct_logger_import.py`).
  1. **Резолв идёт ДО флага голоса.** `_std_logger()` зовёт `FallbackLogger.resolve()` под
     `try/except ImportError` и только при успехе отдаёт логгер; сборщик ставит
     `_voice_sounded` после этого. На каждом обычном импорте пакета первый резолв трижды
     заходит рекурсивно под `RLock` и попадает в кольцо `logger_module -> channel_routing_module
     -> data_schema_module`; без резолва под `try` запись бросила бы уже после флага (голос
     проглочен), а «`logger_module` первым» в чистом процессе даёт rc=1 (`ImportError: cannot
     import name 'ChannelRoutingManager' from partially initialized module`). Страж —
     `test_logger_module_first_survives_the_voice_ring` и
     `test_std_logger_returns_none_instead_of_raising_on_a_circular_import`.
  2. **stdlib-имя логгера этих двух модулей теперь БЕЗ префикса `mpf.`**
     (`multiprocess_framework.modules.data_schema_module.core.field_meta` / `...core.metrics`,
     было `mpf.<то же>`). Это только запасное имя без менеджера; `module=` записи и файловый
     маршрут при живом менеджере не изменились (A/B ревью Opus, побайтно).
  3. **Единственный санкционированный шов** — ленивое ребро двери
     `_fallback.py -> logger_module/adapters/std_facade.py`
     (`SANCTIONED_SEAMS` в `modules/tests/test_import_cycles_ratchet.py`). Храповик по швам
     меряет циклы framework без него (38 -> 19 файлов в наибольшей SCC этим швом), строгий —
     со всеми рёбрами. Список швов растёт ТОЛЬКО записью здесь, а не правкой теста.
- Причина: контракт назначен владельцем ДО реализации (Task 5.4) — потолок и явная
  потеря числа не дают сборщику расти в пустоту, голос делает молчаливый факт
  («никто не читает») видимым один раз, а не спамом на каждый вызов.
- Отклонённые альтернативы:
  - **Удалить `MetricsCollector` целиком** — отклонено: 14 боевых вызывающих сломались
    бы, а правило проекта прямо запрещает удаление вместо заморозки для
    неиспользуемого-но-живого пути.
  - **Отбрасывать старые записи вместо новых при упоре в потолок** — отклонено: дало
    бы скользящее окно вместо стабильной выборки начала и стоило бы O(n) на каждую
    запись горячего пути (сдвиг списка), тогда как отбрасывание хвоста — O(1).
  - **Модульный импорт `get_std_logger` на верхнем уровне файла** — отклонено:
    воспроизведённый циклический `ImportError` (см. решение, п.7); ленивый импорт
    внутри `_std_logger()` резолвится к моменту первого вызова, когда граф модулей
    уже собран.

## ADR-DS-010: Правила значения данными в `FieldMeta(rules=...)` + атомарная запись `apply_values`
- Дата: 2026-10-02
- Статус: принято
- Контекст (Task 1b.2d-2, `plans/2026-09-22_gui-service/task-1b2d.md`): копия регистра на
  GUI-стороне (`RegistersManager.from_catalog`) строится из `FieldInfo` + `FieldMeta`;
  python-код класса (`field_validator`/`model_validator`) туда не доезжает, и копия
  принимала то, что оригинал отвергает (`otel_export`, `line_filter`). Второй дефект:
  pydantic v2 `validate_assignment` кладёт значение ДО model-after-валидатора и не
  откатывает его — `update_field` возвращал `(False, err)`, а отвергнутое значение
  оставалось в регистре. Третий: валидатор otel печатал введённый адрес в тексте отказа
  (`http://user:pass@host` утекал бы в журнал).
- Решение:
  1. `FieldMeta(rules=...)` — ЗАКРЫТЫЙ словарь: `strip`; `pattern` + `pattern_message`
     (`re.fullmatch` по строке); `value_pattern` (+ `pattern_message`, `re.fullmatch` по
     каждому значению `dict`, сообщение называет КЛЮЧ); `choices_map` (поиск по
     `value.upper()`, не `casefold`; промах — отказ; значение заменяется каноничным);
     `le_field` (значение ≤ названного поля, `None` с любой стороны — пропуск).
     Неизвестный ключ в конструкторе → `ValueError`; в `from_dict` — отбрасывается с
     предупреждением в журнал (GUI старше хаба не теряет копию регистра целиком).
     Пополняется только по реальной нужде.
  2. Поле-уровневые правила исполняет after-валидатор в
     `FieldMeta.__get_pydantic_core_schema__` — ТОЛЬКО при непустых правилах уровня поля;
     поле без правил получает схему без изменений (130 наследников `SchemaBase` не платят).
     Нестроковый вход в строковое правило → `ValueError` (= `ValidationError`), не
     `AttributeError`. `le_field` — межполевое, исполняется в
     `SchemaBase._check_field_constraints`.
  3. Тексты отказа правил не печатают введённое значение; ключ словаря (`value_pattern`)
     печатается — он тоже часть ввода, это принято спекой.
  4. `SchemaMixin.apply_values(values) -> (bool, str | None)`: снимок затронутых ключей
     `__dict__` и копия `__pydantic_fields_set__` → `setattr` по ключам → на ЛЮБОМ
     исключении восстановить оба. `__dict__` перечитывается после исключения:
     pydantic-core на `validate_assignment` заменяет объект `__dict__` целиком (замерено
     hazard-тестом). Текст — из `errors(include_input=False)`. Через него идут
     `update_field`, `RegistersManager.set_field_value`, `ProcessModulePlugin.cmd_set_config`.
  5. `to_dict()/from_dict()` переносят `rules` (JSON-safe: строки, bool, dict строк).
- Отвергнуто:
  - `field_validator("*")` на `SchemaBase` — `AttributeError` наружу на нестроковом входе,
    ×4 цена построения у всех наследников, порядок против валидаторов подкласса.
  - Полная перевалидация `model_validate({**текущие, **values})` вместо отката — у
    регистра otel пустой дефолт `endpoint=""`, и правка ЛЮБОГО поля отвергалась бы по нему.
  - Открытый словарь / python-лямбды в `rules` — не сериализуются через границу процесса.
- Потолки (известные, не баги):
  - Правка двух связанных полей одним вызовом зависит от порядка ключей
    (`{max_queue_size: 100, max_export_batch_size: 50}` построчно отвергается) — так же в
    `_init_register`; «всё или ничего» соблюдается. Снять — проверкой кандидата целиком.
  - Переобъявление поля в подклассе стирает `FieldMeta` родителя вместе с `rules`
    (`OtelExportRegisters.endpoint` передаёт `ENDPOINT_RULES` явно; hazard-тест пинит ловушку).
  - Вложенный `apply_values` изнутри `__setattr__` пишет ключ вне внешнего набора — внешний
    откат его не видит (hazard-тест пинит литералом).
  - Сообщения `min`/`max` в `_check_field_constraints` по-прежнему называют число — правило
    «без введённого значения» относится к `rules`, не к числовым диапазонам.
- Связанные решения: ADR-DS-008 (каталог UI-hints `FieldMeta`), ADR-RM-007 (копия регистра
  из описания каталога), ADR-OTEL-005 (`hide_input_in_errors`).

## ADR-DS-011: `FieldMeta.apply` и `FieldMeta.enabled_if` — режим применения и условная активность поля
- Дата: 2026-10-28
- Статус: принято
- Контекст (Task 1.1, `plans/2026-10-18_camera-device-service/plan.md`): два общих понятия
  framework — «когда правка поля вступает в силу» и «при каком значении другого поля оно
  активно» — жили только в коде каждой камеры и GUI. Их нужно объявлять в схеме и переносить
  через IPC-кодек (`FieldInfo.to_dict` -> JSON -> `from_dict`) так же, как `rules` (ADR-DS-010).
- Решение:
  1. `FieldMeta(apply=...)` — ЗАКРЫТЫЙ набор `APPLY_MODES = {"live", "restart", "config"}`:
     ядро ветвится ровно по трём режимам (Р4/Р12). `None` — не объявлено. Конструктор строг:
     не `str` или вне набора -> `ValueError`; `isinstance(str)` проверяется ДО членства
     (список на `in frozenset` дал бы `TypeError`, мимо `except ValueError`).
  2. Исключение из ADR-DS-010 п.3: текст отказа `apply` ПЕЧАТАЕТ значение
     (`недопустимый apply 'later'; допустимы [...]`). `apply` — константа объявления схемы,
     не пользовательский ввод и не секрет; прецедент — конструктор `rules` печатает имена
     неизвестных правил. Для `enabled_if` правило ADR-DS-010 п.3 действует: тексты называют
     КЛЮЧ, значения условий не печатаются.
  3. `FieldMeta(enabled_if={ключ: [значения]})`: ключ — непустая `str` (имя другого поля),
     значение — непустой `list`/`tuple`. Строка вместо списка (`list("auto")` дало бы
     `["a","u","t","o"]`) и пустой список -> `ValueError` с именем ключа. `None` и `{}`
     хранятся как `None`. Хранится копия `{k: list(v)}`; `to_dict` отдаёт ещё одну копию
     (получатель не мутирует метаданные класса).
  4. Допустимые типы элементов списка `enabled_if`: `bool`, `int`, `float`, `str`, `None` —
     то, что переживает JSON без потерь. Обычный `Enum` после провода становится строкой и
     молча перестаёт совпадать с `==` по значению поля, поэтому в списке не допускается.
     Элементы проверяются при объявлении (по точному типу, подклассы отвергаются):
     иначе вложенный список делал бы копию `to_dict` поверхностной.
  5. `FieldMeta.is_enabled(values)`: без `enabled_if` — `True`; иначе для КАЖДОГО ключа
     (И по ключам: все условия группы, например триггера, должны выполняться) ключ есть в
     `values` и `values[ключ]` равно одному из списка (ИЛИ по значениям: поле допускает
     несколько значений). Сравнение `==`, поэтому `1 in [True]` истинно:
     `FieldMeta(enabled_if={"x": [1]}).is_enabled({"x": True}) is True`. Ключа нет — условие
     не выполнено.
  6. `to_dict` пишет `apply` и `enabled_if` ТОЛЬКО когда они заданы: снимок прежних 17
     ключей не меняется. `from_dict` недопустимые `apply` / `enabled_if` ОТБРАСЫВАЕТ
     (атрибут `None`) со строкой `warning` в журнал (для `enabled_if` — имя ключа, не
     значения). Иначе хаб новее GUI присылает `meta={"apply": "hot"}`, и
     `RegistersManager.from_catalog` выбрасывает регистр плагина целиком (воспроизведено на
     аналоге `routing: 5`). Конструктор остаётся строгим.
  7. Ссылки `enabled_if` проверяет `SchemaMixin.get_all_fields_meta` (приватная
     `_check_enabled_if_refs`) ПОСЛЕ обхода `model_fields` и ДО записи в кэш: каждый ключ
     обязан входить в `cls.model_fields` (не в ключи `result`: иначе ложный отказ на поле без
     `FieldMeta` и на поле родителя). Самоссылка -> `ValueError` «ссылается на само поле»;
     несуществующее -> «ссылается на несуществующее поле». Бросает при КАЖДОМ вызове, пока
     класс не исправлен (до записи в кэш — иначе кэш отравлен). Определение класса не падает;
     `Bad()` -> pydantic `ValidationError` (подкласс `ValueError`). Опечатка в ссылке дала бы
     вечно погашенное поле, поэтому падаем при первом создании экземпляра.
  8. Порядок `model_fields` при наследовании (нужен задаче 1.6): родитель раньше потомка,
     переобъявленное поле держит позицию родителя (`class P: a, b` + `class C(P): c; a`
     даёт `["a", "b", "c"]`, замерено). Порядок объявления внутри класса для проверки ссылок
     не важен: проверка идёт после обхода всех полей.
- Отвергнуто:
  - Проверка ссылок в `__pydantic_init_subclass__`: у класса с неразрешённой аннотацией
    метаданные пусты, проверка молча пропускается; `ValueError` при импорте из `Plugins/`
    ронял бы `discover()`.
  - Открытое множество режимов `apply` — ядро ветвится по трём режимам.
  - Строка вместо списка как сокращение (`{"mode": "auto"}`) — неотличима от опечатки.
- Потолки (известные, не баги):
  - Проверки нет там, где `get_all_fields_meta` не зовётся: `extract_fields` хаба
    (`registers_module/core/field_info.py`) и `model_construct()`. На GUI-стороне копия
    строится через `model()`, и проверка срабатывает (`RegistersManager.from_catalog` пишет
    предупреждение и пропускает копию этого плагина; форма `get_fields` остаётся).
  - `get_all_fields_meta()` на классе с неполной аннотацией кэширует `{}` (существующее
    поведение) — проверка в этом случае не срабатывает.
  - Наследование: ссылка на поле родителя проходит. Вложенные схемы: каждый класс
    проверяется отдельно; ссылка из вложенного класса на поле внешнего невозможна.
  - `1`, `1.0` и `True` неразличимы в `enabled_if` (сравнение `==`).
- Связанные решения: ADR-DS-008 (каталог UI-hints `FieldMeta`), ADR-DS-010 (`rules` и
  правило «без введённого значения»), Р4/Р5/Р12 плана `camera-device-service`.


---

## ADR-DS-012: Общий читатель ключа конфига (`core/validators.py`): `read_field` / `check_field` / `read_config_key`
- Дата: 2026-12-02
- Статус: принято (JIW v4, спека `docs/reports/2026-12-02_journal-interval-warn-spec.md`, v4.2)
- Контекст: Проверка ключа конфига «судить значение, на браке взять умолчание поля и
  предупредить одной строкой» жила копиями: `_sane_interval` в `process_module`,
  `run_config_value` в `process_manager_module`. Копии расходились в деталях (строка
  `"60"` у `_sane_interval` принималась через `float("60")`, у `run_config_value` —
  нет). `check_number`/`NumberRule` — разбор v3 этой же ветки: в журнале и на `main`
  их не было, удалены до слияния новыми коммитами (спека v4, «В `main` не идут»).
  Спека v4 назначает судьёй один вызов `model_validate` схемы — тот же, что у
  строгой двери.
- Решение: В `core/validators.py` — читатель уровня значения `read_field` (возвращает
  `(значение или умолчание поля, причина | None)`, на негодном значении не бросает),
  сборка `check_field` (`read_field` + голос), словарный уровень `read_config_key`
  (режим из ключа `config_check` того же словаря через `check_mode`), голос
  `warn_rejected` (одна строка, вызов писателя обёрнут в `try/except Exception`).
  Все пять имён экспортируются из корневого фасада (решение лида, v4.2). Причина брака
  — по таблице типов ошибок pydantic (`float_type` с разбором по классу входа,
  `finite_number`, `greater_than`, `greater_than_equal`, `less_than_equal`); тип вне
  таблицы — запасной текст `значение не подходит`; значение входа в результат и
  причину не попадает.
  Судья — `schema_cls.model_validate({key: raw}, by_name=True)` (pydantic >= 2.13):
  у поля с `alias` вход подаётся по ИМЕНИ поля.
- Принятые дельты поведения (решение ведущего, ревью check-02):
  - numpy-числа и `np.True_` -> `1.0` принимаются (так же ведёт себя `RunConfig` на `main`);
    расхождение со старым `check_number` на 52 входах — только numpy, `Decimal`, `Fraction`.
  - `by_name=True` действует и на вложенные модели: вход `{"x": 7}` для вложенной модели
    с alias на коммите `1daf3a24b` давал `(In(x=1), None)`, теперь даёт `(In(x=7), None)`.
    Таких схем (с alias на вложенной модели) в репозитории нет.
- Переходные части (держат прежние сигнатуры поверх читателя, копий суда в них нет):
  `_sane_interval` (`process_module/managers/observability_wiring.py`) и
  `run_config_value` (`process_manager_module/process/run_config.py`) — тонкие обёртки,
  пока вызывающие не переведены на читатель напрямую. `config_check` — не поле схемы:
  мусор в нём обязан давать `warn`, а не отказ.
- Остаток на T2–T5 (out of scope v4, не входит в этот читатель): `sanitize` по слою;
  двойной разборщик истории; `purge_interval_sec <= 0` у истории (там предел снят);
  пульс (`heartbeat`) дважды; `bool(fork_safe)`; `PluginConfig`; `FieldMeta`;
  расширение таблицы причин (`Field(lt=...)`, ошибки полей `int` — пока запасной текст);
  `busy_timeout_sec`, `retention_sec`, `_number` истории, `queue_capacity`,
  `max_rows_per_journal` (пункты v3).
- Причина: Один судья — одно поведение ключа конфига во всех потребителях; границы и
  умолчание объявлены в схеме один раз; копии сборки запрещены спекой.
- Отклонённые альтернативы: `NumberRule` с ручной таблицей проверок (v3) — дублировал
  суд схемы, удалён; свой разбор в каждом потребителе — источник расхождений.
- Связанные решения: ADR-PM-069 п. 5 (`purge_interval_sec` судится читателем),
  ADR-DS-006 (фасадный импорт — единственный канал; читатель экспортируется из корня).
