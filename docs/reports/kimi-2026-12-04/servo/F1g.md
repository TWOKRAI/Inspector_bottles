# F1g — общая команда после стопа прибора

STATUS: IN PROGRESS

## Коммиты

- `9cad29b55 docs(reports): вывести бриф F1g из правила парковки` — DESIGN/FILES/REDS до тестов.
- `5ff9f803a test(command): добавить красные литералы общей остановки F1g` — 7 failed до кода.
- `c71744dd8 feat(command): пропускать старую долю общей команды после стопа` — реализация и контракт.

## Предсказания инъекций (до матрицы)

Все прогоны: `bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" light kimi-servo env PYTHONUTF8=1 PYTHONPATH="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-servo" QT_QPA_PLATFORM=offscreen "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" -m pytest -q --tb=short command_module/tests/test_preempt_stop_all.py`, cwd `multiprocess_framework/modules`.

| # | Патч | Предсказанные красные |
|---|---|---|
| J1 | Не записывать последний keyed-стоп | T1, T2, `test_stop_number_exists_before_cancel_and_handler`, `test_bad_or_spoofed_accept_token_is_loud` |
| J2 | Записывать keyed-стоп только после его обработчика | `test_stop_number_exists_before_cancel_and_handler` |
| J3 | `stopped_after` использует `>=` вместо `>` | T3 |
| J4 | Сохранять входной `_preempt_accept` через `setdefault` | `test_bad_or_spoofed_accept_token_is_loud` |
| J5 | Нормализовать исполнителя в константу и при записи, и при чтении | `test_other_key_stop_does_not_skip[executor]` |

Любой дополнительный или отсутствующий красный записывается без задней подгонки.

## Проверка

Будет дополнено после матрицы и старых приёмок. Независимого тестера и ревью не было, задача не проверена.
