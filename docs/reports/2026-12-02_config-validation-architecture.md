# Проверка конфигов по схеме: анализ, вердикт CTO, план и место в 1.0 / 2.0

Дата: 2026-12-02. Ветка: `fix/journal-purge-interval-warn` (дерево `.claude/worktrees/jiw`). Снимок: `main` = `0584ddc32`, JIW = `e579462bf` + спецификация v4.
Авторы: лид сессии, CTO (Fable, два круга), investigator (Opus, карта потока), агент Opus (три модуля), developer (JIW).
Тесты полного набора и стенд для этого документа не запускались; воспроизведения — пробы `scratchpad/cto_repro.py`, `cto_repro2.py`, `probe_fieldmeta.py`.

## 1. Вопрос и решение владельца

Владелец: все конфиги построены на `data_schema_module`; ограничения и проверки задаются один раз в схеме и везде используются одни и те же,
без частных копий и костылей; архитектура должна быть правильной, надёжной и удобной. Поводом стал ключ `purge_interval_sec`
(`observability.documents.config`), который при браке молча заменялся умолчанием 3600.

## 2. Как сейчас

Подробная карта (поток, таблица ~25 мест проверки, дубликаты): [`docs/maps/config-flow.md`](../maps/config-flow.md).
Три модуля: страница [`2026-12-02_config-trio-map.html`](2026-12-02_config-trio-map.html) (в Claude: https://claude.ai/artifact/9v7xvptnr83jyU7MxdyWzP).

Главное:
- У числа в конфиге **три вида судей**: `FieldMeta(min, max)` в схеме (границы включительные, пропускает `nan`, `True`, `"7"`);
  Pydantic `strict` в `RunConfig` (`run_config_value`, 4 ключа запуска, 4 вызова); ручные копии по месту (~25 мест: `_sane_interval`, `_sync_wait`,
  `_number` истории, `validate_ttl`, `busy_timeout_sec`, `heartbeat_interval`, 4 места `Services/journal`, device_hub и др.).
- Схема проверяет значения только при сборке; через границу процесса идёт `dict`, дочерний процесс читает его сырым и повторяет умолчания руками.
- Свободный `documents.config: Dict[str, Any]` — намеренно (правило 9: фреймворк не знает ключей фабрики); из-за этого граница записи
  `validate_layer_section` не видит `"60"` и опечатку в имени ключа.
- Модули: `data_schema_module` — фундамент (139 файлов-потребителей, 43 теста), `registers_module` и `config_module` стоят на нём и друг друга не знают;
  `system.yaml` читает не `config_module`, а `app_module/builder.py:495`; у `ConfigLoader` вне модуля 0 рабочих вызовов; проверка min/max написана
  дважды внутри `data_schema_module` (`schema_base.py:63-90`, `field_meta.py:397-414`).

Дефекты, воспроизведённые запуском (CTO, `cto_repro2.py`):

| ID | Вход | Результат |
|---|---|---|
| E2 | L1 `{history: {enabled: False, db_path: "custom.db"}}`, L2 `{history: {max_rows: 200000000}}` | `resolve_history_policy` берёт 200000000, `resolve_history_store_settings` даёт `{enabled: True, db_path: ''}`: опечатка рецепта включает выключенное хранилище и сбрасывает путь (два разборщика: `observability_wiring.py:1923` и `:2018`) |
| E3 | `history.purge_interval_sec: 0` | строка «предел СНЯТ, история растёт без ограничения» ложна: уборщик берёт 300 с (`:2078-2080`) |
| R6 | L1 `purge_interval_sec: 120`, L2 `"60"` | проверка после слияния даёт 3600 вместо 120 |
| R1 | `FieldMeta(min=0, max=60).validate_value(True / nan / "61")` | принимается `True` и `nan`; `"7"` приводится к числу |

Прочитано в коде (не воспроизведено): `busy_timeout_sec: 0` молча заменяется умолчанием, отрицательное и `nan` уходят в `sqlite3.connect`
(`Services/documents/wiring.py:118`); `bool("false") == True` в `sql/async_adapter.py:33`; ключ heartbeat записан дважды
(`process_heartbeat.py:174` и `observability_config.py:691`); `ConfigLoader.validate` выбрасывает результат (`loader.py:146-147`);
60 классов `PluginConfig` с `ctx.config` не сверяются.

## 3. Вердикт CTO

**Круг 1 (ACCEPT WITH CONDITIONS).** Судья один — сама схема; мягкий режим — чистая функция поверх неё; негодный ключ выбрасывается, а не
заменяется умолчанием; замечание = путь + причина без значения; режим только `warn`/`off` в рантайме (`strict` как режим рантайма отвергнут: остановит
старт на линии или оборвёт горячую пересборку); числовые строки отвергать глобально; ключ объявляет тот, кто его читает; `documents.config`
остаётся словарём.

**Круг 2 после карты (BLOCK на слияние `number_rule.py` как публичного механизма).** В проекте уже есть `run_config_value` с Pydantic
`Field(gt=0, strict=True, allow_inf_nan=False)` (ADR-PMM-049); `NumberRule` стал бы третьим языком объявления границ, а `NumberRule.from_field`
вызывающих не имеет. Воспроизведено: то же правило как поле схемы + пер-ключевой `model_validate` + таблица причин дают 22 входа из 22 с тем же
значением, типом и текстом строки. Решение: обобщить `run_config_value` в `read_field` (`data_schema_module/core/validators.py`);
`NumberRule`, `from_field`, `check_number`, `read_number` в `main` не идут; `FieldMeta` и `SchemaBase` в серии не трогаем (172 наследника в 125 файлах).
Developer проверил: тексты v3 дословно выходят из `ValidationError.errors()[0]` (`type` + `ctx`) плюс класс входа.

## 4. Диаграммы

Как сейчас: у числа нет одного судьи.

```mermaid
flowchart LR
  Y["system.yaml"] --> D["dict через границу процесса"]
  R["рецепт"] --> D
  S["запись из сессии"] --> W["validate_layer_section: свободный documents.config не виден"]
  D --> A["run_config_value: Pydantic strict, 4 ключа"]
  D --> B["journal: 4 копии разбора поля"]
  D --> C["_sane_interval, _sync_wait: руками"]
  D --> H["history: два разборщика расходятся"]
  D --> E["validate_ttl, busy_timeout, heartbeat: float() со своими умолчаниями"]
  D --> P["плагины: 60 PluginConfig, ctx.config сырой"]
```

Как предлагает CTO: один судья, две двери.

```mermaid
flowchart TD
  Y["system.yaml / рецепт / запись из сессии"] --> M["мягкая дверь: старт и смена, WARNING без значения, warn/off"]
  Y --> T["строгая дверь: запись и CI, отказ до записи"]
  M --> J["один судья: схема поля, Pydantic Field(strict, gt, le, allow_inf_nan=False); read_field, check_mode, report"]
  T --> J
  J --- R1["RunConfig: run_config_value = обёртка"]
  J --- R2["process_module: схема purge_interval_sec"]
  J --- R3["Services/documents: схема sync_busy_timeout_sec"]
  J --- R4["история: один читатель (T2)"]
  J --- R5["журнал: sanitize вместо 4 копий (T2)"]
```

Почему лучше: одно правило в одном месте (вместо ~25); мягкая и строгая двери не расходятся; брак слышен и не ломает старт; один негодный ключ не портит
соседей (E2); слои не теряют годное значение (R6); правило слоёв цело; `FieldMeta`/`SchemaBase` не трогаем. Цена: числовые строки перестают
приниматься в переводимых ключах; `off` значит «молча»; два языка объявления (`FieldMeta` для форм GUI, `Field(strict)` для границ конфига) пока рядом.

## 5. План задач

| Шаг | Что | Класс | Исполнитель | Зависит |
|---|---|---|---|---|
| T0′ | `read_field` + `check_mode` + `report` в `validators.py`; `run_config_value` — обёртка; поля двух малых схем (`purge_interval_sec`, `sync_busy_timeout_sec`); `config_check` через `_JOURNAL_KEYS`; `number_rule.py` убрать | Middle | developer → reviewer; слепой tester переводит H1–H14 на `read_field`; полный прогон + матрица | спецификация v4 |
| T2 | `sanitize(schema, data)` по слою до слияния; оба разборщика истории на одном читателе (E2, E3: у `purge_interval_sec` граница `gt=0`); 4 места журнала | Senior | teamlead → reviewer | T0′ |
| T3 | линт поставляемых конфигов в CI: `sanitize` по yaml, `assert not issues` | Middle | developer | T2 |
| T4 | перевод ключей с числовыми строками: `busy_timeout_sec` (включая `0`, отрицательное, `nan`), `retention_sec`, `queue_capacity` | Middle | developer | T3 и решение владельца |
| T5 | поле `observability.config_check`; граница записи для `documents.config` через `config_schema` фабрики; снимок К5 | Senior | teamlead | T2 |

Отдельными задачами, вне серии: ключ heartbeat дважды (смена формата конфига всех процессов); `bool("false")` в sql; двойная проверка регистра и
`nan`/`"7"`/`True` в ней; сверка 60 `PluginConfig` с `ctx.config`; `ConfigLoader.validate` без применения.

Риски: новое поле `ObservabilityConfig` сдвигает снимок К5 (число ключей L0) — править в том же коммите; `sanitize` возвращает только присланные ключи
(`exclude_unset`); один вызов `sanitize` на обеих дорогах (старт ↔ смена), иначе строка повторится на каждый разбор; полный набор фреймворка (`heavy`).

## 6. Место в 1.0 и 2.0 (разделение принято владельцем 2026-12-02: «как считаешь, разделяй»)

Цель 1.0 — волны 0–6 очереди; журнал в 1.0: строка 2.7 «1.5a → 1.5m → 1.5i → 1.5j → 2.6». `ORDER.md`: «ниже строки 27a — 2.0»; уборка
фреймворка и «framework-architecture-rework» — 2.0.

| Часть | Куда | Почему |
|---|---|---|
| T0′ | **1.0**, журнал, хвост 1.5i | ключ 1.5i (`purge_interval_sec`) без причины в логе противоречит принципу «поломка разбирается одним `backend_ctl`»; малый риск, поведение и тексты прежние |
| E2, E3 (дефекты истории) | **1.0 только если** достижимы с файла рецепта на старте (не прослежено); иначе 2.0 в T2 | опечатка рецепта включает выключенное хранилище; рецепт при старте — часть 1.0 |
| T2, T3, T5 | **2.0** | меняют слияние слоёв, снимок К5, нужен полный набор; родственны уборке фреймворка |
| T4 | **2.0**, после слова владельца | меняет принимаемые значения |
| отдельные (heartbeat, `bool("false")`, регистры, `PluginConfig`) | **2.0**; `bool("false")` — по реестру дефектов | не блокируют 1.0 |

## 7. Решения владельца (открытые)

Совет CTO и лида совпадает по всем четырём:
1. Числовые строки (`"3.0"`) — отвергать везде, с предупреждением (нужно к T4). Изменение против прежнего совета лида «принимать с предупреждением»: довод CTO — политика по ключу снова даёт частные копии, а `RunConfig` уже отвергает `"2"` и `True`.
2. Брак в верхнем слое — оставлять значение нижнего слоя (T2).
3. Рецепт L2 может ставить `config_check: off` (T5).
4. Отрицательный предел истории — брак; у `purge_interval_sec` и ноль (T2).
5. Место T0′–T5 в 1.0/2.0 по таблице §6 — решено владельцем 2026-12-02; условие по E2 и E3 (достижимость с файла рецепта) остаётся, ответы 1–4 не даны.

## 8. Что осталось открытым

- Проходит ли L2-секция рецепта проверяющую дверь до `proc_dict` дочернего процесса на старте и что делает вызывающий код при отказе `replace_layer` (E2 доказан внутри процесса, не путь от файла).
- Поведение потребителей при `nan` и `history.purge_interval_sec=0`; `LoggerChannelSchema`/`LoggerScopeSchema` для `channels`/`scopes`; модуль `recipe`; камеры.
- E1 прогонялся на одном правиле (0, 604800]; включительная нижняя граница, `sync_busy_timeout_sec` и связка с `config_check` на таблице не прогонялись.
- `Decimal`/`Fraction` схема принимает, `check_number` отвергал (принять и записать отличие); `bool_type` у `StrictBool` — запасная причина «значение не подходит»; поля без умолчания у соседей (нужно статическое умолчание у всех полей малой схемы).
- Страница трёх модулей: подсчёты по статическим импортам (расхождение с атласом на 2); `sentrux dsm` вернул «No scan data», qex не использовался (ollama выключен).
- JIW: полный набор фреймворка, `Services/journal` целиком, `otel_export`, `multiprocess_prototype/backend/tests`, матрица поломок и ревью не выполнены; слияние в `main` не делалось, push нет.

## 9. Ссылки

- Спецификация JIW v4: [`2026-12-02_journal-interval-warn-spec.md`](2026-12-02_journal-interval-warn-spec.md).
- Карта потока конфигов: [`docs/maps/config-flow.md`](../maps/config-flow.md).
- Коммиты ветки `fix/journal-purge-interval-warn`: `1f65b5803` (спека v3), `2694d9ad2` (слепые тесты), `e579462bf` (реализация на `NumberRule`, к замене), коммит спецификации v4.
- Очередь: файлы `plans/queue/inbox/2026-12-02_journal-cfg_*.md`.
