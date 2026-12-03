> Снимок, не генерируется: дерево `main` `0584ddc32` (2026-12-02), агент investigator (Opus), только чтение. Номера строк сверять с кодом. Выводы и решение — [`docs/reports/2026-12-02_config-validation-architecture.md`](../reports/2026-12-02_config-validation-architecture.md).

# Карта конфигов (investigator aeeec2a4fe9a6c4ff, дерево main, 2026-12-02)

> **История, 2026-12-03:** вопрос о `NumberRule` (п. 4 и открытый вопрос в конце) закрыт. `NumberRule` в `main` не попал; JIW свёл
> проверку ключа к общему читателю `read_field` поверх схемы (ADR-DS-012), `run_config_value` стал обёрткой над ним.

Только чтение; одна проба в scratchpad/probe_fieldmeta.py.

## Главный вывод
1. Схема проверяет значения только на сборке (лончер или PM). Через границу процесса идёт dict. Дочерний процесс читает его сырым через get_config/.get(k, default) и повторяет умолчания и проверки руками.
2. Механизм «объявил один раз — читаешь мягко» УЖЕ есть: RunConfig + run_config_value (process_manager_process/run_config.py:20-51). Поля через Pydantic Field(gt=0, strict=True, allow_inf_nan=False). Чтение одного ключа даёт умолчание и признак брака; WARNING пишет вызывающий (process_manager_process.py:318,324,1449,1513; serena нашла 4 вызова). Причину run_config_value теряет (возвращает только bool).
3. У журнала вторая копия того же приёма: Services/journal/policy.py:545-556 _field — одно поле через JournalPassport.model_validate, при браке умолчание поля.
4. NumberRule из JIW станет третьим механизмом: свои границы в dataclass, параллельно FieldMeta(min,max) и Field(gt/le). Нужно решение владельца.

## 1. Поток (Mermaid)
```mermaid
flowchart TD
  SY["system.yaml + user_overrides.yaml"] -->|"yaml->dict; load_system_config schemas.py:297-335"| SC["SystemConfig(RunConfig) Pydantic schemas.py:225; брак = исключение, старт падает; битый user_overrides = WARNING, пропуск :333"]
  APP["app.yaml / app.state.yaml (ManifestStore, app_module)"] -->|"_resolve_pipeline launch.py:418"| RC["рецепт yaml"]
  RC -->|"dict: _load_raw_dict+unwrap_recipe :567; merge_topologies :575; overlay :583; inject_recipe_devices :602-610"| BP["blueprint dict (без схемы)"]
  SC -->|"normalize_blueprint :697; observability.model_dump(exclude_unset) :728"| B["launch.SystemBuilder.build launch.py:657"]
  BP --> B
  B -->|"resolve_recipe_journal orchestrator_hooks.py:31-70 -> Services.journal.policy.resolve_journal_config (_field = схема по полю)"| J["documents: разрешённый dict журнала"]
  B -->|"BlueprintAssembler.assemble :782-790: ProcessConfig/GenericProcessConfig SchemaBase; брак = BlueprintInvalid = sys.exit(1)"| PD["proc_dicts (dict)"]
  B -->|"orchestrator_config dict :806-850; sys_config_for_orchestrator :415 = model_dump(exclude_unset)"| PM["PM-процесс"]
  PM -->|"SystemConfig.model_validate(dict) orchestrator_hooks.py:120; горячая замена тем же путём + resolve_recipe_journal"| PD
  PM -->|"run_config_value: схема по ключу, умолчание + WARNING"| RUN["run_gate/autostart/stop_timeout/restart_grace"]
  PD -->|"spawn, ProcessData (shared_resources)"| CH["ProcessConfigHandler(Config dict) process_config_handler.py:58-199; get_config без схемы"]
  CH --> GP["GenericProcess app_cfg.get(k, умолч.) generic_process.py:171-189,382"]
  CH --> HB["heartbeat_interval: float() + умолч. 5.0 process_heartbeat.py:174-177"]
  CH --> OL["слои наблюдаемости L1/L2 сырые observability_layers.py:1065-1099; resolve() = merge без схемы :427-437"]
  OL -->|"expand_observability -> ObservabilityConfig.model_validate observability_config.py:921 (исключение)"| MGR["logger/error/stats менеджеры"]
  OL -->|"руками resolve_history_policy observability_wiring.py:1896-1981"| HP["политика истории"]
  OL -->|"схема целиком resolve_history_store_settings :2009-2025"| HS["стор истории enabled/db_path"]
  OL -->|"documents.factory + config Dict[str,Any] as-is; _purge_interval :1589"| DS["Services/documents/wiring make_document_sink :61 / make_journal_storage :101 -> _open_store :116 -> _sync_wait :195"]
  CMD["config.reload / session_set"] -->|"validate_layer_section :1251-1327 (ObservabilityConfig, отказ до записи)"| OL
  CH --> PL["плагины: ctx.config сырой; PluginConfig-классы не проверяют конфиг (base.py:1437-1452)"]
  PL --> DH["device_hub entry.params: float()/int() robot_driver.py:98-131, transports.py:60,90; _read_tune plugin.py:945-963"]
  PL --> OT["otel_export: OtelExportConfig.model_validate Services/otel_export/config.py:97,265"]
```

## 2. Где значения проверяются и приводятся
| файл:строка | что читает | чем проверяет | при браке |
|---|---|---|---|
| schemas.py:335 | весь system.yaml | SystemConfig.model_validate | исключение, старт падает |
| orchestrator_hooks.py:120 | sys_config в PM | та же схема | исключение |
| launch.py:789-796, blueprint.py:396-398 | процессы рецепта | SchemaBase; overflow руками | sys.exit(1) / ValueError |
| observability_layers.py:1321 | запись в слой L1/L2/L3 | ObservabilityConfig.model_validate | ValueError, запись отвергнута |
| observability_layers.py:1102-1123 validate_ttl | ttl | bool, float(), nan/inf, <0, >86400 | исключение; строку "300" принимает |
| observability_wiring.py:1571-1590 | documents.config.purge_interval_sec | isinstance, finite, (0, 604800] | умолчание 3600 молча (JIW добавляет WARNING) |
| observability_wiring.py:1923-1945 _number | history.max_rows/max_age_sec/purge_interval_sec | int()/float(), ≤0 | не число: умолчание + WARNING; ≤0: значение проходит + WARNING; верхней границы нет, строки проходят |
| observability_wiring.py:1959-1972 | history.queue_capacity | int(), ≥1 | умолчание + WARNING |
| observability_wiring.py:2018 | history.enabled/db_path | схема на всю секцию | вся секция берёт умолчания схемы + WARNING |
| documents/wiring.py:97 | retention_sec{род} | float(v) | "abc": исключение; True даёт 1.0; отрицательное проходит |
| documents/wiring.py:116-118 | dialect, db_path, busy_timeout_sec | str(x or D), float(x or 5.0) | 0/None: умолчание молча; отрицательное и nan проходят; "abc": исключение |
| documents/wiring.py:195-212 | sync_busy_timeout_sec | руками, (0, 60] | умолчание 2.0 + WARNING |
| journal/wiring.py:196,225,238,293 | clock_gap, окна ts, сроки старой формы | _seconds руками | умолчание или None + WARNING |
| journal/policy.py:545-556 | паспорт журнала | JournalPassport.model_validate по одному полю | умолчание поля молча |
| journal/journal.py:225, :2230-2245 | сроки и потолки из политики | _is_number | None молча |
| journal/memory_storage.py:355-366 | max_rows_per_journal | isinstance ≥1 | умолчание + WARNING |
| run_config.py:36-51 + PM :318,324,1449,1513 | run_* | схема, strict, gt=0, finite | умолчание + WARNING без значения |
| process_heartbeat.py:174-177 | heartbeat_interval (плоский ключ) | float() в try | умолчание 5.0 молча; nan проходит |
| generic_process.py:171-189,382 | queue_size, fps, error_*, lag | .get(k, умолч.) | не проверяет |
| readiness_policy.py:74-98 | readiness.hold_s/severity | руками, [0, HOLD_MAX_S] | возвращает строку причины |
| scene_source/plugin.py:236-247 | truth_journal_enc_hz | руками, >0 | ValueError из configure |
| robot_host/plugin.py:180-222 | job_ms, protocol, robot_state_hz | руками | отложенная ошибка / health.report_error |
| device_hub/plugin.py:945-963 _read_tune | conn_stale_s, tick_fails_limit | руками, >0 | None/умолчание + WARNING |
| device_hub transports.py:60,90; robot_driver.py:98-131,369,376,521 | timeout, poll, draw_* | float()/int() без границ | мусор: исключение; границ нет |
| blur/plugin.py:45-57 | kernel_size | int(), ≤0 | log_error + 5 (со слов помощника) |
| sql/async_adapter.py:33 | fork_safe | bool(cfg.get()) | строка "false" даёт True |

## 3. Дубликаты, копии, костыли
**Дефект сейчас (проба):** SchemaBase._check_field_constraints (schema_base.py:63-91) и FieldMeta.validate_value (field_meta.py:397-414) пропускают nan, True и числовые строки. float True→1.0, '5'→5.0, nan→nan; int '7'→7; history.max_rows True→1; лишний ключ молча отброшен. .nan из YAML проходит любое float-поле с FieldMeta(min,max) (heartbeat_interval_sec :691, session_ttl_sec :674, history.purge_interval_sec :283 …).

**Риск:**
1. Два разборщика секции history в одном файле: :1923 (руками, без верхней границы) и :2018 (схема, max_rows ≤ 1e8). Проба: max_rows=2e8 схема отвергает → :2018 сбрасывает db_path/enabled в умолчания, а :1923 берёт 2e8. Достижимо, если секция обошла проверку L1/L2 (L2 на boot не прослежено).
2. history.purge_interval_sec ≤ 0 проходит как «предел СНЯТ» (:1940-1944). Схема разрешает 0 (min=0.0). Что делает уборка при 0 — не проверено.
3. busy_timeout_sec: из-за `or` ноль заменяется умолчанием молча; отрицательное и nan уходят в sqlite3.connect(timeout=) (wiring.py:118).
4. Два ключа heartbeat: плоский heartbeat_interval (process_heartbeat.py:174, 5.0, float()) и поле схемы heartbeat_interval_sec (observability_config.py:691, 5.0, min 0, max 86400). Умолчание записано дважды.
5. Плагины: 60 классов PluginConfig в Plugins/*/*/config.py и Services/*/plugin/config.py. Фреймворк не сверяет с ними ctx.config: config_class() нужен только для привязки регистров (base.py:1437-1452). Вызова config_cls.model_validate в process_manager_module и app_module нет (по grep). Плагины читают сырой словарь.
6. Ключ documents.config.purge_interval_sec читает фреймворк (observability_wiring.py:1590), но лежит в словаре фабрики. JIW добавляет туда же config_check и требует внести его в _JOURNAL_KEYS в Services (wiring.py:55). Сцепление по имени ключа через слой.
7. bool("false") == True в sql async_adapter.py:33.

**Косметика (совпадают сейчас):** умолчания GenericProcessConfig (generic_process_config.py:86-143: 64, 2.0, 25.0, 5, 60.0) повторены в generic_process.py:175-189; 25.0 в blueprint.py:211, :363, :370; MAX_SESSION_TTL_SEC=86400 (observability_layers.py:114) повторяет max=86400 у session_ttl_sec; умолчания пула sql 5/10/3600 в engine_factory.py:88 и async_adapter.py:43; проверка «конечное число, не bool» написана шесть раз: freshness.py:45, scene_source/plugin.py:164, journal.py:225, journal/wiring.py:238, lifetime.py:49, observability_layers.py:1109 (часть — про данные, не конфиг).

**Границы только в коде:** 604800 и 3600 в observability_wiring.py:362-364 (поля схемы нет); 60 (wiring.py:58); 5_184_000 (journal/interfaces.py:269). 604_800 в store.py:152 — другое (AGE_THIN).

**Чего не хватает в data_schema_module:** есть FieldMeta(min,max) (только включительные, lax), validate_value и clamp (зовёт только путь записи регистров, schema_mixin.py:188,207), register_schema (185 мест). Строгий режим даёт Pydantic Field(gt, strict, allow_inf_nan=False): RunConfig и JournalPassport (interfaces.py:420-448). Нет общего помощника «один ключ через схему → значение или умолчание + причина».

**Решение владельца:** числовые строки сейчас принимают lax-схема и все float()/int() (validate_ttl, _number, heartbeat, busy_timeout, device_hub); отвергают _sane_interval, _sync_wait, scene_source, RunConfig. True как 1 принимает SchemaBase. nan принимает FieldMeta.

## 4. Свободный словарь: обязателен / привычка
**Обязателен (правило 9):** ObservabilityDocumentsConfig.config (observability_config.py:89-92; исключение — purge_interval_sec, хозяин фреймворк, стоит сделать полем схемы рядом с factory); ProcessConfig.collector (blueprint.py:213; ключи у Plugins/_shared/fanin/factory.py:48-62); extras процесса в _pick (blueprint.py:342-352); ctx.config плагинов, entry.params/transport у device_hub.
**Привычка:** ObservabilityConfig.channels/scopes/loggers (:639, :643, :655), errors.channels/stats.channels (:373, :580): ключи принадлежат logger_module (фреймворк), схемы LoggerChannelSchema/LoggerScopeSchema уже есть; чтение history сырым через .resolve().get("history") при существующей схеме; get_config("config") в GenericProcess без GenericProcessConfig.model_validate.

## 5. Модули и связи
data_schema_module — ядро (SchemaBase, FieldMeta, deep_merge, register_schema). config_module — контейнер Config с точечной нотацией; использует ProcessConfigHandler (process_config_handler.py:13); атлас: 31 файл (12 тестов); system.yaml через него не идёт. shared_resources_module — ConfigStore и ProcessData. app_module — ManifestStore, generic SystemBuilder (builder.py:294). process_manager_module — blueprint, RunConfig, assemble_launcher, PM. process_module — ProcessConfigHandler, GenericProcessConfig, ObservabilityConfig и слои, wiring/reload, heartbeat, readiness. registers_module/frontend_module — регистры через SchemaBase и validate_value/clamp. recipe — снимки/миграции (не читал). Направление: прототип (orchestrator_hooks.py:49) → Services.journal.policy → data_schema_module; фреймворк зовёт фабрики Services по строке import-path. sentrux check .: 43 правила, 1 нарушение no_god_files; нарушений слоёв нет.

## 6. Не проверено / инструменты
sentrux MCP dsm: «No scan data» (scan не запускали). qex: индекс 2026-11-29, один запрос вернул только тесты. graphify: только get_neighbors FieldMeta. serena: 2 вызова, совпали с grep. Атлас: card config_module и INDEX. Таблица Services/Plugins частично от Haiku (blur, mjpeg_sink — только с его слов). Не прослежено: проверка L2-секции на boot; поведение потребителей при nan и purge_interval_sec=0 у истории; проверка channels/scopes в LoggerManagerConfig; модуль recipe; камеры. «Фреймворк не проверяет PluginConfig» — по grep по именам config_class/config_schema/config_cls.
Открытый вопрос: «одна мягкая проверка ключа — NumberRule (JIW) или обобщённый run_config_value с Pydantic Field(strict, gt, allow_inf_nan=False) и причиной из ValidationError?»
