# Предсказания: добор стенда 2.6/2.8 и инъекции 5.3 (2026-12-08)

Записано лидом ДО прогонов.

## Стенд (симулятор, только 127.0.0.1)

Шаг 1 — `inspection_full.yaml` (без окна) в новом cwd; шаг 2 — `letter_robot_sim` с окном в ТОМ ЖЕ cwd и данных.

| id | Действие | Ожидание |
|---|---|---|
| V1 | шаг 1: `journal.read verdict` | >= 1 запись, `summary` вида `отбраковка #N: дефектов M` |
| V2 | шаг 2: раздел «Вердикты», «Обновить» | видимая строка с той же сводкой; колонки `Время, Событие, Объект, Сводка`; «Событие» и «Объект» пустые |
| N1 | «Неизвестные команды» до генерации (записей < 100) | «Дальше» выключена |
| N2 | 150 команд `stand_page_001`…`150` процессу `devices` | `journal.read command_unknown` limit 100 → 100 записей, `has_more` true; всего T >= 150 |
| N3 | «Обновить» | в таблице 100 строк, «Дальше» включена |
| N4 | «Дальше» | в таблице T − 100 строк, «Дальше» выключена, общих строк со страницей 1 нет, вместе — все 150 имён |

Оговорка заранее: «Дальше» проверяется на «Неизвестных командах», а не на «Команды приборов» — панель общая.

## Инъекции 5.3 (`Services/auth/journal_audit.py`, оба файла `test_journal_audit*.py`, без `-k`)

| id | Поломка | Ожидаемые красные |
|---|---|---|
| I1 | `_strip_secrets` ничего не убирает | `secrets_stripped_from_before_after`, `secrets_stripped_forms`, `nested_secret_stripped`, `prefixed_secret_keys_stripped` |
| I2 | нет рекурсии (значение берётся как есть) | `nested_secret_stripped` (возможно часть `secrets_stripped_forms`) |
| I3 | неразобранная строка не заменяется на `<redacted>` | `secrets_stripped_forms`, `unicode_escaped_secret_key_in_truncated_string`, `..._under_deep_nesting` |
| I4 | нет раскодирования `\uXXXX` | `unicode_escaped_secret_key_in_truncated_string`, `..._under_deep_nesting` |
| I5 | `_cut_to_cap` не режет | `oversized_before_after_keep_other_keys` |
| I6 | `_clip_identity` не режет | `long_identity_fields_clipped` |
| I7 | `record == 0` не считается | `dropped_counts_record_returning_zero`, `..._on_closed_real_journal` |
| I8 | исключение `record` пробрасывается | `writer_never_raises`, `..._with_default_logger`, `dropped_counts_failed_record`, `..._default_logger`, `broken_logger_does_not_raise` |
| I9 | предупреждение на каждый сбой | `dropped_counts_failed_record`, `one_warning_under_threads` |
| I10 | замок заменён на `nullcontext` | `dropped_updates_are_serialized_by_lock` |
| I11 | наивный `ts` не помечается UTC | `naive_ts_is_utc`, `naive_ts_is_utc_regardless_of_local_timezone` |
| I12 | нет `try` вокруг `logger.warning` | `broken_logger_does_not_raise` |
| I13 | добавлен метод `clear_audit` | `no_clear_audit_method` |
