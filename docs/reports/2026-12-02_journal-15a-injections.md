# 1.5a — матрица инъекций: наблюдение против предсказаний (фаза 2)

Дерево: `.claude/worktrees/journal-t15a-inj` (detached, `a3d318e0a`, код как в `journal-t15a`). Предсказания:
`docs/reports/2026-12-02_journal-15a-injection-predictions.md`, коммит `a7698a06a` в `journal-t15a`, раздел «Решения лида до
прогона». Разрешение владельца на прогоны инъекций — 12-02.

## Среда и метод

- Python — основной `.venv`, `PYTHONPATH=<дерево -inj>`. Путь импорта, снятый до первого прогона:
  `multiprocess_framework.__file__` = `...\journal-t15a-inj\multiprocess_framework\__init__.py`,
  `Services.journal.__file__` = `...\journal-t15a-inj\Services\journal\__init__.py` (оба внутри дерева -inj).
- Все прогоны — через `machine_gate.sh` (`light` — сбор тестов, `medium` — `Services/journal/tests`), сессия
  `inspector-bottles-journal`. «NO WINDOW» (код 75) ни разу не получен: `machine.lock` в репозитории нет.
- Для каждой инъекции: байтовая копия `<файл>.orig` → замена точного текста (проверка: старый текст встречается ровно
  1 раз; файлы CRLF, правка с CRLF) → прогон ВСЕГО `Services/journal/tests` (722 теста, включает оба файла защиты) →
  возврат копией `.orig` обратно, удаление `.orig` → сверка байтов с исходным и `git -C <дерево> status --short`.
  `git checkout` / `restore` / `stash` не применялись. Драйвер — вне дерева (scratchpad, `inj15a/driver_15a.py`).
- После КАЖДОЙ из 20 инъекций: старый текст найден 1 раз, байты после возврата равны исходным, `git status --short`
  пуст. В конце прогона `git status --short` в дереве -inj пуст (до записи этого файла).

## Шаги 1-2: сбор и baseline

| Шаг | Команда | Наблюдение |
|---|---|---|
| 1. сбор | `pytest --collect-only -q Services/journal/tests/test_protected_policy.py Services/journal/tests/test_protected_policy_hazards.py` | `20 tests collected in 6.69s` — равно предсказанному 20 (10 + 10) |
| 2. baseline | `pytest Services/journal/tests -q --tb=short` (без правок) | `722 passed, 1 warning in 104.85s (0:01:44)`; содержит оба файла защиты |

## Наблюдение против предсказаний

«Всего красных» — по полному `Services/journal/tests` (722). `P` = `Services/journal/tests/test_protected_policy.py`,
`H` = `Services/journal/tests/test_protected_policy_hazards.py`, `PH` = `Services/journal/tests/test_policy_hazards.py`.
Итог: **СОВПАЛО** — названные красные есть, лишних нет; **НАЙДЕНО** — расхождение (см. «Находки»).

| # | Предсказано красным | Наблюдено красным | Всего | Итог |
|---|---|---|---|---|
| A1 | `P::test_recipe_cannot_weaken_protected_passport` | то же; плечо 2a (строки `lower` не выданы) | 1 | СОВПАЛО |
| A2 | `P::test_journal_clamps_protected_passport_without_resolve` | то же + `H::test_journal_passport_does_not_hold_caller_floor_list` + `H::test_junk_floor_does_not_break_factory` | 3 | НАЙДЕНО F2 (2 не названных красных) |
| A3 | `P::test_raise_allowed_and_survives_journal_build` | то же | 1 | СОВПАЛО |
| A4 | `P::test_recipe_cannot_replace_structure_or_move_storage` (плечо 5) | то же (плечо 5: «упало плеч: 1 (прошло 6)») + `PH::test_old_form_recipe_changes_only_retention` + `PH::test_old_form_recipe_explicit_passport_keeps_recipe_retention` + `PH::test_old_form_recipe_over_app_without_storages_is_whole` + `PH::test_old_form_recipe_over_app_without_main_storage` | 5 | НАЙДЕНО F3 (4 не названных красных) |
| A5 | `P::test_recipe_route_cannot_leave_protected_default` | то же | 1 | СОВПАЛО (плечо не снято, см. «Не проверено») |
| A6 | `P::test_recipe_cannot_move_unknown_or_replace_commands` (е, ж, з) | то же; упали плечи 12е, 12ж, 12з («упало плеч: 3 (прошло 4)») + `H::test_unknown_checked_after_default_gives_one_row` | 2 | НАЙДЕНО F4 (1 не названный красный) |
| A7 | `P::test_recipe_build_failure_falls_back_to_l1` (13д) | то же; упало одно плечо 13д (`passport_bad_values`: 0 вместо 1), «упало плеч: 1 (прошло 10)» | 1 | СОВПАЛО |
| A8 | `P::test_recipe_build_failure_falls_back_to_l1` (13в) + `H::test_rollback_closes_first_attempt_and_names_only_class` + `H::test_rollback_of_rollback_raises_and_closes_both_attempts` | все три; в `P::...falls_back_to_l1` упало только плечо 13в (закрытий 0 вместо 2) | 3 | СОВПАЛО |
| A9 | `P::test_recipe_route_cannot_leave_protected_tag` | то же + `H::test_ignored_route_warns_once_under_concurrent_refusals` | 2 | НАЙДЕНО F5 (1 не названный красный) |
| A10 | `H::test_ignored_route_warns_once_under_concurrent_refusals` (вероятностно) | **ничего**: полный прогон 722 passed; тест отдельно 10 прогонов: 0/10 красных | 0 | НАЙДЕНО F1 (инъекция выжила) |
| A11 | `H::test_unhashable_tag_with_protected_floor_counts_bad_target` | то же | 1 | СОВПАЛО |
| A12 | `H::test_commands_floor_false_means_do_not_write` | то же | 1 | СОВПАЛО |
| A13 | `H::test_unknown_checked_after_default_gives_one_row` | то же + `P::test_recipe_route_cannot_leave_protected_tag` | 2 | НАЙДЕНО F6 (1 не названный красный) |
| A14 | `H::test_junk_floor_does_not_break_factory` | то же | 1 | СОВПАЛО |
| A15 | `H::test_recipe_rows_and_same_factory_are_not_refusals` | то же | 1 | СОВПАЛО |
| A16 | `H::test_journal_passport_does_not_hold_caller_floor_list` | то же | 1 | СОВПАЛО |
| A17 | `P::test_recipe_build_failure_falls_back_to_l1` (плечо 13б), других красных нет | то же; упало только плечо 13б (закрытий до второй сборки 0 вместо 1), «упало плеч: 1 (прошло 10)»; других красных нет | 1 | СОВПАЛО |
| P1 | `P::test_rejected_value_never_printed` | то же | 1 | СОВПАЛО |
| P2 | `P::test_l1_only_keys_recipe_cannot_set` | то же | 1 | СОВПАЛО |
| P3 | «красный не обещан» (`H::test_resolve_is_pure_with_refusals`) | `H::test_resolve_is_pure_with_refusals` **зелёный**; красный — `PH::test_resolve_result_shares_no_objects_with_inputs` | 1 | НАЙДЕНО F7 |

Счёт: 20 инъекций; полное совпадение — 13 (A1, A3, A5, A7, A8, A11, A12, A14, A15, A16, A17, P1, P2); расхождения — 7
(A2, A4, A6, A9, A10, A13, P3). Названное красное осталось зелёным только в A10 (красного нет вовсе) и в P3 (красного не
обещали, красный — другой тест); во всех прочих 18 инъекциях каждое названное красное получено.

## Находки

- **F1 (A10, вероятностная): инъекция выжила, 0 из 11 красных.** Под правкой «проверка `first` вне `_stats_lock`, запись
  после неё» `test_ignored_route_warns_once_under_concurrent_refusals` не стал красным ни в полном прогоне (722 passed),
  ни в 10 отдельных прогонах (`green` ×10). Предсказание «вероятностная» верно в слабом смысле: красный не
  гарантирован; наблюдение хуже — не поймано ни разу. Гарантия «набор `ignored` под замком» в этой среде тестом не
  держится (гонка 8 потоков × 50 не попадает в окно между проверкой и записью). Правка теста — не моя (тест автора 1.5a),
  решает лид.
- **F2 (A2):** две не названные красные: `H::test_journal_passport_does_not_hold_caller_floor_list` и
  `H::test_junk_floor_does_not_break_factory`. Оба зависят от сверки паспорта с полом при сборке; без неё паспорт
  остаётся из конфига журнала. Объяснение — моё, не из источника; по логам арм я его не проверял.
- **F3 (A4):** четыре не названных красных в старом наборе `PH::test_old_form_recipe_*` (перевод старой формы поверх
  непустого L1). Подмена `_recipe_layer(...)` на сырой `recipe` ломает поправку 71, не только защиту: инъекция A4 бьёт
  по двум гарантиям сразу.
- **F4 (A6):** не названный красный `H::test_unknown_checked_after_default_gives_one_row`. Убрав ветку «новая защищённая
  цель» в `check`, `unknown` перестаёт давать строку `invalid`; тест ждёт ровно одну строку по `default`.
- **F5 (A9):** не названный красный `H::test_ignored_route_warns_once_under_concurrent_refusals`: без тела метода нет
  ни записи в набор, ни предупреждения, тест красный детерминированно. Значит тест гонки ловит отсутствие метода, но
  не гонку (связь с F1).
- **F6 (A13):** не названный красный `P::test_recipe_route_cannot_leave_protected_tag` при перестановке проверок
  `unknown` / `default`. Механизм не разобран: плечо этого теста не снято (см. «Не проверено»).
- **F7 (P3, предложение исполнителя фазы 1, лид подтвердил): `H::test_resolve_is_pure_with_refusals` не ловит мелкую
  копию.** Под правкой `copy.deepcopy(raw)` → `dict(raw)` в `_section` он остался зелёным; ту же гарантию держит
  прежний тест `PH::test_resolve_result_shares_no_objects_with_inputs`. Как писал источник: тест чистоты слаб при мелкой
  копии, но другой тест гарантию держит — код защищён, тест автора 1.5a в этой роли лишний или слабый.
- **F8 (среда, не код):** `scratchpad` общий с соседней сессией (1.5i): их `inj_driver.py` перезаписал мой одноимённый
  файл посреди работы. Мой драйвер переименован в `inj15a/driver_15a.py`; деревья и результаты не затронуты (первая
  пробная попытка A1 упала на запуске WSL-`bash` до pytest, `finally` вернул файл, `git status` пуст; результат A1
  в таблице — из `driver_15a.py`).

## Совпавшие названные красные по плечам (снято `--tb=short`, один тест)

| Инъекция | Тест | Упавшее плечо |
|---|---|---|
| A1 | `P::test_recipe_cannot_weaken_protected_passport` | 2a (ожидались 2 строки `lower`, пришло 0) |
| A4 | `P::test_recipe_cannot_replace_structure_or_move_storage` | 5 («упало плеч: 1 (прошло 6)») |
| A6 | `P::test_recipe_cannot_move_unknown_or_replace_commands` | 12е, 12ж, 12з («упало плеч: 3 (прошло 4)») |
| A7 | `P::test_recipe_build_failure_falls_back_to_l1` | только 13д |
| A8 | `P::test_recipe_build_failure_falls_back_to_l1` | только 13в |
| A17 | `P::test_recipe_build_failure_falls_back_to_l1` | только 13б |

Следствие: A8 и A17 («два закрытия проверяются порознь», решение лида) различаются тестом по плечам: 13в и 13б. Каждая
инъекция роняет только своё плечо.

## What I left open / unreliable

- Прогоны единичные (кроме A10): один зелёный/красный на инъекцию. Полные прогоны шли при разной нагрузке машины
  (64–185 с), результатов это не меняло, но воспроизводимость красных на повторе я проверил только для A10.
- Плечи (арм) названных красных сняты только для A1, A4, A6, A7, A8, A17. Для A2, A3, A5, A9, A11-A16, P1, P2 снят лишь
  факт красного теста, а не плечо: красный мог прийти не из того плеча, что в предсказании (например, A5 — плечо 12в;
  A13 — плечо теста `test_recipe_route_cannot_leave_protected_tag`).
- Причины не названных красных (F2-F6) — мои объяснения по тексту правок и тестов, прогонами не проверены (кроме самого
  факта красного).
- A10: 11 прогонов (1 в полном наборе + 10 отдельно) — не доказательство, что тест никогда не краснеет; под другой
  нагрузкой и числом потоков результат может отличаться. Реальное доказательство — прогон с усиленной гонкой
  (больше потоков / повторов) под инъекцией, которого не делал.
- Только по одной точке на гарантию: инъекции A5 (минимальный вариант, одна ветка `else`) и A11/A12 заменяют по одному
  выражению; другие способы сломать ту же гарантию не пробовались.
- Не проверено: ruff / sentrux / типы на инъецированных файлах (не нужны для красного теста); код на `a3d318e0a` не
  менялся, `git status` в дереве -inj после всех прогонов пуст.
- Этот файл не закоммичен (лид переносит сам); в дереве -inj он единственный не отслеживаемый файл.

## Дельта (правки круга 1 и 2 ревью): предсказано / получено

Дерево -inj на `864151b67` (detached). Предсказания: `journal-t15a/docs/reports/2026-12-02_journal-15a-delta-injection-predictions.md`
(коммит `59b71797d`), в этом разделе не правились. Метод тот же: `.orig`-копия, точный текст (1 совпадение), весь
`Services/journal/tests` одной командой `medium` на инъекцию, возврат копией, сверка байтов и `git status --short`. После
каждой инъекции байты равны исходным, `git status --short` — только этот отчёт (`??`). Драйвер —
`scratchpad/inj15a/driver_delta.py`. Всего тестов в прогоне 733 (1 + 732 у D1; сумма failed + passed у каждой
инъекции — 733). Отдельный baseline на `864151b67` я не гонял: 733 — по сумме, не по замеру.

`PH` = `Services/journal/tests/test_protected_policy_hazards.py`, `P` = `Services/journal/tests/test_protected_policy.py`.

| # | Предсказано (только они) | Получено | Итог |
|---|---|---|---|
| D1 | `PH::test_ignored_route_warns_once_when_two_threads_race`, 10 из 10 | тот же тест, **10 из 10 красных** в отдельных прогонах; в полном наборе `1 failed, 732 passed` — только он | СОВПАЛО |
| D2 | `PH::test_non_str_journal_name_is_still_guarded[123]` (2 варианта), `PH::test_int_and_str_name_collision…` | `PH::test_non_str_journal_name_is_still_guarded[123_0]`, `[123_1]`, `PH::test_int_and_str_name_collision_last_wins_like_sink`; `3 failed, 730 passed` | СОВПАЛО |
| D3 | `test_huge_limits_never_raise` (2), `test_huge_l1_cap_and_lower_recipe` | `PH::test_huge_limits_never_raise[…-retention_rows1]`, `[…-retention_rows2]`, `PH::test_huge_l1_cap_and_lower_recipe`; `3 failed, 730 passed` | СОВПАЛО |
| D4 + D5 | D4: `test_journal_limits_none_is_widest` (2); D5: `P::test_recipe_cannot_weaken_protected_passport` | `P::test_recipe_cannot_weaken_protected_passport`, `PH::test_journal_limits_none_is_widest[floor_limits0-…]`, `[floor_limits2-…]`; `3 failed, 730 passed` | СОВПАЛО по объединению; см. F-D1 |
| D6 storage | `test_journal_returns_every_floor_field_with_process_row` | он + `P::test_recipe_cannot_replace_structure_or_move_storage`; 2 красных | НАЙДЕНО F-D2 |
| D6 delivery | то же (1) | он + `P::test_recipe_cannot_weaken_protected_passport`; 2 красных | НАЙДЕНО F-D2 |
| D6 queue | то же (1) | он + `P::test_recipe_cannot_weaken_protected_passport`; 2 красных | НАЙДЕНО F-D2 |
| D6 retry | то же (1) | он + `P::test_recipe_cannot_weaken_protected_passport`; 2 красных | НАЙДЕНО F-D2 |
| D6 collapse_sec | то же (1) | он + `P::test_recipe_cannot_weaken_protected_passport`; 2 красных | НАЙДЕНО F-D2 |
| D6 cap_rows | он + `test_journal_limits_none_is_widest[0]` (2) | он + `PH::test_journal_limits_none_is_widest[floor_limits0-…]` + `P::test_recipe_cannot_weaken_protected_passport` + `PH::test_huge_l1_cap_and_lower_recipe`; 4 красных | НАЙДЕНО F-D2 |
| D6 retention_sec | 3 красных (имена кроме названного не даны) | 12 красных: `P::test_recipe_cannot_weaken_protected_passport`, `P::test_recipe_cannot_replace_structure_or_move_storage`, `P::test_rejected_value_never_printed`, `P::test_l1_only_keys_recipe_cannot_set`, `P::test_journal_clamps_protected_passport_without_resolve`, `PH::test_non_str_journal_name_is_still_guarded[123_0]`, `[123_1]`, `PH::test_int_and_str_name_collision_last_wins_like_sink`, `PH::test_huge_limits_never_raise[…-retention_rows1]`, `[…-retention_rows2]`, `PH::test_journal_returns_every_floor_field_with_process_row`, `PH::test_journal_limits_none_is_widest[floor_limits0-…]` | НАЙДЕНО F-D2 |
| D6 enabled | 2 красных (имена кроме названного не даны) | 3 красных: `P::test_recipe_cannot_weaken_protected_passport`, `P::test_journal_clamps_protected_passport_without_resolve`, `PH::test_journal_returns_every_floor_field_with_process_row` | НАЙДЕНО F-D2 |
| D6 exclude_ops | 3 красных (имена кроме названного не даны) | 6 красных: `P::test_recipe_cannot_weaken_protected_passport`, `P::test_rejected_value_never_printed`, `P::test_journal_clamps_protected_passport_without_resolve`, `PH::test_resolve_is_pure_with_refusals`, `PH::test_journal_passport_does_not_hold_caller_floor_list`, `PH::test_journal_returns_every_floor_field_with_process_row` | НАЙДЕНО F-D2 |
| D6 collapse_events | 3 красных (имена кроме названного не даны) | 4 красных: `P::test_recipe_cannot_weaken_protected_passport`, `P::test_journal_clamps_protected_passport_without_resolve`, `PH::test_journal_passport_does_not_hold_caller_floor_list`, `PH::test_journal_returns_every_floor_field_with_process_row` | НАЙДЕНО F-D2 |
| D7 | `PH::test_junk_floor_does_not_break_factory`, `PH::test_journal_returns_every_floor_field_with_process_row` | оба; `2 failed, 731 passed` | СОВПАЛО |
| D8 | `git grep "_keep" Services/journal` пусто | `git grep -n -F "_keep" Services/journal` — **48 строк, не пусто**: все — подстроки имён тестов (`..._keeps_...`, `..._keep_last_...`, `..._keep_route_counters`); `git grep -n -w "_keep" Services/journal` — 0 строк (exit 1); `git grep -n -F "_keep(" Services/journal` — 0 строк (exit 1); `git grep -n -F "def _keep" Services/journal` — 0 строк (exit 1); `def limit_rank` — одно определение: `Services/journal/interfaces.py:214` | гарантия держится (функции `_keep` нет), литеральная форма предсказания («пусто») не сошлась — F-D3 |

Итого: СОВПАЛО — D1, D2, D3, D4+D5, D7 (5 строк); НАЙДЕНО — D6 по всем 10 полям и D8 (форма поиска).
Названный красный `test_journal_returns_every_floor_field_with_process_row` получен в 10 из 10 прогонов D6 и в D7.
Выживших нет.

### Находки дельты

- **F-D1 (D4 и D5 — одна поломка).** `limit_rank` определена один раз (`Services/journal/interfaces.py:214`); `journal.py`
  и `policy.py` её импортируют. Раздельных `journal.limit_rank` и `policy.limit_rank` в коде нет, поэтому D4 и D5
  выполнены одной правкой (`None` → `0` в `limit_rank`), красные сверены с объединением предсказаний. Какой из тестов
  держит журнал, а какой политику, этим прогоном не разделено.
- **F-D2 (D6, красных больше предсказанного во всех 10 полях).** Названный красный
  `test_journal_returns_every_floor_field_with_process_row` есть всегда. Остальное — вне списка предсказания (в четырёх
  строках предсказания число красных дано без имён, и оно тоже превышено): `retention_sec` 12 вместо 3,
  `exclude_ops` 6 вместо 3, `collapse_events` 4 вместо 3, `cap_rows` 4 вместо 2, `enabled` 3 вместо 2; поля
  `storage`, `delivery`, `queue`, `retry`, `collapse_sec` — по 2 вместо 1. Для `delivery`, `queue`, `retry`,
  `collapse_sec` лишний красный один и тот же: `P::test_recipe_cannot_weaken_protected_passport`; для `storage` —
  `P::test_recipe_cannot_replace_structure_or_move_storage`. Причина, как я её читаю (не проверена): `FLOOR_FIELDS`
  определяет, какие поля попадают в пол при разрешении и в сверку при сборке; убрав поле, старые тесты, сверяющие
  пол или паспорт целиком, красны. Это недооценка радиуса поломки в предсказании, не промах кода. Для 10 из 10 полей
  инъекция поймана, выживших нет.
- **F-D3 (D8, форма предсказания).** Буквальный поиск `_keep` находит 48 строк, но во всех — подстрока в именах
  тестов; функции `_keep` нет (`-w "_keep"`, `"_keep("`, `"def _keep"` — 0 строк). Предсказание «пусто» верно для
  слова, вызова и определения, неверно для подстроки.

## Что я оставил открытым (дельта)

- D1: 10 из 10 — отдельные прогоны одного теста плюс один полный набор; это согласуется с «детерминированно», но
  прогоны шли при одной нагрузке машины и в одном порядке, а не в разных условиях.
- D4+D5: правка одна на двоих; раздельная проверка «журнал» против «политика» невозможна без разделения функций.
- D6: плечо (внутри теста) для лишних красных не снято, а причина лишних красных (F-D2) — моё чтение, не проверка.
  В таблице предсказаний у четырёх полей (`retention_sec`, `enabled`, `exclude_ops`, `collapse_events`) число красных
  дано без имён, поэтому сопоставить «какие именно лишние» нельзя; сверка по числу и по именам из получено.
- D2/D3 — по одной точке поломки на гарантию; другие способы не пробовались.
- Не прогонял ruff, sentrux и типы на инъецированных файлах; код на `864151b67` не менялся, в дереве -inj файл отчёта
  единственный неотслеживаемый.
- Базовый прогон на `864151b67` без инъекций отдельно не делал (число 733 — по сумме красных и зелёных в прогонах
  инъекций); чистота дерева после каждой инъекции проверена.
