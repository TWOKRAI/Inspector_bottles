# journal-cmd-refusal-protected — отчёт developer

## Предсказание break-injection (записано ДО прогона)

Откат: убрать `protected: true` у command_refusal в system.yaml (снимки и тесты остаются новыми).
Прогон: multiprocess_prototype/backend/tests целиком.
Предсказано красных: 4 (469 зелёных из 473):
1. test_journal_launch_config.py::test_command_refusal_protected_command_unknown_not
2. test_journal_launch_config.py::test_system_yaml_enables_journal_factory (литерал ждёт protected)
3. test_build_characterization.py::test_build_matches_snapshot[phone_sketch]
4. test_build_characterization.py::test_build_matches_snapshot[hikvision_letter_robot]
Дополнительно: test_hot_rebuild_provenance_acceptance.py::test_hot_rebuild_config_matches_the_real_ipc_seam
(красный при protected: true, потому что его литерал ждёт 4 защищённых журнала) при откате ПОЗЕЛЕНЕЕТ.

## Результат прогона (проверка предсказания)

Получено красных: 5 (468 зелёных из 473). Предсказано 4. Пропуск: test_build_characterization.py::
test_operator_word_in_recipe_does_not_change_snapshot тоже сравнивает с golden — я его не заметил.
Остальные 4 совпали; hot_rebuild при откате позеленел (472 -> 468 зелёных + 5 красных, hot_rebuild не в списке красных).
После возврата protected: true: 1 failed (hot_rebuild, вне FILES), 472 passed.

## Красный вне FILES

multiprocess_prototype/backend/tests/test_hot_rebuild_provenance_acceptance.py:418 ждёт
["audit", "auth_audit", "device_command", "verdict"]; теперь protected_floor содержит ещё command_refusal.
Правка: добавить "command_refusal" в литерал между "auth_audit" и "device_command" (порядок sorted).
Файл не правил: вне списка FILES.

## Диффы
- system.yaml: 1 строка (+protected: true).
- снимки: hikvision +181, phone_sketch +121, удалений 0; 42 вставки по field-diff: 22 `command_refusal/protected = true`, 20 `protected_floor/command_refusal`.
- test_journal_launch_config.py: +1 строка литерала, +9 строк нового теста.
