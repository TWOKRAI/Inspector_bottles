# Набор перед слиянием ступени 2 журнала (2026-12-01)

Строка таблицы «Tests before a merge into `main`»: **код вне фреймворка**. В `git diff main...feat/journal-unified-service`
нет не-`.md` файлов `multiprocess_framework/`, `pyproject.toml`, `uv.lock`, `conftest.py` и скриптов прогона.

## Деревья

| Что | Дерево |
|---|---|
| Прогон: `trial/journal-premerge` `6ffd42ed9` (журнал `7236d8c1a` + серво `6ea82fe66`) | `4c9f9a2b8` |
| Ветка журнала `0848c4af8` с влитым `main` `ab89ad721`; совпадает с `git merge-tree --write-tree main <ветка>` | `5c7e0ff4d` |

`4c9f9a2b8` и `5c7e0ff4d` различаются двенадцатью файлами, все `.md` (закрывающие документы «серво» и индекс уроков).
На `0848c4af8`: `validate.py` — ошибок 0; `test_memory_plugin_blind.py` — 123 passed.

## Прогон

Окно гейта `heavy`, 16:48:15–17:18:01. Итого по строкам 03–11: **9401 passed, 2 failed, 140 skipped**.

| Шаг | Итог | Секунды |
|---|---|---|
| 00 проверка, что импорты идут из пробного дерева (два рабочих каталога) | обе зелёные | 6 |
| 01 `validate.py` | **красный**: устарел индекс `BY-MODULE` (см. ниже) | 37 |
| 02 `test_build_characterization.py` (повторно входит в шаг 07) | 4 passed | 9 |
| 03 `Services/journal` | 702 passed | 61 |
| 04 `Services/documents` | 267 passed | 73 |
| 05 `Plugins/control/robot_control` | 143 passed | 7 |
| 06 `backend_ctl` | 1211 passed, 98 skipped | 80 |
| 07 `multiprocess_prototype/backend` | 851 passed, 1 skipped | 53 |
| 08 `multiprocess_prototype/frontend`, одним процессом | 3589 passed | 310 |
| 09 `adapters`, `domain`, `recipes`, `registers`, `splash` прототипа | 1402 passed, 13 skipped | 93 |
| 10 два теста проводки документов в `process_module` | 11 passed | 5 |
| 11 тесты фреймворка, смотрящие наружу | 1225 passed, 28 skipped, **2 failed** | 1052 |

## Красные

| Тест | Реестр | Сверка |
|---|---|---|
| `test_std_logger_guard::test_no_bare_stdlib_logger_outside_whitelist` | C-106 | те же шесть мест |
| `test_gc_policy_guard::test_qt_tests_collect_through_policy` | C-113 | те же шесть вызовов |

Файлы обоих списков ветка журнала не меняет.

`validate.py` в пробном дереве: два автоматически объединённых индекса уроков устарели. Это не дефект кода. В ветке
журнала индекс пересобран (`0848c4af8`), `validate.py` повторён и зелёный.

## Открыто

- S3 (отказ `process.command` из окна) вживую не проверен; решение за владельцем.
- Слияние в `main` — только по слову владельца. Ревью ветки: APPROVED, `docs/reviews/2026-12-01_journal-stage2-branch-review.md`.
- Тест C-139 в шаге 08 прошёл. Это не закрывает C-139: красный видели на другой смеси файлов, её состав не записан.
- Живые тесты `backend_ctl` пропущены (часть из 98). `scripts/journal_bench` импортирует `Services/journal` и тестов не
  имеет.
- Полный набор фреймворка не гонялся: строка его не требует. Дневной контрольный прогон на `main` — по назначению
  координатора.
- Пока шло окно, нагрузка машины была 74–81 % CPU. Красных по времени, портам и shared memory не было.
- Пробное дерево `.claude/worktrees/journal-premerge` и ветка `trial/journal-premerge` больше не нужны после слияния;
  удалять по слову владельца.
