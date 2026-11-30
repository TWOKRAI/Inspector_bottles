# Задача 1.8a — отбор `prefix` и колонка `grp` (отчёт исполнителя)

Дерево `.claude/worktrees/journal-t18`, ветка `feat/journal-groups`, база `e96ab77e0`.
Спецификация: `plans/2026-11-27_journal-unified-service/tasks/1.8a.md` и «Дополнения поправки 94», раздел «1.8a».

## Что сделано

- `FILTER_OPS` += `prefix`.
- Разбор запроса: `prefix` у поля вида не `str` → `bad_query`; в `detail` только имя поля.
- Память: значение равно `p` или начинается с `p + "."`; `p == ""` — все записи.
- SQL: `(expr = p OR (expr >= p || '.' AND expr < p || '/'))`; при `p == ""` условия нет.
- Колонка `grp` последней в `JOURNAL_COLUMNS`, индекс `ix_documents_kind_grp_pos (kind, grp, pos)`,
  `_FIELD_EXPR['group'] = "grp"`, `_sql_row` пишет `grp` из `row["group"]`. `_schema_step` не менялся.
- README обоих модулей, новый `Services/documents/tests/test_journal_group_column.py`, REDS 1–3 в общем наборе.

## Тесты

| Набор | До правок | После |
|---|---|---|
| `Services/journal/tests` | 692 passed | 697 passed |
| `Services/documents/tests` | 3 failed, 245 passed | 262 passed |

Красный прогон до кода (четыре файла: `test_memory_storage_contract.py`, `test_journal_storage_contract.py`,
`test_journal_group_column.py`, `test_journal_migration.py`): **29 failed, 299 passed**. Красные: REDS 1–8 и 4a,
`test_capabilities_declare_filter_and_sort` на обоих хранилищах, шесть тестов миграции с новыми литералами, два
сегодняшних красных SQL-набора, три моих теста сверх REDS.

`ruff check` и `ruff format --check` по `Services/journal`, `Services/documents` — чисто.
`python -m scripts.atlas check` на коммите кода — `0 new blocking, 0 new warning, 2 new info`
(`ClassifyRule`, `JournalGroup` — символы задачи 1.8). `import Services.journal` и `Services.documents`
разрешаются в это дерево.

Проба память против SQL на значениях вне REDS (`a.`, `a..b`, эмодзи, `U+FFFF`, `a/`, встроенный `\x00`, кириллица):
ответы совпали. Отличие одно и прежнее: одиночный суррогат SQL отвергает `bad_query`, память отвечает пустой страницей.

## Инъекции

Предсказания — список поправки 94 (закоммичен до работы). Каждая инъекция — отдельный прогон четырёх файлов (328
тестов), восстановление сохранёнными байтами, `git hash-object` после каждого равен blob в HEAD. Номера — REDS.

| № | Инъекция | Предсказано | Наблюдалось | Итог |
|---|---|---|---|---|
| 1 | память `startswith(p)` | 1, 2 на памяти | 1, 2 (`dot_boundary`) на памяти; 2 failed | совпало |
| 2a | SQL: только `expr < p \|\| '/'` | 1, 2 на SQL | 1, 2 (`underscore_and_case`, `with_lt`) на SQL, 3 моих сверх REDS; 6 failed | совпало |
| 2b | SQL: `expr >= p AND expr < p \|\| '/'` | 1, 2 на SQL | **ни один из REDS**; только 3 моих сверх REDS | **находка** |
| 3 | убрано правило вида поля | 3 | 3 на памяти и SQL | совпало |
| 4 | `lt` отброшен при `prefix` | 2 | 2 (`with_lt`) на памяти и SQL | совпало |
| 5 | `_sql_row` пишет `grp = ""` | 6, 7, 1 на SQL | 6, 7, 1 на SQL **и 8** | **находка** (лишний красный) |
| 6 | без индекса | 5 и `test_journal_migration` | 5, `test_old_file_integrity_ok`, `test_read_through_new_index_finds_old_rows` | совпало |
| 7 | индекс по `"group"` | 5 | 5 | совпало |
| 8 | `_FIELD_EXPR` без `group` | 4, 6, 7, 1 на SQL, три прежних красных | всё это **и 4a, 8** (9 failed) | **находка** (лишние красные) |
| 9 | `""` как `grp = ''` | 1 | 1 на SQL | совпало |
| 10 | `grp` перед `pos` | 4a | 4a | совпало |

## Открыто

1. **Формулировка инъекции «SQL без границы» читается двумя способами.** При чтении 2b (`[p, p + '/')`) REDS 1–8 и 4a
   зелёные: между `p` и `p + '/'` лежат значения со знаками меньше `/` (`cam-1`, `cam 2`, `cam!`), а таких в данных
   REDS 1 и 2 нет. Для `group` это неважно (форма идентификатора их не допускает), для `source`, `subject`, `process`
   важно. Ловят это только три параметра `test_prefix_excludes_neighbours_sorting_between_prefix_and_slash` в
   `test_journal_group_column.py` — тест **сверх списка REDS**, добавлен мной. Оставить его или перенести в общий набор
   — решение лида.
2. **Лишние красные в инъекциях 5 и 8.** RED 8 в моей записи проверяет и `group` прочитанных записей, поэтому красен
   при поломке записи и чтения `grp`; RED 4a проверяет `group == ""`, поэтому красен при потере `_FIELD_EXPR`. Тесты
   под предсказание не менял.
3. **Литерал, не названный поправкой 94.** В `test_journal_migration.py` в примере записи
   (`test_read_through_new_index_finds_old_rows`) не было ключа `"group": ""`: после кода это был единственный красный
   из трёх прежних. Добавил одну строку; нужна отметка лида (поправка называет `:45-75`, `:167`, `:509`).
4. Инъекции гонялись на четырёх файлах, а не на двух каталогах целиком: красные в других тестах не наблюдались бы.
5. RED 4a сравнивает `table_info` по `(имя, тип, notnull, умолчание)` в порядке колонок (как
   `test_journal_migration.py`), без `cid` и `pk`. Файл формы до 1.8a построен по списку поправки 94: без
   `journal_age` и `ix_documents_pos_unnumbered`, хотя у настоящего файла после 1.5f они есть.
6. Не проверено: PostgreSQL; открытие мигрированного файла старой версией кода (откат); скорость `prefix`; живой
   стенд; полный прогон фреймворка (запрещён заданием); `sentrux check`. Вызывающих искал `git grep`, qex и serena не
   использовал.
7. Для `prefix` над bool-полем `detail` — прежний текст «операции порядка над bool-полем …» (называет только поле).
8. 1.8 и 1.8a сливаются в основную ветку журнала одним слиянием (поправка 86); независимое ревью впереди.

memory hits: `scripts/memory/search.py migration sqlite journal column group` ->
`feedback_a_migration_fixture_built_by_todays_writer_tests_the_writer.md`,
`feedback_sqlite_index_on_missing_column_becomes_literal.md`, `feedback_order_has_two_implementations.md`,
`feedback_sqlite_pragma_fails_silently.md` (поиск запускал в начале; список прочитал после кода).

## Круг ревью (CHANGES REQUESTED, только тесты; дефектов боевого кода ревью не нашло)

Боевой код не менялся. В общий набор `Services/journal/tests/storage_contract.py` (память и SQL) добавлены пять
литералов: `test_prefix_stays_anded_with_journal_and_cursor`, `test_empty_prefix_keeps_later_conditions` и три случая
`test_prefix_on_other_string_fields` (`wildcard_is_literal`, `high_code_points`, `equality_keeps_case`). Все зелёные на
текущем коде. `Services/journal/tests`: 702 passed; `Services/documents/tests`: 267 passed; `ruff` чист.

Каждая мутация — отдельный прогон двух файлов (`test_memory_storage_contract.py`, `test_journal_storage_contract.py`,
314 тестов) через гейт; файл восстановлен сохранёнными байтами, `git hash-object` равен HEAD.

| Мутация | Где | Предсказано | Наблюдалось |
|---|---|---|---|
| сняты внешние скобки условия `prefix` | SQL | тест 1 | тест 1 |
| `continue` → `break` при `p == ""` | SQL | тест 2 | тест 2 |
| `GLOB p \|\| '.*'` | SQL | `wildcard_is_literal` | `wildcard_is_literal` |
| `fnmatch(value, p + '.*')` | память | `wildcard_is_literal` | `wildcard_is_literal` **и `underscore_and_case`** (`fnmatch` на Windows не различает регистр) |
| верхняя граница `p + '.' + U+FFFF` | SQL | `high_code_points` | `high_code_points` |
| `lower()` в ветке равенства | SQL | `equality_keeps_case` | `equality_keeps_case` **и `dot_boundary`** (`Plugins.hub` перестаёт быть равен себе) |
| `lower()` в ветке равенства | память | `equality_keeps_case` | `equality_keeps_case` **и `dot_boundary`** |

Открыто после круга:

- Находка 1 выше (значения вида `cam-1`) этими пятью литералами в общем наборе не закрыта: ловит её по-прежнему только
  тест в `test_journal_group_column.py`, и только на SQL.
- Для памяти мутации скобок, `break` и верхней границы не имеют аналога и не гонялись.
