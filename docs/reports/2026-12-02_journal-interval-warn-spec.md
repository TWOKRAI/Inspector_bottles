# Task JIW — общая проверка числового ключа конфига: правило, предупреждение в логе, режим `warn`/`off`

**Level:** Middle (Sonnet). **Chain:** `tester(RED, слепой) -> developer(GREEN) -> docs -> reviewer`.
**Решение владельца 2026-12-02:** строгую проверку `purge_interval_sec` оставить, но отклонённое значение пишет WARNING; механизм
сделать универсальным (правило на ключ, один помощник, включается по конфигу), «чтобы и для других ключей было».
**Ветка:** `fix/journal-purge-interval-warn` (от `main` 0584ddc32). **Refs:** `plans/2026-11-27_journal-unified-service/plan.md`.
**Module contract:** новый публичный API `data_schema_module` (README/STATUS/DECISIONS модуля — обязательны, пишет docs-этап).
**Handoff:** none.

## Goal

Один помощник проверяет числовой ключ словаря-конфига по правилу (границы, умолчание). Негодное значение заменяется умолчанием, как
и раньше, но в лог идёт одна строка WARNING с причиной. Режим `warn` (умолчание) / `off` (проверка и лог выключены, результат тот же)
задаётся ключом `config_check` в том же словаре. На помощник переезжают два ключа: `purge_interval_sec`
(`process_module/managers/observability_wiring.py`) и `sync_busy_timeout_sec` (`Services/documents/wiring.py`). Прочие ключи — не в этой
задаче (см. Out of scope), но подключаются одной строкой правила.

## DESIGN (решено лидом — не выводить заново)

### 1. Помощник — `multiprocess_framework/modules/data_schema_module/core/number_rule.py` (новый файл), экспорт из `data_schema_module/__init__.py`

```python
@dataclass(frozen=True)
class NumberRule:
    key: str                      # имя ключа в словаре
    default: float                # что вернуть при браке (и когда ключа нет)
    lo: float | None = None       # нижняя граница; значение должно быть СТРОГО больше lo
    hi: float | None = None       # верхняя граница; значение не больше hi (включительно)

    @classmethod
    def from_field(cls, key: str, default: float, meta: FieldMeta, *, lo_exclusive: bool = False) -> "NumberRule": ...

def check_number(raw: Any, rule: NumberRule, *, scope: str, mode: str = "warn",
                 warn: Callable[[str], None] | None = None) -> float: ...
def read_number(cfg: Any, rule: NumberRule, *, scope: str,
                warn: Callable[[str], None] | None = None) -> float: ...
def check_mode(raw: Any) -> str: ...   # "warn" | "off"
```

(Аннотации — стиль Python 3.12: `float | None`, не `Optional`.)

- `NumberRule.from_field(key, default, meta, lo_exclusive=False)`: правило из уже объявленного `FieldMeta` схемы — `hi = meta.max`; нижняя граница
  `lo = meta.min` (у `FieldMeta` она ВКЛЮЧИТЕЛЬНАЯ: при `lo_exclusive=False` значение, равное `meta.min`, годно — реализовать как `value < meta.min` → брак; при
  `lo_exclusive=True` — как строгое `<=`). Это мост к полям схем: ограничение объявляют один раз в `FieldMeta(min=, max=)`, а помощник добавляет то, чего
  `FieldMeta.validate_value` не делает (`bool`, `nan`/`inf`, строки, предупреждение, режим). Сегодня потребителей нет (у `documents.config` нет полей: см. §4);
  код заморожен до первого поля — покрывается только тестами H14. Если `meta.min`/`meta.max` — `None`, граница не применяется.
  Для этого `NumberRule` хранит флаг включительности нижней границы: добавить поле `lo_inclusive: bool = False` (строгая по умолчанию, как у `lo`).

- `check_number`: годное → `float(raw)`; негодное → `rule.default`. Годное: `int` или `float` (но не `bool`), конечное, `> lo` (если `lo` задан),
  `<= hi` (если `hi` задан). Порядок проверок и причина (литералы, ровно одна на вызов):
  1. `bool` → `bool, нужно число`
  2. `str` → `строка, нужно число`
  3. не `int`/`float` (в том числе `None`, `list`) → `тип <type(raw).__name__>, нужно число`
  4. `int` не приводится к `float` (`OverflowError`), `nan`, `±inf` → `не конечное число`
  5. `lo is not None` и (`value <= lo` при строгой границе | `value < lo` при `lo_inclusive=True`) → строгая: `не больше <lo>` (для `lo=0`: `не больше 0`);
     включительная: `меньше <lo>`
  6. `hi is not None and value > hi` → `больше <hi>` (для `hi=604800`: `больше 604800`)
  Число в тексте форматировать `format(x, ".15g")` (а не `:g`: `:g` печатает 6 значащих цифр, `5184000.0` → `5.184e+06`).
- `mode` не из `{"warn", "off"}` при прямом вызове `check_number` — любое значение, кроме `"off"`, ведёт себя как `"warn"`.
- Запись: `warn(f"{scope}: {rule.key} негоден — {причина}; взято {rule.default}")` — один вызов, значение `raw` в текст НЕ подставляется
  (только причина и имя типа). `mode="off"` → `warn` не вызывается, возврат тот же. `warn=None` → ничего не пишется, возврат тот же.
- **`warn` не имеет права менять результат:** вызов обёрнут в `try/except Exception: pass` внутри помощника (падение писателя логгера не
  должно отменять замену на умолчание и ломать сшивку).
- `read_number`: `cfg` не словарь или ключа `rule.key` нет → `rule.default` МОЛЧА (как сейчас); ключ есть (в том числе со значением `None`) →
  `check_number(cfg[rule.key], rule, scope=scope, mode=check_mode(cfg.get("config_check")), warn=warn)`.
- `check_mode(raw)`: `"off"` → `"off"`; всё остальное (нет ключа, `"warn"`, мусор) → `"warn"`. Мусор в режиме — не ошибка и не предупреждение.
- Помощник ничего не логирует сам и не импортирует logger_module: писатель приходит параметром `warn`.

### 2. `observability_wiring.py` (`multiprocess_framework/modules/process_module/managers/`)

- Правило-константа: `_PURGE_INTERVAL_RULE = NumberRule("purge_interval_sec", DEFAULT_PURGE_INTERVAL_SEC, lo=0.0, hi=MAX_PURGE_INTERVAL_SEC)`.
- `_sane_interval(raw, *, mode="warn")` (стр. ~1571) → делегирует `check_number(raw, _PURGE_INTERVAL_RULE, scope="documents", mode=mode, warn=_unwired_log.warning)`.
  Возвращаемые значения и условия отсева прежние (годное: `int`/`float` не `bool`, конечное, `0 < v <= 604800`; иначе 3600.0).
- `_purge_interval(config)` (стр. ~1589) → `read_number(config, _PURGE_INTERVAL_RULE, scope="documents", warn=_unwired_log.warning)`.
- Два внутренних вызова `_sane_interval` — в `sweep_process_documents` (~1618) и `_sweeper_loop` (~1678) — получают значение из
  `getattr(svc, _PURGE_INTERVAL_ATTR, None)`, которое сшивка (~1558) уже проверила: они зовут `_sane_interval(..., mode="off")`. Иначе
  отсутствующий атрибут (`None`) даёт ложное предупреждение о браке, которого в конфиге нет, а отравленный атрибут — две строки за проход.
- Писатель `_unwired_log.warning` читается атрибутом В МОМЕНТ вызова (в теле функции), а не кладётся в модульную константу или аргумент по умолчанию:
  иначе подмена `monkeypatch.setattr(ow, "_unwired_log", stub)` (W6) не сработает.
- Писатель — `_unwired_log.warning` (модульный `FallbackLogger`, ~1173), НЕ `_process_warn`: у `_purge_interval` нет `svc`, а `_process_warn`
  покраснил бы `test_interval_is_sanitised_before_purge_periodic` (`svc.warnings == []`). Новых логгеров не заводить (`test_std_logger_guard`).

### 3. `Services/documents/wiring.py`

- Правило: `_SYNC_WAIT_RULE = NumberRule("sync_busy_timeout_sec", DEFAULT_SYNC_BUSY_TIMEOUT_SEC, lo=0.0, hi=_SYNC_WAIT_MAX_SEC)` — на уровне модуля НИЖЕ
  `_SYNC_WAIT_MAX_SEC` и после импорта `DEFAULT_SYNC_BUSY_TIMEOUT_SEC` (порядок несущий). Писатель `_logger.warning` читается в момент вызова, не константой.
- `"config_check"` ДОБАВИТЬ в `_JOURNAL_KEYS` (стр. ~55) и поправить докстринг «прочие ключи не читаются»: `make_journal_storage` отфильтровывает конфиг по
  `_JOURNAL_KEYS` до `_open_store` → `_sync_wait`, и без этого режим `off` до `_sync_wait` не доходит (а `make_document_sink` конфиг не фильтрует — расхождение двух фабрик).
- `_sync_wait` складывает `min(_sync_wait(cfg), busy_timeout)` в `_open_store`: запись говорит «взято <умолчание правила>», действующее значение может быть меньше
  (срез по `busy_timeout_sec`) — принято, срез остаётся молчаливым.
- `_sync_wait(cfg)` (стр. ~195) → `read_number(cfg, _SYNC_WAIT_RULE, scope="documents", warn=_logger.warning)`. Значения и отсев прежние
  (годное `0 < v <= 60`, ключа нет — умолчание молча); текст записи теперь с причиной: `documents: sync_busy_timeout_sec негоден — <причина>; взято <default>`.
  Единственный существующий тест, который закрепляет старый текст (`Services/documents/tests/test_sync_wait.py`, строка `_BAD_LINE`), правит
  исполнитель и называет его в отчёте.
- `busy_timeout_sec` и `retention_sec` в этой задаче НЕ переводить: сегодня `float("3.0")` для них работает, строгая проверка отвергла бы
  числовую строку и сломала рабочие конфиги (решение владельца о приёме числовых строк не принято).

### 4. Ключ режима

`config_check` читается из ТОГО СЛОВАРЯ, в котором лежит проверяемый ключ, — по одному режиму на словарь:
- `purge_interval_sec` — верхний `observability.documents.config` (читает `wire_document_sink`, ~1558);
- `sync_busy_timeout_sec` — `storages.<имя>.config` новой формы журнала (см. `Services/documents/tests/test_sync_wait.py::_sql_config`); верхний `config_check` до хранилища не доходит.
Проверено ревью: `ObservabilityDocumentsConfig.config` — `Dict[str, Any]` «as-is» (так задумано правилом слоёв 9: фреймворк не знает ключей фабрики),
`config_check` не в `_L1_ONLY` и не в `_DERIVED` (`policy.py:39-52`), паритет «старт ↔ смена» и К5 не затронуты. Следствие: рецепт (L2) может переопределить
`config_check` (ключ не «только L1») — принято для диагностического режима, решение о «только L1» не принималось. Отсутствие ключа = `warn`.
Общий принцип (решение владельца): любые новые проверки значений ключей конфига — через `data_schema_module` (этот помощник и `FieldMeta`), точечных
`isinstance`/`isfinite` в обёртках не писать; где у ключа есть поле схемы — границы объявлять в `FieldMeta(min=, max=)`, помощник читает их через `NumberRule.from_field`.

## FILES (complete list)

Developer (GREEN), код:
1. `multiprocess_framework/modules/data_schema_module/core/number_rule.py` — новый, раздел 1.
2. `multiprocess_framework/modules/data_schema_module/__init__.py` — экспорт `NumberRule`, `check_number`, `read_number`, `check_mode`.
3. `multiprocess_framework/modules/process_module/managers/observability_wiring.py` — раздел 2 (и только он).
4. `Services/documents/wiring.py` — раздел 3.
5. `Services/documents/tests/test_sync_wait.py` — `test_sync_wait_key_values` ждёт ОДНУ строку `_BAD_LINE` для восьми значений; заменить ожидание на таблицу
   «значение → причина»: `0`, `-1` → `не больше 0`; `"x"` → `строка, нужно число`; `True` → `bool, нужно число`; `nan`, `inf` → `не конечное число`;
   `None` → `тип NoneType, нужно число`; `61` → `больше 60`. Это правит исполнитель (не слепой тестер).

Tester (RED, слепой) пишет новые файлы тестов: `multiprocess_framework/modules/data_schema_module/tests/test_number_rule.py`,
`multiprocess_framework/modules/process_module/tests/test_purge_interval_warning.py`, `Services/documents/tests/test_sync_wait_rule.py`.

Docs (после GREEN, отдельный агент): `data_schema_module/README.md`, `STATUS.md`, `DECISIONS.md` (локальный ADR: правило, режим, граница «писатель — параметр»);
`process_module/DECISIONS.md` (~стр. 4754: п. «иначе 3600» + «и строка лога») и `process_module/STATUS.md` (~стр. 11).

## Acceptance criteria (для слепого тестера)

Перехват предупреждения: в тесте обёртки — `caplog`, логгер `ow.__name__` (не литерал), фильтр `r.name == ow.__name__ and r.levelno ==
logging.WARNING`, читать `r.getMessage()`; файлы остаются в своих каталогах `tests/` (автоиспользуемая `modules/conftest.py` сбрасывает синглтон
LoggerManager, иначе `caplog` пуст). Резерв — подмена писателя: `monkeypatch.setattr(ow, "_unwired_log", stub)` (образец —
`Services/journal/tests/test_journal_hazards.py:305`). Тесты помощника `check_number`/`read_number` проверяют вызовы собственного `warn`-списка,
без caplog.

**Помощник (`check_number`, `rule = NumberRule("k", 3600.0, lo=0.0, hi=604800.0)`, `scope="documents"`):**
- H1. `True`, `False` → `3600.0`, один вызов `warn`, текст содержит `documents: k негоден — bool, нужно число; взято 3600.0`.
- H2. `"60"`, `"abc"` → `3600.0`, один вызов, причина `строка, нужно число`.
- H3. `None` → причина `тип NoneType, нужно число`; `[1]` → `тип list, нужно число`.
- H4. `float("nan")`, `float("inf")`, `float("-inf")`, `10**400` → `3600.0`, один вызов, причина `не конечное число` (`-inf` — конечность проверяется раньше нижней границы).
- H5. `-1.0`, `0`, `0.0`, `-0.0` → `3600.0`, одна причина `не больше 0`.
- H6. `604800.5`, `1e10` → `3600.0`, причина `больше 604800`.
- H7. Годные `60`, `60.0`, `3600`, `1`, `604800`, `0.001` → то же число как `float`, `warn` не вызван.
- H8. Значение не попадает в текст: для `"секрет-60"` И для `["секрет-60"]` `warn` вызван РОВНО один раз, и его текст не содержит `секрет-60`
  (для списка — `тип list`). (Проверка «не содержит» без проверки «вызван один раз» — пустое утверждение.)
- H9. `mode="off"` и `warn=None` на каждом негодном входе H1–H6 → тот же возврат `3600.0`, `warn` не вызван, исключения нет.
- H10. `warn`, бросающий `RuntimeError`, не меняет результат: `check_number("60", rule, scope=..., warn=boom)` → `3600.0`, исключение не выходит.
- H11. Правило без `lo`/`hi`: `NumberRule("k", 5.0)`: `-7` → `-7.0`, `1e12` → `1e12`, `"x"` → `5.0` + одна запись.
- H12. `read_number`: `{}`, `None`, `"не словарь"` → умолчание, `warn` не вызван; `{"k": None}`, `{"k": "60"}` → умолчание + одна запись; `{"k": 120}` → `120.0`, тихо.
- H13. `check_mode`: `"off"` → `"off"`; `"warn"`, `None`, `"OFF"`, `"мусор"`, `5` → `"warn"`. `read_number({"k": "60", "config_check": "off"}, ...)` → умолчание, `warn` не вызван; `{"k": "60", "config_check": "мусор"}` → умолчание + одна запись.

**Обёртка process_module (`ow._sane_interval`, `ow._purge_interval`, перехват WARNING логгера `ow.__name__`):**
- W1. `ow._sane_interval("60")` → `3600.0` и ровно одна запись WARNING `documents: purge_interval_sec негоден — строка, нужно число; взято 3600.0`.
- W2. Каждое из `True`, `False`, `nan`, `inf`, `-inf`, `-1.0`, `0`, `0.0`, `604800.5`, `10**400`, `None`, `[1]`, `"abc"` → `3600.0` и ровно одна запись со своей причиной (таблица H1–H6).
- W3. Годные `60`, `60.0`, `3600`, `1`, `604800`, `0.001` → то же число как `float`, записей нет.
- W4. `ow._purge_interval({})`, `(None)`, `("x")` → `3600.0`, записей нет; `{"purge_interval_sec": "60"}` и `{"purge_interval_sec": None}` → `3600.0` и одна запись;
  `{"purge_interval_sec": 120}` → `120.0`, записей нет; `{"purge_interval_sec": "60", "config_check": "off"}` → `3600.0`, записей нет.
- W5. `ow._sane_interval("60", mode="off")` → `3600.0`, записей нет (так звать внутренним вызовам).
- W6. Писатель, бросающий `RuntimeError` (`monkeypatch` на `ow._unwired_log` с `warning`, который бросает): `ow._sane_interval("60")` → `3600.0`, исключение не выходит.
- W7. Существующие `test_interval_is_sanitised_before_purge_periodic` и `test_zero_and_garbage_interval_fall_back_to_the_default` остаются зелёными
  (проверяет исполнитель прогоном, не тестер).

**Обёртка `Services/documents` (`_sync_wait`; логгер `Services.documents.wiring`):**
Перехват для файла в `Services/documents/tests/`: `modules/conftest.py` сюда НЕ действует (нет `Services/conftest.py` и каталожного conftest), живой `LoggerManager`
от соседнего теста оставил бы `caplog` пустым. Поэтому: либо в начале теста `assert LoggerManager._instance is None` (иначе тест падает громко, а не пустует) и `caplog`,
либо подмена `monkeypatch.setattr(Services.documents.wiring, "_logger", stub)`, где `stub.warning(msg, *args)` копит тексты.
- D1. `_sync_wait({})` → умолчание, записей нет; `{"sync_busy_timeout_sec": "x"}`, `True`, `nan`, `0`, `-1`, `61`, `None`, `10**400` → умолчание и ровно одна запись WARNING
  `documents: sync_busy_timeout_sec негоден — <причина>; взято <умолчание>` с причинами `строка` / `bool` / `не конечное` / `не больше 0` / `не больше 0` / `больше 60` / `тип NoneType` / `не конечное`;
  годные `0.5`, `60` → то же число, тихо; `{"sync_busy_timeout_sec": "x", "config_check": "off"}` → умолчание, записей нет.
- D2. Боевой путь: `make_journal_storage({"db_path": <путь>, "sync_busy_timeout_sec": "x", "config_check": "off"})` → хранилище открыто с умолчанием, записей нет
  (ключ `config_check` не вырезан `_JOURNAL_KEYS`); тот же вызов с `"config_check": "warn"` и без ключа → ровно одна запись.
- D3. Страж среза: `sync_busy_timeout_sec=5.0, busy_timeout_sec=3.0` → действующее значение `3.0`, записей нет (срез остаётся молчаливым).

**Мост к схеме (`NumberRule.from_field`):**
- H14. `meta = FieldMeta("x", min=0, max=60)`; `NumberRule.from_field("k", 2.0, meta)` → `check_number(0, ...)` годно (`0.0`, включительная нижняя граница, записи нет),
  `check_number(-1, ...)` → `2.0` + одна запись `меньше 0`, `check_number(61, ...)` → `2.0` + `больше 60`; с `lo_exclusive=True`: `check_number(0, ...)` → `2.0` + `не больше 0`;
  `FieldMeta("x")` без границ → любое конечное число годно, `"x"` → умолчание + запись.

## Out of scope (записать в отчёт как список следующих проходов, не делать)

- Срез «больше недели» до 604800 (сейчас → 3600): решение владельца не принято. Ключ `purge_interval_sec` «только L1» (`policy.py`).
- Прочие ключи, молча принимающие брак: `busy_timeout_sec`, `retention_sec` (`Services/documents/wiring.py:124,97`), `_number` истории
  (`observability_wiring.py:~1923`, `nan`/`inf`/`bool` проходят), `queue_capacity` (`True`/`"64"` проходят), `max_rows_per_journal` (`memory_storage.py:355`).
  Чтобы их подключить, нужно решение о числовых строках (`"3.0"` сегодня работает). Ключи с намеренным «без срока» (`_policy_limits`, `_limits`) не трогать.
- `purge_interval_sec` в `history` (свой `_number`, умолчание 300) — другой ключ, не трогать.
- `contract/retention.md`, `plan.md`; утечка потока уборки при провале `initialize`.
- Старая форма журнала: верхний `sync_busy_timeout_sec` не переносится в хранилище (`_SQL_KEYS`) — существующий пробел, не задача JIW.
- Ключ `config_check` «только L1» (рецепт может его переопределить) — решение не принято.
- Повтор строки на каждую повторную сшивку (`wire_document_sink` на boot и после горячей смены рецепта): принято как есть.

## Test radius / merge row

Исполнитель обязан прогнать: `data_schema_module/tests`, `process_module/tests/test_document_sweeper_hazards.py`, `test_document_sweeper_thread.py`,
`test_observability_documents_hazards.py`, `Services/documents/tests`, `Services/journal/tests/test_journal_hazards.py`,
`logger_module/tests/test_std_logger_guard.py`, `validate.py`. Перед `main`: любой не-md файл в `multiprocess_framework/` → полный набор
фреймворка (`heavy`, окно) + `Services/journal`, `Services/documents`, `Plugins/io/otel_export/tests`, `multiprocess_prototype/backend/tests`.
