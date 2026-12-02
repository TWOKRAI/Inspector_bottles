# Task JIW — предупреждение в логе на негодный `purge_interval_sec`

**Level:** Middle (Sonnet). **Assignee:** developer (исполнитель 1.5i). **Решение владельца 2026-12-02:** строгую проверку
оставить, но при отклонённом значении писать предупреждение (не принимать числовые строки молча).
**Ветка:** `fix/journal-purge-interval-warn` (от `main` 0584ddc32). **Refs:** `plans/2026-11-27_journal-unified-service/plan.md`.

## Goal

Негодный `purge_interval_sec` из конфига фабрики стока документов больше не заменяется на 3600 молча: в лог идёт одна строка WARNING
с причиной. Годное значение и отсутствие ключа предупреждения не дают. Поведение выбора числа не меняется.

## DESIGN (решено лидом)

Файл `multiprocess_framework/modules/process_module/managers/observability_wiring.py`:

1. `_sane_interval(raw)` (строки ~1571–1585): на каждом из существующих путей, где возвращается `DEFAULT_PURGE_INTERVAL_SEC`
   (строка / не `int`/`float`, `bool`, `OverflowError`, не конечное, `<= 0`, `> MAX_PURGE_INTERVAL_SEC`), перед возвратом вызвать
   `_unwired_log.warning(...)` (модульный `FallbackLogger`, определён в строке ~1173; новых логгеров не заводить — `test_std_logger_guard`).
   Возвращаемое значение и условия отсева НЕ менять.
2. Текст: `documents: purge_interval_sec негоден — <причина>; взято %s` с подстановкой `DEFAULT_PURGE_INTERVAL_SEC` (как у
   `Services/documents/wiring.py::_sync_wait`, строка ~211). Причины — литералы, ровно одна на вызов:
   - `строка, нужно число` — для `str` (в том числе `"60"`);
   - `bool, нужно число`;
   - `тип <имя типа>, нужно число` — прочие нечисловые типы (в том числе `None`);
   - `не конечное число` — `nan`, `inf`, `OverflowError` при приведении `int`;
   - `не больше нуля` — `0` и отрицательные;
   - `больше недели` — `> MAX_PURGE_INTERVAL_SEC` (604800).
   Значение в строку НЕ подставлять (только причина и тип): конфиг может нести что угодно.
3. `_purge_interval(config)` (строка ~1589): ключа `purge_interval_sec` нет в словаре (или `config` не словарь) → умолчание
   МОЛЧА (как сейчас); ключ есть → `_sane_interval(<значение>)`, в том числе `None` (это брак — предупреждение). Сейчас
   `config.get(...)` не отличает «нет ключа» от `None` — отличить.
4. Не менять: `DEFAULT_PURGE_INTERVAL_SEC`, `MAX_PURGE_INTERVAL_SEC`, место вызова (строка ~1558), `_L1_ONLY` в `policy.py`,
   потолок «больше недели → 3600» (решение владельца о срезе до недели не принято — оставить 3600).

## FILES (complete list)

1. `multiprocess_framework/modules/process_module/managers/observability_wiring.py` — только `_sane_interval` и `_purge_interval`.
2. Тесты — новый файл `multiprocess_framework/modules/process_module/tests/test_purge_interval_warning.py` (пишет слепой тестер).
   Существующие тесты, которые ждут МОЛЧАНИЯ на негодном значении (если такие есть), правит исполнитель, а не тестер — и называет их в отчёте.

## Acceptance criteria (для слепого тестера)

Предупреждение — это запись уровня WARNING в логгере модуля `observability_wiring` (способ перехвата смотреть по
`Services/documents/tests/test_sync_wait.py`, он проверяет такую же запись у `sync_busy_timeout_sec`).

- A1. `_sane_interval("60")` → `3600.0` и ровно одна запись WARNING, содержащая `purge_interval_sec` и `строка`.
- A2. Каждое из значений `True`, `False`, `float("nan")`, `float("inf")`, `-1.0`, `0`, `0.0`, `604800.5`, `None`, `[1]`, `"abc"` →
  `3600.0` и ровно одна запись WARNING с `purge_interval_sec` и своей причиной (`bool` / `не конечное` / `не больше нуля` /
  `больше недели` / `тип NoneType` / `тип list` / `строка`).
- A3. Годные `60`, `60.0`, `3600`, `1`, `604800`, `0.001` → то же число как `float`, ни одной записи WARNING.
- A4. `_purge_interval({})` и `_purge_interval(None)` и `_purge_interval("не словарь")` → `3600.0`, ни одной записи.
- A5. `_purge_interval({"purge_interval_sec": "60"})` → `3600.0` и одна запись WARNING; `{"purge_interval_sec": None}` → `3600.0` и одна запись;
  `{"purge_interval_sec": 120}` → `120.0`, ни одной записи.
- A6. В записи нет самого значения: для `"секрет-60"` текст предупреждения не содержит `секрет-60`.
- A7. Возвращаемые значения совпадают с прежними (регресс-таблица A2/A3 по числам).

## Out of scope

Срез «больше недели» до 604800; ключ `purge_interval_sec` «только L1» (`policy.py`); утечка потока уборки при провале `initialize`;
`contract/retention.md`; `plan.md`.

## Tests / merge row

Прогон по правилу «по диффу»: любой не-md файл в `multiprocess_framework/` → полный набор фреймворка (`heavy`, окно) +
`validate.py` + тесты затронутых пакетов.
