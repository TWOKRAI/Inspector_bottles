# Живой запуск задачи 1.5k: предсказания до прогона

Дерево `.claude/worktrees/journal-t18`, ветка `feat/journal-sections`, код `023747fb8`. Разрешение владельца —
2026-11-30, «Да, запустить»: приложение с временной базой, без камеры и робота. Записано до запуска.

| № | Действие | Предсказано |
|---|---|---|
| P1 | через 60 с `introspect.observability` у КАЖДОГО процесса топологии | `documents.declared == true`; `documents.journal.undeclared_rejected == 0`, `group_rule_bad == 0`, `command_route_bad == 0`; `bad_field_values` не растёт между 60 с и концом прогона |
| P2 | `backend_ctl`: команда `stand_no_such_command` живому процессу | одна строка в `command_unknown`: этот `op`, `reason_code unknown_command`, `group ""`, `origin backend_ctl`; в `command_refusal` строк с этим `op` — 0 |
| P3 | `backend_ctl send_command devices robot_point_list {}` | строка в `command_refusal`: `key_missing`, `group devices`; в `command_unknown` такой `op` отсутствует |
| P4 | окно: раздел «Неизвестные команды», «Обновить» | раздел есть в дереве вкладки; видна строка P2; колонки «Группа» и «Автор» есть; в «Отказах команд» ячейка группы строки P3 — `devices` (заголовок «Приборы» появится только в 2.1a) |
| P5 | число строк `command_unknown` через 60 с после старта по `op` и `process`, до действий P2–P3 | только `introspect.capabilities` от пробы готовности ProcessManager, не больше 5 строк с `backend_ctl`; `get_all_devices` — 0 или единицы; прочие имена — находка |
| P6 | S1–S3 стенда 1.3g: действие ИЗ ОКНА, дающее строку журнала (свой процесс, чужой через реле, ProcessManager) | `origin gui`, `author gui`. Нет такого действия окна — «НЕ ПРОВЕРЕНО» с перечнем перепробованного, подмену отправителя своим кодом не делать |
| P7 | `stat` боевой `data/documents.db` основной папки до и после | размер и mtime не изменились; файл не открывается |
| P8 | останов `system.shutdown` | все свои процессы завершены; в логах `Traceback` 0, `database is locked` 0 |

C-139 (тест, красный только в общем прогоне) — это прогон тестов, а не стенд: сверяется перед слиянием ступени 2.
