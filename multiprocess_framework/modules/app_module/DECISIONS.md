# app_module — архитектурные решения (ADR-APP-*)

Локальный индекс. Глобальный — `multiprocess_framework/DECISIONS.md`.

---

## ADR-APP-001: app_module как верхний композиционный ярус (не 4-й корень)

**Контекст.** Композиционный код (assembly, launch, manifest, discover) исторически
застрял в прототипе. Нужен дом для generic-«рыбы» (Ф5.11).

**Решение.** Новый модуль `multiprocess_framework/modules/app_module` — ярус 2 внутри
framework. **Инвариант:** только композиция, ноль механизмов; внутри framework никто
его не импортирует (направление `app_module → остальные`). Enforce: sentrux boundary
`framework/* → app_module/*` + контракт-тест `test_no_other_framework_module_imports_app_module`.
Внутренние импорты — относительные (sentrux не резолвит relative → boundary ловит только
чужие absolute, не ложно-срабатывая на self).

**Отвергнуто:** (а) 4-й корневой пакет `multiprocess_platform/` — ещё одна граница и слой
шимов; ярус — роль в модели импортов, не директория. (б) builder внутри
`process_manager_module` — утолщение модуля яруса 1 содержимым яруса 2 (PM узнал бы про
рецепты/манифест). См. `app-template-idea.md §5`.

**Reversible:** yes (модуль аддитивен; прототип — тонкий шим поверх).

---

## ADR-APP-002: манифест под движок миграций с первого дня (`version` + `extras`)

**Решение.** `AppManifest` несёт `version: int` (дефолт 1) + `extras: dict` (pass-through).
`extras` валидирует приложение, НЕ framework — туда складывается app-специфика
(тема/брендинг), которую generic-ядро не знает. Единый `version+extras`-контракт разделяют
`app.yaml`, манифест плагина (ADR-PM-013) и маркер сервиса `service.yaml`.

**Why:** иначе через год появится свой «unwrap_recipe» для манифеста. Задел движка
миграций дешевле ретрофита.

**Rejected:** плоский манифест без версии — отвергнут: миграция схемы стала бы ad-hoc.

---

## ADR-APP-003: ManifestStore: единственная сериализованная точка read/write app.yaml (NEW-1)

**Контекст.** Манифест — разделяемое состояние двух процессов: backend
(`persist_pipeline_choice`) и GUI (`_persist_active_recipe`) независимо писали ключ
`pipeline` в `app.yaml` → гонка read-modify-write (потеря обновления, torn-read).

**Решение.** `ManifestStore` — одна точка: межпроцессный лок (`fcntl.flock` на sidecar
`<manifest>.lock`) сериализует RMW; атомарная запись (temp + `os.replace`) исключает
torn-read; комментарии сохраняются (ruamel round-trip). Оба писателя прототипа
переведены на `ManifestStore.set_pipeline`. Регресс гонки — `test_concurrent_writes_no_lost_update`.

**Why:** контракт «разделяемое состояние» сделан явным вместо конвенции «все пишут через
одну функцию».

**Risk:** low (flock advisory; на платформах без fcntl деградирует до in-process лока).
**Reversible:** yes.

---

## ADR-APP-004: единый `discover()`: плагины по `plugin.py`, сервисы по маркеру `service.yaml`

**Контекст.** Плагины сканировались в ДВУХ местах (boot `launch.py` + switch
`orchestrator`), сервисы объявлялись вручную в топологии (A6).

**Решение.** Один framework-helper `discover(plugin_paths, service_paths)`:
- плагины — делегирование `PluginRegistry.discover` (рекурсивный `plugin.py`);
- сервисы — по маркер-файлу `service.yaml` в каталоге сервиса (директива владельца
  2026-07-11; симметрично `plugin.py`/манифесту плагина; тот же `version+extras`).

Обе копии в прототипе переведены на этот helper. Границы слоёв не нарушены: плагины
подгружаются динамически (`importlib`), сервисы читаются как YAML-данные — статических
импортов Plugins/Services из framework нет.

**Rejected:** дискавери сервиса по имени/конвенции каталога — отвергнуто владельцем в
пользу явного маркера (симметрия и явность важнее «магии»).

---

## ADR-APP-005: два режима сборки; carve прикладного BlueprintAssembler отложен (вход Ф5.12)

**Решение.** `SystemBuilder` двухрежимный:
- **generic** — granular build-time хуки с framework-defaults (`default_blueprint_loader`
  + `assemble_proc_dicts`), базовый `ProcessManagerProcess`. minimal_app доказывает
  самодостаточность без прототипа.
- **factory** — `AppSpec.launcher_factory`: прототип собирает launcher своим сложившимся
  `SystemBuilder.build()` (снапшот 5.1 не трогаем); `run_app` даёт generic-контур.

**Осознанный остаток (Inspector-специфика за швом — вход Ф5.12).** Прикладной
`BlueprintAssembler` (framework-clean по зависимостям, но физически в
`multiprocess_prototype/backend/assembly`) добавляет per-category normalize из
прототипной `SystemConfig` + unwrap рецепта v3 + inject recipe_devices — этого нельзя
абстрагировать в generic `assemble_proc_dicts` без формализованных build-time хуков
(state-bootstrap/normalize) и generic `AppOrchestrator`, что и есть скоуп Ф5.12. Поэтому
`app_module.assemble_proc_dicts` (generic) и прототипный `BlueprintAssembler` (augmented)
временно сосуществуют: первый — для «рыбы» и как дом будущего carve, второй — за швом
`launcher_factory`. Физперенос assembler/planner → `process_manager/topology` (ADR-RCP-005)
и конвергенция — отдельные задачи после формализации хуков.

**Reversible:** yes (factory-режим — обёртка; удаление возвращает прямой вызов `build()`).

---

## ADR-APP-006: `GenericProcessManagerApp` + двухсортные хук-точки (Ф5.12)

**Контекст.** Прототипный оркестратор `ProcessManagerProcessApp` (~250 LOC) смешивал
generic-плумбинг (StateStore из конфига, observability-watcher, shutdown) с
Inspector-спецификой (BlueprintAssembler-движок горячей замены, reload DisplayRegistry).
Нужен generic-оркестратор яруса 2, на котором бутится «рыба» (minimal_app), и
формализация точек расширения так, чтобы они не разрослись.

**Решение — два сорта хук-точек** (следствие spawn + Dict-at-Boundary):

- **build-time** (launcher-процесс, до spawn) — обычные callable в `AppSpec`:
  `blueprint_loader` / `proc_dicts_builder` / `state_bootstrap` / `throttle_rules`.
  Выполняются в родителе, их РЕЗУЛЬТАТ (dict) пиклится в `orchestrator_config`.
- **runtime** (после spawn) — callable НЕ пиклится через spawn, поэтому паттерн
  `orchestrator_class_path` (import-path строка + dict `orchestrator_config`,
  резолв на стороне ребёнка). Приложение подставляет подкласс
  `GenericProcessManagerApp` и переопределяет seam'ы (`_configure_runtime` /
  `apply_topology`).

`GenericProcessManagerApp(ProcessManagerProcess)` в app_module даёт три config-gated
generic-возможности: StateStore из build-time хуков (`_setup_state_store`),
observability-watcher (`_start_observability_watcher`), runtime-seam `_configure_runtime`
(no-op). Прототипный `ProcessManagerProcessApp` = тонкая композиция (≤ ~30 LOC, факт
~11 LOC тела): подключает два runtime-хука (topology-engine + display-reload), тела
которых вынесены в `multiprocess_prototype/backend/orchestrator_hooks.py`. minimal_app
бутится на `GenericProcessManagerApp` **без единого хука**.

**Правило против hook-взрыва (enforce этим ADR).** Хук попадает в `AppSpec` ТОЛЬКО
если: (1) прототип нуждается в нём сегодня И (2) minimal_app бутится без него (хук
опционален). Первая пара — доказательство обоих сортов: **state-bootstrap** (build-time:
`state_bootstrap`+`throttle_rules` → `initial_state`/`state_throttle_rules`; прототипу
нужен реактивный state, minimal_app без него) и **display-reload** (runtime: override
`apply_topology` в подклассе, резолвится child-side; прототип reload'ит DisplayRegistry,
minimal_app без дисплеев). Оба опциональны по построению: `_setup_state_store` — no-op
без `initial_state`/`state_throttle_rules`. Никаких хуков «на вырост».

**Отклонение от плана по имени класса.** План называл generic-оркестратор
`GenericProcessApp`, но это имя УЖЕ занято load-bearing прототипным WORKER-классом
`multiprocess_prototype.generic_process_app.GenericProcessApp` (подкласс `GenericProcess`
с StateProxy, `process_class` в ~10 топология-YAML). Два разных класса-«GenericProcessApp»
(worker vs orchestrator) — ловушка. Выбрано `GenericProcessManagerApp`: симметрия с
базой `ProcessManagerProcess` и прототипным `ProcessManagerProcessApp` делает родословную
явной (`ProcessManagerProcess` → `GenericProcessManagerApp` → `ProcessManagerProcessApp`).

**Rejected:**
- **runtime-хук как отдельный import-path в конфиге** (`display_reload_class_path`) —
  отвергнут: подкласс-оркестратор УЖЕ резолвится child-side по `orchestrator_class_path`,
  так что override метода в нём и ЕСТЬ runtime-хук; отдельная строка-путь дублировала бы
  механизм.
- **generic-оркестратор всегда создаёт StateStore** — отвергнут: тогда state-bootstrap не
  опционален, minimal_app платит за пустой store и класс инвариант «хук опционален»
  нарушается. Гейтим на наличие build-time данных.
- **имя `GenericProcessApp` буквально по плану** — отвергнуто из-за коллизии (см. выше).

**Why:** оркестратор прототипа выражен как generic + хуки (250→~40 LOC файл), точки
расширения формализованы и защищены от разрастания правилом; «рыба» получила свой
generic-оркестратор.

**Risk:** low (аддитивно; прототипный `orchestrator_class_path` не изменился —
характеризационный снапшот 5.1 и `test_run_app_prototype` зелёные без правок golden).
**Reversible:** yes (подкласс можно снова «утолстить», generic-класс аддитивен).
**Refs:** plans/2026-07-06_constructor-master/plan.md (5.12), ADR-APP-005 (вход).

---

## ADR-APP-007: дефолтный `state_bootstrap` — топология процессов, а не пустой dict (Ф1 Task 1.0)

**Дата:** 2026-09-20
**Статус:** принято
**Контекст:** `AppSpec.state_bootstrap` был опционален БЕЗ дефолта: приложение, не
написавшее Python-хук, получало `initial_state = {}`. Дальше по цепочке гейт
`GenericProcessManagerApp._setup_state_store` (ADR-APP-006) видел пустоту и не поднимал
`StateStoreManager`; команда `state.get_subtree` не регистрировалась в `CommandManager`
вовсе — диспетчер отвечал `No handler for key 'state.get_subtree'`, а `system_overview`
рапортовал пустую топологию с аномалией `empty_topology`. То есть generic-приложение
(`examples/minimal_app`, `apps/line_sim`) было **ненаблюдаемо по построению**, и цена
входа в наблюдаемость — написать прикладной bootstrap на Python — противоречила обещанию
яруса «второе приложение = данные + декларации».

**Решение:** `builder.default_state_bootstrap(blueprint)` — framework-дефолт, который
строит ТОЛЬКО ветку `processes`:
`{<имя>: {"config": {plugins, chain_targets, priority}, "state": {status, pid, fps, error}}}`.
В `SystemBuilder._build_generic` — `spec.state_bootstrap or default_state_bootstrap`:
**явный хук приложения выигрывает целиком и не мержится** с дефолтом.

**Почему топология, а не пустой dict.** Ветка `processes` — единственная, которую
framework может построить из своих данных (blueprint), и ровно она нужна потребителям
вердиктов (`system_overview`, `state.get_subtree`). Значение посева здесь не в данных
(статусы перетрёт `ProcessManager` после спавна), а в **существовании листьев**: без них
инструмент отвечает «обработчика нет» — диагноз, читающийся как поломка.

**Почему прикладные ветки не переезжают.** `system`/`wires`/`services`/`displays`/
`recipes`/`plugins` прикладного `build_initial_state` наполняются из реестров прототипа
(`SystemConfig`, `DisplaysConfig`, каталог рецептов) — у framework таких источников нет,
и «переезд» означал бы либо пустые ветки-призраки, либо импорт прототипа снизу вверх
(нарушение слоёв, правило 9). Топологическая половина живёт в framework, прикладная —
в `multiprocess_prototype/backend/state/bootstrap.py`.

**Пустой blueprint → `{"processes": {}}`, а не `{}`.** Гейт `_setup_state_store` смотрит
на истинность dict'а, поэтому выбор решает диагноз приложения без процессов: «поддерево
пусто» (законная конфигурация) против «обработчика нет» (поломка). Цена — пустой
StateStore там, где state-plane не используется. Пришпилено
`tests/test_state_bootstrap_hazards.py::test_empty_blueprint_decision_is_pinned`,
который прогоняет НАСТОЯЩИЙ гейт в обе стороны.

**Отношение к ADR-APP-006.** Тот ADR отверг «generic-оркестратор ВСЕГДА создаёт
StateStore» — чтобы хук остался опционален и minimal_app не платил за пустой store.
Гейт остаётся на месте и не тронут; изменилось то, что generic-дорога теперь подаёт
в него непустой посев, то есть на практике store у generic-приложения есть всегда.
Отклонение ADR-APP-006 сужено сознательно: доводом там была цена пустого store, а
измеренная цена ненаблюдаемости (инструмент вердиктов врёт про топологию) оказалась
выше. Приложение, которому store не нужен, может вернуть `{}` явным хуком.

**Отменяет контракт:** без хуков `initial_state == {}` и StateStore не создаётся (тесты
`test_minimal_app_smoke.py:62`, `test_orchestrator.py::TestBuildGenericHookWiring::
test_no_build_time_hooks_minimal_config` переписаны 2026-09-20 — они пинили именно эту,
теперь снятую, гарантию).

**Клиентская половина — отдельная задача.** Дефолт сеет дерево у ОРКЕСТРАТОРА. Чтобы
дочерний `GenericProcess` писал в него свои показания, нужен `ctx.state_proxy` на
клиентской стороне — Task 2.0 плана `line-sim`, сюда не входит.

**Rejected:**
- **мерж дефолта с явным хуком** — отвергнут: приложение, заявившее своё дерево,
  получало бы поверх него чужие ветки, а порядок мержа стал бы неявным контрактом.
  Победа явного хука целиком — читаемое правило («задал — твоё»).
- **дефолт внутри `_setup_state_store` (child-side)** — отвергнут: blueprint child-side
  недоступен, пришлось бы гнать топологию вторым путём через конфиг; шов посева один и
  живёт в родителе, где blueprint уже есть.
- **поднимать StateStore всегда, посев оставить пустым** — отвергнут: это прямое
  отклонение ADR-APP-006 без выигрыша — `state.get_subtree` отвечал бы, но пустотой,
  и `system_overview` по-прежнему не видел бы процессов.

**Why:** generic-приложение наблюдаемо из коробки — без единого Python-хука.
**Risk:** low (аддитивно; factory-дорога прототипа возвращается из `build()` до
`_build_generic` и дефолта не видит вовсе).
**Reversible:** yes (дефолт снимается возвратом `initial_state = {}`).
**Refs:** plans/line-sim/phase-1-vertical-slice.md (Task 1.0), ADR-APP-006 (гейт),
docs/reviews/2026-09-20_line-sim-generic-app-observability-investigation.md.

---

## ADR-APP-008: активный pipeline — в файле состояния `<stem>.state.yaml`, `app.yaml` — умолчание (C-21)

**Дата:** 2026-10-25
**Статус:** принято (уточняет ADR-APP-003)
**Контекст.** ADR-APP-003 сделал `ManifestStore.set_pipeline` единственным писателем ключа
`pipeline` в `app.yaml`. Писатель один, но файл — tracked. Выбор рецепта правил
файл под git. Дважды это было видно в живую. 2026-10-21: стенд `letter_robot_sim` запустил
`run.py <recipe>`, и `persist_pipeline_choice` переписал `app.yaml`. 2026-10-25: владелец
выбрал рецепт в GUI, и `_persist_active_recipe` переписал `multiprocess_prototype/app.yaml`
в main. Оба раза рабочее дерево стало грязным без правки кода. «Последний активный рецепт»
— состояние пользователя, а не конфигурация приложения.

**Решение.** Активный pipeline живёт в sidecar `<stem>.state.yaml` рядом с манифестом
(`app.yaml` → `app.state.yaml`, `stand.yaml` → `stand.state.yaml`). Файл в `.gitignore`
(`*.state.yaml`). `app.yaml` хранит только умолчание.
- `ManifestStore.set_pipeline` пишет `{pipeline: value}` в файл состояния. Писатель тот же,
  лок тот же (`<manifest>.lock`, EX), запись атомарна (temp + `os.replace`). `app.yaml` не
  открывается на запись: байты и mtime не меняются. Если файл уже равен `{pipeline: value}`
  — не трогается. На `PermissionError` подмена повторяется: до 20 попыток по 25 мс. Причина —
  читатели без лока держат файл открытым, на Windows это `[WinError 5]` у писателя.
- `resolve_active_pipeline(manifest_path, default_value)` выбирает активный pipeline.
  Лока не берёт: `ManifestStore.load` зовёт его под `_PROCESS_LOCK`, а тот не
  реентерабельный. Наружу не бросает. Состояние принято, если файл читается, это dict,
  `pipeline` — непустая строка, путь указывает на существующий файл. Иначе берётся умолчание
  из `app.yaml`, а в `ActivePipeline.note` — причина с путём файла состояния. Файл состояния
  резолвер не правит и не удаляет; `set_pipeline` битый файл перезапишет.
- Оба парсера манифеста (`app_module.load_manifest` и прототипный
  `backend/config/manifest.py::load_manifest`) зовут один и тот же резолвер. `AppManifest`
  получил `pipeline_origin` (`"manifest"` | `"state"`) и `pipeline_note`.
- `update` и `read_raw` остались про `app.yaml`, то есть про умолчание.
  `update({"pipeline": X})` меняет умолчание; активным остаётся валидное состояние.
- Видимость: stderr `[run] pipeline: <путь> (источник: состояние <state-путь>)`,
  `[run] <note>` при отвергнутом состоянии, баннер `pipeline : <имя> (state)`, `WARNING`
  в логе GUI при `pipeline_note`.
- CLI: голое имя рецепта (`run.py letter_robot_sim`) резолвится от `app.recipes`, а не от
  каталога активного pipeline. Состояние может указывать вне `recipes/`; иначе голые имена
  ломались бы от файла, которого не видно в `git status`.

**Состояние молча побеждает правку умолчания.** Владелец правит `pipeline:` в `app.yaml`,
а запуск берёт рецепт из `app.state.yaml`. Единственный след — строка в stderr и `(state)`
в баннере. Так задумано вариантом (б), выбор владельца 2026-10-21. Команды «сделать
текущий рецепт умолчанием» нет (вне объёма). Чтобы сменить умолчание, надо править
`app.yaml` и удалить `<stem>.state.yaml`.

**Стенды с `INSPECTOR_MANIFEST=<копия>`.** Путь состояния считается от пути манифеста.
Копия манифеста получает свой `<копия-stem>.state.yaml` рядом с копией. Состояние
основного `app.yaml` на неё не влияет, и наоборот. Относительный и абсолютный путь одного
манифеста дают один файл (`.resolve()`).

**Why:** выбор пользователя перестаёт менять tracked-файл, а лок, атомарность и единственный
писатель из ADR-APP-003 сохраняются. Цена — второй источник истины с понятным приоритетом.

**Rejected:**
- **писать в `app.yaml`, но не коммитить (`git update-index --skip-worktree`)** — отвергнут:
  скрывает правку от каждого, кто правит умолчание осознанно; состояние остаётся в tracked-файле.
- **один общий файл состояния на приложение (`state.yaml` без stem)** — отвергнут: стенды с
  копией манифеста в одном каталоге (`app.yaml` и `stand.yaml`) делили бы активный рецепт.
- **состояние в каталоге пользователя (`%APPDATA%`)** — отвергнут: стенд и worktree делили бы
  выбор между разными деревьями, а сброс состояния перестал бы быть «удалить файл рядом».
- **тихий откат на `app.yaml` без `note`** — отвергнут: битое состояние подменило бы
  рецепт без единого следа.
- **брать лок в `resolve_active_pipeline`** — отвергнут: `_PROCESS_LOCK` не реентерабельный,
  вызов из `ManifestStore.load` дал бы deadlock. Цена — чтение без лока, закрыта атомарной
  подменой и повтором `read_text` (одно чтение и до 3 повторов по 25 мс).

**Risk:** low-medium. Читатель без лока может поймать момент подмены; повторы чтения и
подмены это покрывают, но на Windows предел — 20 × 25 мс (около 0,5 с) у писателя.
Невидимый в git файл состояния может расходиться с ожиданием («почему запуск берёт
не тот рецепт?») — лечится строкой в stderr и баннером. UNC и сетевые пути в состоянии
вне объёма: `stat` мёртвого хоста может висеть.
**Reversible:** yes (вернуть запись в `app.yaml` в `set_pipeline` и убрать вызов резолвера;
файлы `*.state.yaml` безвредны).
**Refs:** plans/app-active-recipe-state.md (Task C21.1), ADR-APP-003 (уточняет: писатель и
лок те же, цель записи другая), `plans/queue/defects.md` C-21.

## ADR-APP-009: именованные контрольные точки ManifestStore

**Дата** 2026-12-14. **Статус** принято для испытаний F7a.

**Контекст.** Новому процессу нужен последний подтверждённый переход даже при аварийном выходе
прежнего владельца. Потеря события в журнале допустима для диагностики. Восстанавливать разрешение
на действие из неполной истории нельзя. Отложенная запись дерева состояния допускает пропуск ошибок.

**Решение.** Владелец передаёт в ManifestStore имя, предыдущую и следующую версии снимка.
Под существующим замком манифеста сравнивается содержимое предыдущей записи, включая типы.
Для смены версии владелец включает уникальный идентификатор операции и фазы.
Запись использует временный файл, flush, fsync и replace. Ошибки получает вызывающий.
Перед заменой снимка под тем же замком закрепляется SHA-256 следующей версии в
`<manifest>.<name>.state.sha256`. Это только ожидаемая сумма. Данных заданий в ней нет.
При отсутствии одного из двух файлов, старом формате без отметки, несовпадении сумм
или прерывании между заменами обе операции возвращают ошибку. Требуется сверка.
Первым запуском считается отсутствие обоих файлов.
Это защита от ошибок хранения при остановке процесса. Проверка не удостоверяет автора данных.

### Alternatives

Выбор рецепта по ADR-APP-008 допускает замену повреждённого файла при записи из GUI.
Поэтому снимок хранится рядом в `<manifest>.<name>.state.yaml` и не входит в выбор рецепта.
Общая реализация чтения и записи остаётся в ManifestStore. Прикладные решения принимает PM.
Одновременная потеря или согласованный откат обоих файлов неотличимы от первого запуска
или прежней установки. Нужен внешний источник версии для такой модели отказов.
Отключение питания отдельно не проверено.

**Refs** [F7a](../../../plans/2026-11-30_device-signal-foundation/tasks/F7a.migration.md).
