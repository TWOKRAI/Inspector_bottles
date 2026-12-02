# Task JIW — общая проверка числового ключа конфига: читатель по полю схемы, предупреждение в логе, режим `warn`/`off`

**Level:** Middle (Sonnet). **Chain:** `tester(RED, слепой) -> developer(GREEN) -> docs -> reviewer`.
**Решение владельца 2026-12-02:** строгую проверку `purge_interval_sec` оставить, но отклонённое значение пишет WARNING; механизм
сделать универсальным (поле схемы на ключ, один читатель, включается по конфигу), «чтобы и для других ключей было».
**Ветка:** `fix/journal-purge-interval-warn` (от `main` 0584ddc32). **Refs:** `plans/2026-11-27_journal-unified-service/plan.md`.
**Module contract:** новый публичный API `data_schema_module` (README/STATUS/DECISIONS модуля — обязательны, пишет docs-этап).
**Handoff:** none.
**Версия:** v4.2 (вердикт CTO 2026-12-02, правки стадии 0 ревью). Действует раздел «v4» ниже; исходные DESIGN §2–§4, FILES, Acceptance H/W/D v3 — в файле `2026-12-02_journal-interval-warn-spec-v3.md` (история, с оговорками v4).

## Goal

Один читатель (`read_field` и надстройки, `data_schema_module/core/validators.py`) проверяет числовой ключ словаря-конфига по полю схемы
(`Field(gt=, le=, strict=True, allow_inf_nan=False)`: границы и умолчание объявлены один раз, в схеме). Негодное значение заменяется умолчанием поля,
как и раньше, но в лог идёт одна строка WARNING с причиной. Режим `warn` (умолчание) / `off` (проверка и лог выключены, результат тот же)
задаётся ключом `config_check` в том же словаре. На читатель переезжают два ключа: `purge_interval_sec`
(`process_module/managers/observability_wiring.py`) и `sync_busy_timeout_sec` (`Services/documents/wiring.py`). Прочие ключи — не в этой
задаче (см. Out of scope), но подключаются полем схемы и одним вызовом читателя.

> Тело v3 (исходные DESIGN §1–§4, FILES, Acceptance, Out of scope, Test radius) вынесено в [`2026-12-02_journal-interval-warn-spec-v3.md`](2026-12-02_journal-interval-warn-spec-v3.md); ниже — действующая v4.2.

# v4 — вердикт CTO (2026-12-02): судья «один ключ через схему», `NumberRule` не идёт в `main`

**Статус:** v3 выше сохранена как история и действует только там, где v4 её не меняет. Коммит `e579462bf` (GREEN по v3) остаётся в истории ветки;
серия, уходящая в `main`, без `number_rule.py` (см. FILES v4). Код и тесты по v4 пока не менялись. Редакция v4.1: правки стадии 0 ревью (решения лида 1–8) внесены.

**Почему.** В проекте уже есть судья «один ключ через схему»: `run_config_value` (`process_manager_module/process/run_config.py:36-51`, 4 вызова в
`process_manager_process.py`: строки 319, 325, 1450, 1514; `Field(gt=0, strict=True, allow_inf_nan=False)`, ADR-PMM-049) и 4 копии в `Services/journal`. Третий язык
объявления границ (`NumberRule`) не нужен. Судья — Pydantic на поле схемы; причина берётся из `ValidationError.errors()[0]` (`type`, `ctx`) и класса входа; значение
входа в текст не подставляется (`msg` и `input` ошибки не читаются).

## Проверка до записи (запуск, не чтение)

Дерево `worktrees/jiw`, Pydantic 2.13.2; путь `multiprocess_framework.__file__` внутри `jiw`.

- **E1** (`cto_repro2.py`, без правок): `22/22 identical (value, type, text)`.
- **Сравнение с `run_config_value` (скрипт ревьюера `rv_a.py`, читатель по тексту v4 и обёртка «`None` сначала, затем `read_field`»)**: `diffs: 0 of 192`
  (4 ключа `RunConfig` x 24 входа x 2 варианта обёртки; число 192, не 152). Без первой строки `model_fields[key]` чужой ключ даёт `AttributeError` (`getattr` на модели без такого поля) вместо `KeyError`; копия `rv_a.py` с первой строкой `default = schema_cls.model_fields[key].default` (п. 4 ниже): `diffs: 0 of 192`, чужой ключ при `raw` = `None`, `5`, `"x"` -> `KeyError` в обоих вариантах.
- **Пробы таблицы причин** (`rv_b.py`, `rv_b2.py`): воспроизводятся как в таблице ниже (в том числе `Decimal`/`Fraction`).
- **Типы ошибок по входам** (схема `S`: `Annotated[float, Field(gt=0, le=604800, strict=True, allow_inf_nan=False)] = 3600.0`, один ключ):

| вход | `errors()[0]` | причина (текст v3) |
|---|---|---|
| `True`, `False` | `float_type` | `bool, нужно число` (по классу входа) |
| `"60"`, `"abc"` | `float_type` | `строка, нужно число` |
| `None`, `[1]`, `{}`, `(1,)`, `b"1"`, `1j` | `float_type` | `тип <имя>, нужно число` |
| `10**400`, `-(10**400)` | `float_type` | `не конечное число` (вход — `int`) |
| `nan`, `inf`, `-inf` | `finite_number` | `не конечное число` |
| `-1.0`, `0`, `0.0`, `-0.0` | `greater_than`, `ctx={'gt': 0.0}` | `не больше 0` |
| `604800.5`, `1e10`, `10**308` | `less_than_equal`, `ctx={'le': 604800.0}` | `больше 604800` |
| `Decimal("5")`, `Fraction(1, 2)` | годно | — (`5.0`, `0.5`) |
| `Decimal("NaN")`, `Decimal("Infinity")`, `Decimal("1E+400")` | `finite_number` | `не конечное число` |
| `Decimal("sNaN")` | `float_type` | `тип Decimal, нужно число` |
| `Fraction(10**30, 1)` (поправка после шага 2) | `less_than_equal` | `больше 604800` |
| `Decimal("0")`, `Decimal("1E-400")`, `Fraction(0, 1)` | `greater_than` | `не больше 0` |
| `Field(ge=0, le=60)`: `-1` | `greater_than_equal`, `ctx={'ge': 0.0}` | `меньше 0` |
| `Field(ge=0, le=60)`: `0` | годно | — (`0.0`) |
| без границ: `-7`, `1e12` | годно | — (`-7.0`, `1000000000000.0`) |
| `Field(multiple_of=5)`: `7` | `multiple_of` | вне таблицы -> `значение не подходит` |
| `StrictBool`-поле (`RunConfig.run_gate`): `"yes"`, `1`, `None`, `0` | `bool_type` | вне таблицы -> `значение не подходит` |

  `ctx`-границы приходят как `float`; `format(x, ".15g")` даёт `0` и `604800`: тексты v3 дословны. Грамматика сообщений Pydantic не нужна: таблица из пяти типов ошибок
  (`float_type` — четыре строки по классу входа: `bool` -> `str` -> `int` -> иной; `finite_number`; `greater_than`; `greater_than_equal`; `less_than_equal`) и запасной текст.
  Годное значение возвращается как `float` (`60 -> 60.0`, `IntEnum` -> `1.0`).
- **Охранники покрытия схем** (`test_f2_task29_*`): обходят `ObservabilityConfig.model_fields` рекурсией по под-`SchemaBase`, `__subclasses__` не используют, автореестра в `__init_subclass__` у `data_schema_module` нет.
  Пробой `guard_probe.py` (приватная `SchemaBase`-схема с полем `purge_interval_sec` на уровне модуля `observability_wiring`): `leaf paths before/after private schema: 54 54 identical: True`; приватная схема из листьев недостижима.
- **База `RunConfig`**: `SchemaBase` (`RunConfig.__mro__[1:3]` = `SchemaBase`, `SchemaMixin`), не `BaseModel`.

**Что из проверки решено лидом:** (1) `Decimal`/`Fraction` — ПРИНЯТЫ, предпроверки `isinstance` нет (литералы — Acceptance v4); (2) соседнее поле без умолчания (`model_validate({"k": 3})` на схеме с `other: int`
даёт `missing loc=('other',)` на годном значении) — закрыто `Pre` и тестом, не обещанием;
(3) тип ошибки вне таблицы (`bool_type`, `multiple_of`, и любой будущий) — запасной текст `значение не подходит`; (4) `config_check` — не поле схемы: мусор в режиме обязан давать `warn`, а не отказ
(H13, D1), режим читает `check_mode`; (5) словарный уровень — `read_config_key`, ПРИНЯТ.

## DESIGN v4 (заменяет §1 v3; §2–§4 v3 действуют с оговорками ниже)

1. **`data_schema_module/core/validators.py`** (рядом с `DataValidator`), экспорт из `data_schema_module/__init__.py` (правило R-1: потребители ходят через фасад) — ТОЛЬКО `read_field`, `read_config_key`, `warn_rejected`, `check_mode` (как нужно тестам). Ничего не логирует
   сам и не импортирует `logger_module`: писатель приходит параметром `warn`. Слово `NumberRule` запрещено в этих файлах (комментарии и докстринги тоже, см. храповик).
   - `read_field(schema_cls, key, raw) -> tuple[Any, str | None]` (числовые поля дают `float`). Первая строка: `default = schema_cls.model_fields[key].default` — чужой ключ -> `KeyError`, как у `run_config_value`.
     Судья — один вызов `schema_cls.model_validate({key: raw})` (`TypeAdapter` по полю отвергнут: судья должен быть тем же, что у строгой двери `RunConfig`). Причина — по таблице выше
     (`bool` -> `str` -> иной тип `тип <имя>, нужно число` -> `не конечное число` -> нижняя -> верхняя; `.15g` для границ); тип ошибки вне таблицы -> `значение не подходит`.
     `None` — обычное значение (`тип NoneType, нужно число`): «ключа нет» решает вызывающий.
     **Pre:** `key` объявлен в `schema_cls.model_fields`; у всех полей схемы статическое умолчание (`default` не `PydanticUndefined`, `default_factory is None`) — стражится тестом. **Post:** возвращает
     `(значение или умолчание поля, причина | None)`; не бросает на негодном значении; значение входа в результат и в причину не попадает.
   - `check_mode(raw) -> str`: `"off"` -> `"off"`, остальное (в том числе мусор) -> `"warn"` (переезжает из `number_rule.py` как есть).
   - `warn_rejected(reason, *, key, default, scope, mode="warn", warn=None) -> None` (было `report`): голос. `reason is None` — пустая операция (`warn` не вызывается, исключения нет).
     Иначе одна строка `f"{scope}: {key} негоден — {reason}; взято {default}"` одним вызовом `warn`; `mode="off"` и `warn=None` — ничего; любое `mode`, кроме `"off"`, ведёт себя как `"warn"`;
     вызов `warn` обёрнут в `try/except Exception: pass` (отказ писателя не меняет результат). Отдельно от `read_field`: читатель чист, голос подключает вызывающий.
   - `check_field(schema_cls, key, raw, *, scope, mode="warn", warn=None) -> Any` — единственное место сборки «`read_field` -> `if reason is not None: warn_rejected`»; возвращает значение. Публична: экспортируется из фасада `data_schema_module/__init__.py` (решение лида, v4.2: копию сборки в `_sane_interval` не держим).
     Имя — предложение исполнителя (решение лида: «одна небольшая функция уровня значения»). Это уровень значения: им пользуется `_sane_interval(raw, mode)`.
   - `read_config_key(schema_cls, cfg, key, *, scope, warn=None) -> Any` — словарный уровень (ПРИНЯТ). `cfg` не `dict` или ключа нет -> умолчание поля МОЛЧА; ключ есть (в том числе со значением `None`) ->
     `check_field(schema_cls, key, cfg[key], scope=scope, mode=check_mode(cfg.get("config_check")), warn=warn)`.
     **Pre:** `key` объявлен в `schema_cls` (иначе `KeyError`). **Post:** возвращает годное значение или умолчание поля; негодное -> одна строка в `warn` (кроме `mode="off"`, `warn=None`).
   - Сборка «`read_field` -> `warn_rejected`» живёт в одном месте — `check_field` в `validators.py`; её зовут `read_config_key` (словарный уровень) и `_sane_interval` в `observability_wiring.py` (уровень значения) через фасад. Копий сборки нет.

### DESIGN v4: обёртка PM, схемы ключей и вызывающие

2. **`run_config_value(key, raw)`** — короткая обёртка поверх `read_field(RunConfig, key, raw)`: `raw is None` проверяется ДО `read_field` (`None` у ключей PM значит «ключа нет» -> `(RunConfig.model_fields[key].default, True)`),
   иначе `value, reason = read_field(RunConfig, key, raw)` и `(value, reason is None)`. Контракт `(значение, годно)`, `KeyError` на чужой ключ (в обеих ветках) и 4 вызова в `process_manager_process.py` (319, 325, 1450, 1514) не меняются;
   `test_run_config_and_view.py` и `_hazards.py` остаются приёмкой.
3. **Две малые схемы рядом с читателем**: класс-основа — `SchemaBase`, как у `RunConfig`; уровень модуля; приватные имена; границы объявлены в `Field` один раз; константы `DEFAULT_*`/`MAX_*` переиспользуются, числа не дублируются:
   - `observability_wiring.py`: `_PurgeIntervalSchema` с полем `purge_interval_sec: Annotated[float, Field(gt=0, le=MAX_PURGE_INTERVAL_SEC, strict=True, allow_inf_nan=False)] = DEFAULT_PURGE_INTERVAL_SEC`
     (`_PURGE_INTERVAL_RULE` уходит);
   - `Services/documents/wiring.py`: `_SyncWaitSchema` с полем `sync_busy_timeout_sec: Annotated[float, Field(gt=0, le=_SYNC_WAIT_MAX_SEC, strict=True, allow_inf_nan=False)] = DEFAULT_SYNC_BUSY_TIMEOUT_SEC`
     (`_SYNC_WAIT_RULE` уходит); `config_check` в `_JOURNAL_KEYS` остаётся (§3 v3).
   - `_sane_interval(raw, *, mode="warn")`: `value, reason = read_field(_PurgeIntervalSchema, "purge_interval_sec", raw)`; затем `warn_rejected(reason, key="purge_interval_sec", default=DEFAULT_PURGE_INTERVAL_SEC, scope="documents", mode=mode, warn=_unwired_log.warning)`; возврат `value`;
     `_purge_interval(config)` = `read_config_key(_PurgeIntervalSchema, config, "purge_interval_sec", scope="documents", warn=_unwired_log.warning)`;
     `_sync_wait(cfg)` = `read_config_key(_SyncWaitSchema, cfg, "sync_busy_timeout_sec", scope="documents", warn=_logger.warning)`.
     Поведение, тексты записей, `mode="off"` у двух внутренних вызовов (`sweep_process_documents`, `_sweeper_loop`) и чтение писателя (`_unwired_log.warning`, `_logger.warning`) в момент вызова (в теле функции) — §2–§3 v3.
4. **В `main` не идут**: `core/number_rule.py`, `NumberRule`, `from_field`, `check_number`, `read_number` и их экспорт из `data_schema_module/__init__.py`. Ничего публичного без вызывающих. **Решение лида:** `number_rule.py` убирается НОВЫМИ коммитами поверх `e579462bf`, ветку не пересобираем.
5. `FieldMeta` и `SchemaBase` этой серией не трогаются; мост `from_field` (§1 v3) отменён.
6. **Храповик:** команда `git grep -F -n NumberRule -- 'multiprocess_framework/**/*.py' 'Services/**/*.py' 'Plugins/**/*.py' 'multiprocess_prototype/**/*.py' ':!**/tests/**'` даёт 0 вхождений
   (на `HEAD` `jiw` сейчас 12: `number_rule.py` 6, `data_schema_module/__init__.py` 2, `observability_wiring.py` 2, `Services/documents/wiring.py` 2 — до GREEN-2 храповик красный). Сам храповик живёт в
   `multiprocess_framework/modules/data_schema_module/tests/test_read_field.py` (исключён маской `:!**/tests/**`). Слово `NumberRule` запрещено и в комментариях, и в докстрингах новых и правленых не-тестовых файлов.

## FILES v4 (порядок стадий)

**Стадия T — слепой тестер, ОДИН коммит `test(...)`:**
1. СОЗДАЁТ `multiprocess_framework/modules/data_schema_module/tests/test_read_field.py`: перевод H1–H14 по таблице Acceptance v4; плюс тест на `KeyError` (чужой ключ, п. 1 DESIGN); тест запасного текста;
   тесты `Decimal`; храповик `NumberRule`.
2. СОЗДАЁТ `Services/documents/tests/test_config_key_schemas_pre.py` (тем же коммитом): тест `Pre` («у всех полей статическое умолчание») по `RunConfig`, `_PurgeIntervalSchema`, `_SyncWaitSchema`.
   Он живёт в `Services/documents/tests/`, а не в `data_schema_module/tests/`: framework-тест не должен импортировать `Services`.
3. УДАЛЯЕТ `multiprocess_framework/modules/data_schema_module/tests/test_number_rule.py`.
   Developer тест слепого тестера не удаляет и не правит: красный, который он считает неверным тестом, — лиду.

**Стадия GREEN-2 — developer, после стадии T и слова лида; отдельные коммиты поверх `e579462bf`:**
4. `multiprocess_framework/modules/data_schema_module/core/validators.py` — `read_field`, `check_mode`, `warn_rejected`, `check_field`, `read_config_key`.
5. `multiprocess_framework/modules/data_schema_module/__init__.py` — экспорт `read_field`, `check_field`, `read_config_key`, `warn_rejected`, `check_mode` вместо `NumberRule`, `check_number`, `read_number`, `check_mode` из v3.
6. `multiprocess_framework/modules/data_schema_module/core/number_rule.py` — удалить новым коммитом (ветка не пересобирается, решение лида).
7. `multiprocess_framework/modules/process_manager_module/process/run_config.py` — `run_config_value` обёрткой.
8. `multiprocess_framework/modules/process_module/managers/observability_wiring.py` — `_PurgeIntervalSchema`, `_sane_interval`, `_purge_interval`.
9. `Services/documents/wiring.py` — `_SyncWaitSchema`, `_sync_wait`.
10. `Services/documents/tests/test_sync_wait.py` — как в `e579462bf` (таблица «значение -> причина»), без изменений.

Docs (после GREEN-2, отдельный агент): README/STATUS/DECISIONS `data_schema_module` (читатель, голос, режим; граница «писатель — параметр»), `process_manager_module/DECISIONS.md` (ADR-PMM-049: `run_config_value` стал обёрткой),
`process_module/DECISIONS.md` (~стр. 4754) и `STATUS.md` (~стр. 11).

## Acceptance v4

**Без изменений (приёмка обёрток):** `test_purge_interval_warning.py` (W1–W6, 29) и `test_sync_wait_rule.py` (D1–D3, 16); W7 (`test_interval_is_sanitised_before_purge_periodic`,
`test_zero_and_garbage_interval_fall_back_to_the_default`) и оба `test_run_config_and_view*.py` — прогоном исполнителя.

**H1–H14 (68 тестов `test_number_rule.py`) переезжают в `test_read_field.py`; вызов меняется так** (`S` — схема из таблицы выше; `Schema` для H11/H14 — схемы с нужными `Field`):

| группа (тесты) | было (v3) | станет (v4) |
|---|---|---|
| H1–H6 (`test_h1_bool_is_rejected` … `test_h6_upper_bound_…`) | `check_number(raw, rule, scope=, warn=calls.append) == 3600.0`, `calls == [строка]` | `read_field(S, "k", raw) == (3600.0, причина)` — таблица «значение -> причина» та же; строка целиком — отдельным тестом `warn_rejected` |
| H7 (`test_h7_valid_value_…`) | `check_number(...) == число`, `calls == []` | `read_field(S, "k", raw) == (число_float, None)` |
| H8 (`test_h8_value_never_enters_the_text`) | `warn` вызван один раз, текст без значения | `warn_rejected(...)` вызван один раз, текст без значения; причина из `read_field` на `"секрет-60"` и `["секрет-60"]` — литерал без значения |
| H9 (`test_h9_mode_off_…`, `test_h9_any_mode_except_off_…`) | `check_number(..., mode="off" / warn=None / mode=мусор)` | `warn_rejected(причина, key=, default=, scope=, mode="off")`, `warn=None`, `mode="мусор"` -> тот же `warn`; `warn_rejected(None, ...)` — `warn` не вызван |
| H10 (`test_h10_failing_writer_…`) | `check_number("60", rule, warn=boom) == 3600.0` | `warn_rejected(..., warn=boom)` не бросает; `read_field` и без голоса возвращает умолчание |
| H11 (`test_h11_rule_without_bounds_…`, 3) | `NumberRule("k", 5.0)` | схема без границ (`Annotated[float, Field(strict=True, allow_inf_nan=False)] = 5.0`): `-7 -> (-7.0, None)`, `1e12 -> (1e12, None)`, `"x" -> (5.0, "строка, нужно число")` |
| H12 (`test_h12_…`, 3) | `read_number(cfg, rule, ...)` | `read_config_key(S, cfg, "k", scope=, warn=calls.append)`: `{}`, `None`, `"не словарь"` -> умолчание тихо; `{"k": None}`, `{"k": "60"}` -> умолчание + одна запись; `{"k": 120}` -> `120.0` тихо |
| H13 (`test_h13_check_mode_table`, `…off_silences_read_number`, `…garbage_config_check…`) | `check_mode`, `read_number` | `check_mode` без изменений; `read_number` -> `read_config_key` (`config_check: "off"` — запись не вызвана; `"мусор"` — одна запись) |
| H14 (`test_h14_…`, 6) | `NumberRule.from_field("k", 2.0, FieldMeta("x", min=0, max=60))` | `from_field` отменён; границы читает схема: `Field(ge=0, le=60)`: `0 -> (0.0, None)`, `-1 -> причина "меньше 0"`, `61 -> "больше 60"`, `60 -> (60.0, None)`; `Field(gt=0, le=60)`: `0 -> "не больше 0"`; без границ — любое конечное |

**Новые тесты `test_read_field.py` (стадия T):**
- **`Decimal` (принят):** `read_field(S, "k", Decimal("5")) == (5.0, None)`; `read_field(S, "k", Decimal("NaN")) == (3600.0, "не конечное число")`; `read_field(S, "k", Decimal("sNaN")) == (3600.0, "тип Decimal, нужно число")`.
- **`KeyError`:** `read_field(S, "нет_такого", 5)` и `read_field(S, "нет_такого", None)` бросают `KeyError`.
- **Запасной текст (защита от смены версии Pydantic):** схема `Annotated[float, Field(multiple_of=5, strict=True, allow_inf_nan=False)] = 10.0`: `read_field(M, "k", 7) == (10.0, "значение не подходит")`
  (тип ошибки `multiple_of` вне таблицы); `RunConfig`, поле `run_gate`: `read_field(RunConfig, "run_gate", "yes") == (False, "значение не подходит")`, значения входа в причине нет.
- **`Pre`** (файл `Services/documents/tests/test_config_key_schemas_pre.py`, не `test_read_field.py`): один параметризованный тест по `RunConfig`, `_PurgeIntervalSchema` и `_SyncWaitSchema` (`ow._PurgeIntervalSchema`, `wiring._SyncWaitSchema`): для каждого поля `field.default is not PydanticUndefined` и `field.default_factory is None`.
- **Храповик:** тест запускает `git grep -F -n NumberRule -- 'multiprocess_framework/**/*.py' 'Services/**/*.py' 'Plugins/**/*.py' 'multiprocess_prototype/**/*.py' ':!**/tests/**'` в корне репозитория и ждёт 0 вхождений (вывод пуст, код возврата 1).
- `run_config_value`: старые тесты зелёные без правок.

## Тестовый радиус v4

Исполнитель GREEN-2 обязан прогнать: `data_schema_module/tests` (целиком, в том числе `test_read_field.py`, `test_logger_seam_no_direct_logger_import.py`),
`multiprocess_framework/modules/tests/test_import_cycles_ratchet.py`, `process_module/tests/test_document_sweeper_hazards.py`, `test_document_sweeper_thread.py`, `test_observability_documents_hazards.py`,
`test_purge_interval_warning.py`, оба `process_manager_module/tests/test_run_config_and_view.py` и `test_run_config_and_view_hazards.py`, `Services/documents/tests`, `Services/journal/tests/test_journal_hazards.py`,
`logger_module/tests/test_std_logger_guard.py` (известный красный C-106 — сравнить, что красных не стало больше), `scripts/validate.py`. **Перед `main`:** любой не-md файл в `multiprocess_framework/` -> полный набор фреймворка
(`heavy`, окно) + `Services/journal`, `Services/documents`, `Plugins/io/otel_export/tests`, `multiprocess_prototype/backend/tests`.

## Out of scope v4 (серия T2+; пункты v3 про `busy_timeout_sec`, `retention_sec`, `_number` истории, `queue_capacity`, `max_rows_per_journal`, «только L1» остаются в силе)

- `sanitize` по слою; двойной разборщик истории; `purge_interval_sec <= 0` у истории (E3: `0 -> 0.0`, «предел СНЯТ»); пульс (`heartbeat`) дважды; `bool(fork_safe)`; `PluginConfig`; `FieldMeta`.

## Решено лидом при ревью v4.1

1. Тест `Pre` для трёх схем живёт в `Services/documents/tests/test_config_key_schemas_pre.py`; тестер создаёт его тем же коммитом стадии T (framework-тест не импортирует `Services`).
2. `check_field` публична и экспортируется из фасада вместе с `read_field`, `read_config_key`, `warn_rejected`, `check_mode` (v4.2: копии сборки в `_sane_interval` нет; решение лида).
3. `number_rule.py` убирается НОВЫМИ коммитами поверх `e579462bf`; ветку не пересобираем.

## Что осталось открытым (для лида)

1. (Снят в v4.2.) `check_field` экспортируется из фасада, `_sane_interval` зовёт её; копии сборки нет.
2. `warn_rejected` и `check_mode` экспортируются из фасада ради тестов H8–H10, H13; production-вызывающие у них внутри `validators.py` (`check_field`, `read_config_key`).
3. Тип возврата `read_field`: `tuple[Any, str | None]` (поле `run_gate` даёт `bool`, числовые — `float`).
4. Текст запасной причины `значение не подходит` — предложение исполнителя; закреплён тестами.
5. Охранники `test_f2_task29_*` проверены пробой (приватная схема не меняет 54 листа), но не прогоном самих тестов с реальным классом: класса в коде ещё нет.
