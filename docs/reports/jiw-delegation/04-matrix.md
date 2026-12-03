# Шаг 4. Матрица патчей против свойств — прогоны и сверка с прогнозами

## STATUS: DONE

Дерево: ветка `fix/journal-purge-interval-warn`, HEAD на момент прогонов — `424bf76e3`
(шаг 3, `03-predictions.md`). Прогнозы — в `03-predictions.md` (написаны до прогонов).
Набор файлов A–E и обозначения `V`/`W`/`R` — как в `03-predictions.md`.

## Команды (целиком, как выполнялись)

Переменные (одни и те же во всех прогонах):

```
ROOT="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/jiw"
PY="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe"
GATE="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh"
```

Основная пара (для каждого патча М1–М17):

```
cd "$ROOT/multiprocess_framework/modules" && PYTHONPATH="$ROOT" PYTHONIOENCODING=utf-8 bash "$GATE" light jiw-delegate "$PY" -m pytest data_schema_module/tests/test_read_field.py data_schema_module/tests/test_read_field_hazards.py process_module/tests/test_purge_interval_warning.py -q --tb=no -rf > /tmp/jiw/04_mNa.log 2>&1
cd "$ROOT" && PYTHONPATH="$ROOT" PYTHONIOENCODING=utf-8 bash "$GATE" light jiw-delegate "$PY" -m pytest Services/documents/tests/test_config_key_schemas_pre.py Services/documents/tests/test_sync_wait_rule.py -q --tb=no -rf > /tmp/jiw/04_mNb.log 2>&1
```

Дополнительные прогоны:

```
# М11
cd "$ROOT/multiprocess_framework/modules" && PYTHONPATH="$ROOT" PYTHONIOENCODING=utf-8 bash "$GATE" light jiw-delegate "$PY" -m pytest process_manager_module/tests/test_run_config_and_view.py process_manager_module/tests/test_run_config_and_view_hazards.py -q --tb=no -rf > /tmp/jiw/04_m11c.log 2>&1
# М14
cd "$ROOT/multiprocess_framework/modules" && PYTHONPATH="$ROOT" PYTHONIOENCODING=utf-8 bash "$GATE" light jiw-delegate "$PY" -m pytest process_module/tests/test_document_sweeper_hazards.py -q --tb=no -rf > /tmp/jiw/04_m14c.log 2>&1
```

Извлечение красных из лога: `grep FAILED <лог> | sed 's/.*tests.//' | sort`.
После каждого патча: `git checkout -- <файл>` + `git status --porcelain` (пусто).
Логи лежат в `/tmp/jiw/` (Git Bash на Windows: `C:\Users\INNOTECH\AppData\Local\Temp\jiw\`).

Зелёная база до патчей и финальный контроль после последнего восстановления — одинаковы:
`237 passed` (A+B+C, `/tmp/jiw/04_final_a.log`) и `19 passed` (D+E, `/tmp/jiw/04_final_b.log`);
финальный `git status --porcelain` пуст.

## Таблица «предсказано / получено»

Столбцы: красные в прогоне A+B+C (по файлам) и в прогоне D+E. D зелёный во всех
17 патчах — как и предсказано глобально (ни один патч схемы не трогает).

| Патч | Предсказано | Получено | Итог |
|---|---|---|---|
| М1 | A 8, C 2; E 1 | A 8, C 2; E 1 | совпало точно |
| М2 | A 36, C 15; E 9; B 0 | A 47, B 1, C 15; E 9 | **несовпадение +12** (находка 1) |
| М3 | A 15, C 2; E 1 | A 15, C 3; E 1 | **несовпадение +1** (находка 2) |
| М4 | A 15, C 3; E 1 | A 15, C 3; E 1 | совпало точно (вкл. `decimal[huge]`) |
| М5 | A 19, C 3; E 2; B 0 | A 19, B 1, C 3; E 2 | **несовпадение +1** (находка 3) |
| М6 | A 13, C 1; E 1; B 0 | A 13, B 1, C 1; E 1 | **несовпадение +1** (находка 3) |
| М7 | A 2, C 1; E 2 | A 2, C 1; E 2 | совпало точно |
| М8 | A 2; E 0 | A 2; E 0 | совпало точно |
| М9 | A 3, C 1; E 0 | A 3, C 1; E 0 | совпало точно |
| М10 | A 10; E 0 | A 10; E 0 | совпало точно |
| М11 | 0 в пятёрке; доп. прогон 3 | 0 в пятёрке; доп. прогон 3 | совпало точно |
| М12 | A 1, C 1; E 2 | A 1, C 1; E 2 | совпало точно |
| М13 | A 23, B 8; E 16 (весь файл E) | A 33, B 8; E 16 | **несовпадение +10** (находка 4) |
| М14 | 0 в пятёрке; доп. прогон 0 | 0 в пятёрке; доп. прогон 0 | совпало → **находка 5 (тест слаб)** |
| М15 | B 6; E 0 | B 6; E 0 | совпало точно |
| М16 | B 3; E 0 | B 3; E 0 | совпало точно |
| М17 | B 2; E 0 | B 2; E 0 | совпало точно |

Предсказанные «останутся зелёными» из `03-predictions.md` проверены по логам: зелёными и
остались (в т.ч. `test_h13_config_check_off_alone_is_silent_and_gives_default` и C `test_w5`
в М7; `[off]`-параметр в М8; `test_h4_*[huge-int*]` в М3/М4; все три `test_d1_non_numeric_*`
в М16; `test_h13_check_mode_table` целиком в М12; `test_read_field_foreign_key_is_not_a_soft_failure`
в М10).

## Находки (несовпадения и слабое место)

Во всех находках тесты **не** правились (правка слепых тестов запрещена). Источник номеров
строк и имён тестов — логи `/tmp/jiw/04_m*.log`.

### Находка 1 (М2): прогноз неполон, +12 красных

Не предсказаны: A `test_h7_valid_value_is_returned_as_float_without_reason` (все 7 параметров),
A `test_h9_any_mode_except_off_behaves_as_warn_in_check_field` (все 4 параметра),
B `test_d2_garbage_by_field_name_is_judged_not_silently_defaulted`.
Причина: во всех трёх на вход читателю подаётся **строка** (`"x"` в h7 ради достижимости
ветки «годное значение», `"60"` в h9 ради голоса при разных режимах, `"garbage"` в d2) —
при убранной ветке `str` текст причины меняется на `тип str, нужно число`, и эти тесты
краснеют. Прогноз перечислил только тесты, чей предмет — сама строка. Тесты не слабы:
h7 и h9 ловят смену текста как побочный сигнал, d2 — прямо охраняет суд мусора по имени
поля (именно эта находка иллюстрирует, что убранная ветка нужна и для «не строки»-тестов).

### Находка 2 (М3): прогноз неполон, +1 красный

Не предсказан C `test_w4_present_bad_key_gives_default_and_one_warning[none-value]`
(значение `None` под присутствующим ключом словаря). `None` — «иной тип», он идёт в общую
ветку `float_type`, которую патч заменял на запасной текст. Прогноз учёл `none` только
в параметрах уровня значения (A `...[none]`, C `w2[none]`, E `d1[none]`), но не в
словарном уровне C. Тест не слаб.

### Находка 3 (М5 и М6): прогноз неполон, +1 красный в каждом

Не предсказан B `test_d1_numeric_bound_texts_are_unchanged` — в обоих патчах. Тест
проверяет оба текста границ одного поля («не больше 0» и «больше 60»), поэтому краснеет
и при сломе нижней границы (М5), и при сломе верхней (М6). Прогноз назвал B «без красных»,
посчитав тест привязанным к одной границе. Тест не слаб: он и есть страж текстов границ.

### Находка 4 (М13): прогноз неполон, +10 красных

Не предсказаны A `test_read_field_foreign_key_raises_key_error` (4),
`test_read_field_attribute_that_is_not_a_field_raises_key_error_not_attribute_error` (3),
`test_check_field_foreign_key_raises_key_error` (1),
`test_read_config_key_foreign_key_raises_key_error[present, absent]` (2).
Причина: патч «умолчание заменено константой `3600.0`» убирает и само обращение
`schema_cls.model_fields[key]`, поэтому чужой ключ перестаёт бросать `KeyError` — побочный
эффект, который прогноз не учёл (он следил только за значением умолчания). Тесты не слабы:
они охраняют другое заявленное свойство тех же функций. Прогнозные 23 красных A и 8 B
подтвердились все; E — 16 красных, весь файл `test_sync_wait_rule.py`, как предсказано
(«все тесты файла»); D зелёный, как предсказано глобально.

### Находка 5 (М14): свойство на точках вызова не охраняется — тест слаб

Прогноз «красных нет» сбылся во всех трёх прогонах (237, 34, 19 passed). Убранный
`mode="off"` во внутренних вызовах `_sane_interval` (W:1636, W:1696) не ловится никаким
тестом: в `test_interval_is_sanitised_before_purge_periodic` атрибут периода отсеян
сшивкой, а в `test_poisoned_interval_attribute_is_sanitised_too` предупреждение уходит
в `_unwired_log` (модульный `FallbackLogger`), перехвата которого в тесте нет. Поведение
при отказе БД-писателя на проде меняется (молчание -> строка предупреждения), а стража
на это нет. Тесты не правил. Вопрос о форме фиксации (строка в `defects.md`?) — задан
в `03-predictions.md`, раздел «Вопросы проверяющему», п. 2; жду ответ в check-04.

## Что истолковал сам

- «Получено» считал по строкам `FAILED` в логах, разложенным по файлам A/B/C и D+E;
  параметры одного теста считал отдельными красными, как в выводе pytest.
- Совпадением считаю равенство множеств красных, а не только их числа; все «совпало
  точно» выше — совпадения множеств (сверял списки целиком).
- Формулировку прогноза М13 «E: все тесты файла» прочитал как «все тесты файла E
  (`test_sync_wait_rule.py`)»: D в том же прогоне предсказан зелёным глобально и зелёным
  остался. 16 красных из 16 тестов файла E — совпадение.
- Патч М14 применял заменой двух вхождений строки вызова (проверил счётчиком, что
  вхождений ровно 2), не по номерам строк — номера в прогнозе (1636/1696) совпали
  с фактическими.

## Что осталось открытым

- Находка 5 (М14): нужна ли строка в `defects.md` — ждёт решения владельца (check-04).
- Открытые пункты шага 3 (`03-predictions.md`, «Что осталось открытым / ненадёжно»)
  закрыты прогонами: `Decimal("1E+400")` дал `finite_number` (параметр `huge` красный
  в М4, как предполагалось); прогноз М14 подтверждён прогоном. Falsifying-примеры
  Hypothesis, как и было сказано, заранее не назывались — тест `test_property_...`
  красный во всех патчах М1–М6, как предсказано.

## Вопросы проверяющему

Новых нет; открытые вопросы — в конце `03-predictions.md` (доп. файлы для М11/М14;
форма фиксации находки М14).
