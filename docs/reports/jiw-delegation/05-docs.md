# Шаг 4 (документы). README / STATUS / DECISIONS двух модулей, sync + validate

## STATUS: DONE

Дерево: ветка `fix/journal-purge-interval-warn`, база — HEAD `424bf76e3` (шаг 3).

## Что правлено

- `multiprocess_framework/modules/data_schema_module/DECISIONS.md` — новый **ADR-DS-012**
  «Общий читатель ключа конфига (`core/validators.py`): `read_field` / `check_field` / `read_config_key».
  Названы: судья — один вызов `model_validate({key: raw}, by_name=True)`; таблица причин и запасной текст;
  принятые дельты (numpy-числа и `np.True_` -> `1.0` — решение ведущего; `by_name=True` действует и на
  вложенные модели — было `(In(x=1), None)`, стало `(In(x=7), None)`, таких схем в репозитории нет);
  переходные части (`_sane_interval`, `run_config_value` — тонкие обёртки с прежними сигнатурами;
  `config_check` — не поле схемы); остаток на T2–T5 (`sanitize` по слою; двойной разборщик истории;
  `purge_interval_sec <= 0` у истории; пульс дважды; `bool(fork_safe)`; `PluginConfig`; `FieldMeta`;
  расширение таблицы причин; пункты v3 — `busy_timeout_sec`, `retention_sec`, `_number` истории,
  `queue_capacity`, `max_rows_per_journal`).
- `multiprocess_framework/modules/data_schema_module/README.md` — «Решение 6: Общий читатель ключа
  конфига (JIW v4, ADR-DS-012)» в разделе «Архитектурные решения», с примером вызовов и ссылкой на T2–T5.
- `multiprocess_framework/modules/data_schema_module/STATUS.md` — пункт «6. Общий читатель ключа
  конфига» в разделе «Ключевые архитектурные решения» (экспорты фасада, потребители, переходные обёртки).
- `multiprocess_framework/modules/process_module/DECISIONS.md` — дополнение к ADR-PM-069 п. 5
  (было ~стр. 4754): суд `purge_interval_sec` перенесён на общего читателя, `_sane_interval` и
  `_sane_interval_from_config` — обёртки без своего суда; дельты; внутренние вызовы с `mode="off"`.
- `multiprocess_framework/modules/process_module/STATUS.md` — новая датированная запись наверху
  списка (было ~стр. 11): переход на читателя, правила те же, тесты, ссылка на `04-matrix.md`.
- `multiprocess_framework/DECISIONS.md` — пересобран `scripts.sync` (агрегат; включает ADR-DS-012).

## Проверки после правки DECISIONS.md

Команды (целиком):

```
ROOT="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/jiw"
PY="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe"
cd "$ROOT" && PYTHONIOENCODING=utf-8 "$PY" -m scripts.sync
cd "$ROOT" && PYTHONIOENCODING=utf-8 "$PY" scripts/validate.py
```

Результат sync: записан `multiprocess_framework/DECISIONS.md` (модуль «adr_modules»).
Хвост validate.py:

```
  Ошибок нет!
  Предупреждений нет!
```

## Что истолковал сам

- Форму «где описан интервал уборки» понял как ADR-PM-069 п. 5 (`DECISIONS.md`) и верхнюю
  датированную запись (`STATUS.md`) модуля `process_module`: правки внёс туда дополнением,
  а не новым ADR — решение об интервале уже принято там, меняется только его реализация.
- Новый ADR завёл только в `data_schema_module` (читатель живёт в нём); в `process_module`
  изменение — следствие, поэтому дополнение к существующему пункту.
- Перечень T2–T5 собран из спеки (`Out of scope v4`, серия T2+, и пункты v3) и заметки
  check-02 про расширение таблицы причин.

## Что осталось открытым

- Находка М14 (свойство на точках вызова не охраняется): форма фиксации — ждёт ответа
  владельца в `check-04.md` (вопрос 2 в `03-predictions.md`).

## Вопросы проверяющему

Новых нет.

## Поправка 2026-12-03 (check-04, блок Б, п. 1)

В разделе «Что правлено» и в документах `process_module` функция чтения словаря фабрики была названа
`_sane_interval_from_config` — такого имени в коде нет (`git grep -n "_sane_interval_from_config" -- "*.py"`
даёт 0 вхождений). Настоящее имя — `_purge_interval`
(`multiprocess_framework/modules/process_module/managers/observability_wiring.py:1602`). Строки с неверным
именем исправлены в `process_module/DECISIONS.md` (дополнение к ADR-PM-069 п. 5) и
`process_module/STATUS.md` (запись от 2026-12-02); текст выше оставлен как протокол ошибки.
