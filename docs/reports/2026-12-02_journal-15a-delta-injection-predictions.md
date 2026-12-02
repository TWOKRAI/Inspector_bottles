# 1.5a — предсказания дельта-инъекций (правки круга 1 и круга 2 ревью)

Дерево прогона: `journal-t15a-inj` на `864151b67`. Прогон — правка файла с `.orig`-копией, весь `Services/journal/tests`
(medium) на инъекцию. Предсказания записаны ДО прогона. Оговорка: ревьюер круга 2 уже прогонял часть этих поломок
подменой в процессе, поэтому предсказания по D2–D8 — не слепые; слепая здесь только D1 (A10 после правки теста).

| # | Гарантия | Поломка | Ожидаемые красные (только они) |
|---|---|---|---|
| D1 | проверка «первый ли» под `_stats_lock` (повтор A10 на исправленном тесте) | вынести проверку наличия имени в `_ignored_routes` из-под `_stats_lock` | `test_protected_policy_hazards.py::test_ignored_route_warns_once_when_two_threads_race` (детерминированно, 10 из 10) |
| D2 | имена журналов приводятся к `str` один раз | `_str_names` → тождественная функция | `test_non_str_journal_name_is_still_guarded[123]` (2 варианта), `test_int_and_str_name_collision…` |
| D3 | `limit_rank` не бросает на огромных числах | вернуть `isfinite`-сравнение (OverflowError на `int` 10**400) | `test_huge_limits_never_raise` (2), `test_huge_l1_cap_and_lower_recipe` |
| D4 | `None` в лимитах журнала — самый широкий | `journal.limit_rank`: `None` → 0 | `test_journal_limits_none_is_widest` (2) |
| D5 | то же в политике | `policy.limit_rank`: `None` → 0 | `test_recipe_cannot_weaken_protected_passport` |
| D6 | `FLOOR_FIELDS` — все 10 полей | убрать по одному поле: `storage`, `delivery`, `queue`, `retry`, `collapse_sec`, `cap_rows`, `retention_sec`, `enabled`, `exclude_ops`, `collapse_events` (10 прогонов) | в каждом — `test_journal_returns_every_floor_field_with_process_row`; для `cap_rows` ещё `test_journal_limits_none_is_widest[0]`; для `retention_sec` 3 красных; `enabled` 2; `exclude_ops`/`collapse_events` по 3 |
| D7 | `protected` сверяется | очистить `protected` в сверке с полом | `test_junk_floor_does_not_break_factory`, `test_journal_returns_every_floor_field_with_process_row` |
| D8 | `_keep` один (`limit_rank` единственная) | не прогон: `git grep "_keep" Services/journal` пусто | (проверка поиском) |

Красный вне списка — находка. Выживший — находка. Для D6 число красных точное, если полей из списка больше одного в
одном тесте — сверяться по именам, не по числу.
