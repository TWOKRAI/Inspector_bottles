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
    lo: Optional[float] = None    # нижняя граница; значение должно быть СТРОГО больше lo
    hi: Optional[float] = None    # верхняя граница; значение не больше hi (включительно)

def check_number(raw: Any, rule: NumberRule, *, scope: str, mode: str = "warn",
                 warn: Optional[Callable[[str], None]] = None) -> float: ...
def read_number(cfg: Any, rule: NumberRule, *, scope: str,
                warn: Optional[Callable[[str], None]] = None) -> float: ...
def check_mode(raw: Any) -> str: ...   # "warn" | "off"
```

- `check_number`: годное → `float(raw)`; негодное → `rule.default`. Годное: `int` или `float` (но не `bool`), конечное, `> lo` (если `lo` задан),
  `<= hi` (если `hi` задан). Порядок проверок и причина (литералы, ровно одна на вызов):
  1. `bool` → `bool, нужно число`
  2. `str` → `строка, нужно число`
  3. не `int`/`float` (в том числе `None`, `list`) → `тип <type(raw).__name__>, нужно число`
  4. `int` не приводится к `float` (`OverflowError`), `nan`, `±inf` → `не конечное число`
  5. `lo is not None and value <= lo` → `не больше <lo:g>` (для `lo=0`: `не больше 0`)
  6. `hi is not None and value > hi` → `больше <hi:g>` (для `hi=604800`: `больше 604800`)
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
- Писатель — `_unwired_log.warning` (модульный `FallbackLogger`, ~1173), НЕ `_process_warn`: у `_purge_interval` нет `svc`, а `_process_warn`
  покраснил бы `test_interval_is_sanitised_before_purge_periodic` (`svc.warnings == []`). Новых логгеров не заводить (`test_std_logger_guard`).

### 3. `Services/documents/wiring.py`

- Правило: `_SYNC_WAIT_RULE = NumberRule("sync_busy_timeout_sec", DEFAULT_SYNC_BUSY_TIMEOUT_SEC, lo=0.0, hi=_SYNC_WAIT_MAX_SEC)`.
- `_sync_wait(cfg)` (стр. ~195) → `read_number(cfg, _SYNC_WAIT_RULE, scope="documents", warn=_logger.warning)`. Значения и отсев прежние
  (годное `0 < v <= 60`, ключа нет — умолчание молча); текст записи теперь с причиной: `documents: sync_busy_timeout_sec негоден — <причина>; взято <default>`.
  Единственный существующий тест, который закрепляет старый текст (`Services/documents/tests/test_sync_wait.py`, строка `_BAD_LINE`), правит
  исполнитель и называет его в отчёте.
- `busy_timeout_sec` и `retention_sec` в этой задаче НЕ переводить: сегодня `float("3.0")` для них работает, строгая проверка отвергла бы
  числовую строку и сломала рабочие конфиги (решение владельца о приёме числовых строк не принято).

### 4. Ключ режима

`config_check` читается из того же словаря, что и проверяемые ключи (`observability.documents.config`). Исполнитель убеждается, что словарь
принимает этот ключ (схема/L1/`undeclared`), и если нет — называет это в отчёте, а не расширяет схему молча. Отсутствие ключа = `warn`.

## FILES (complete list)

Developer (GREEN), код:
1. `multiprocess_framework/modules/data_schema_module/core/number_rule.py` — новый, раздел 1.
2. `multiprocess_framework/modules/data_schema_module/__init__.py` — экспорт `NumberRule`, `check_number`, `read_number`, `check_mode`.
3. `multiprocess_framework/modules/process_module/managers/observability_wiring.py` — раздел 2 (и только он).
4. `Services/documents/wiring.py` — раздел 3.
5. `Services/documents/tests/test_sync_wait.py` — правка строки `_BAD_LINE` под новый текст (если красен).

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

**Обёртка `Services/documents` (`_sync_wait`):**
- D1. `_sync_wait({})` → умолчание, записей нет; `{"sync_busy_timeout_sec": "x"}`, `True`, `nan`, `0`, `-1`, `61`, `None` → умолчание и ровно одна запись WARNING
  `documents: sync_busy_timeout_sec негоден — <причина>; взято <умолчание>` с причинами `строка` / `bool` / `не конечное` / `не больше 0` / `не больше 0` / `больше 60` / `тип NoneType`;
  годные `0.5`, `60` → то же число, тихо; `{"sync_busy_timeout_sec": "x", "config_check": "off"}` → умолчание, записей нет.

## Out of scope (записать в отчёт как список следующих проходов, не делать)

- Срез «больше недели» до 604800 (сейчас → 3600): решение владельца не принято. Ключ `purge_interval_sec` «только L1» (`policy.py`).
- Прочие ключи, молча принимающие брак: `busy_timeout_sec`, `retention_sec` (`Services/documents/wiring.py:124,97`), `_number` истории
  (`observability_wiring.py:~1923`, `nan`/`inf`/`bool` проходят), `queue_capacity` (`True`/`"64"` проходят), `max_rows_per_journal` (`memory_storage.py:355`).
  Чтобы их подключить, нужно решение о числовых строках (`"3.0"` сегодня работает). Ключи с намеренным «без срока» (`_policy_limits`, `_limits`) не трогать.
- `purge_interval_sec` в `history` (свой `_number`, умолчание 300) — другой ключ, не трогать.
- `contract/retention.md`, `plan.md`; утечка потока уборки при провале `initialize`.
- Повтор строки на каждую повторную сшивку (`wire_document_sink` на boot и после горячей смены рецепта): принято как есть.

## Test radius / merge row

Исполнитель обязан прогнать: `data_schema_module/tests`, `process_module/tests/test_document_sweeper_hazards.py`, `test_document_sweeper_thread.py`,
`test_observability_documents_hazards.py`, `Services/documents/tests`, `Services/journal/tests/test_journal_hazards.py`,
`logger_module/tests/test_std_logger_guard.py`, `validate.py`. Перед `main`: любой не-md файл в `multiprocess_framework/` → полный набор
фреймворка (`heavy`, окно) + `Services/journal`, `Services/documents`, `Plugins/io/otel_export/tests`, `multiprocess_prototype/backend/tests`.
