# Передача F7a · 14.12.2026 · восстановление после потери владельца

Ветка `feat/r2-a1d-p5a`, рабочая копия `.claude/worktrees/pair-red`. На входе чистая `947708476f94e00bc85fc32a12e791f868161b16`, дерево `a130029811086050028dd9a337f5b1cec9303a90`, 15 коммитов над `6509b1157`. Проверенный код продолжения `d7746afd17af9142ff92edb2262a7e4c06609e9b`, дерево `e1b65536cb705fb5a1a272556243614efbc702c8`. Основная копия осталась на `a31ac34c0982e1d4886fc0e9d6ad8b2dd294769e`, со своими правками. Слияния не было. Принятый файл F7a.migration.md по-прежнему имеет Git blob `e01e9060d443d8e44903e173c7029c6b3171b230`.

[Предыдущая сессия](2026-12-14_device-migration.md) · [Протокол, матрица отказов и архитектурное ревью](../reports/2026-12-14_device-recovery.md) · [F7a](../../plans/2026-11-30_device-signal-foundation/tasks/F7a.result.md) · [Очередь 1.0](../reports/2026-12-14_release-1.0-remaining.md).

## Что изменилось

| Участок | Проверка и результат | Открыто по устройствам / ORDER на входе и выходе |
|---|---|---|
| А · `2d51b5dad` | ADR-APP-009. ManifestStore сохраняет проверяемую контрольную точку под блокировкой манифеста. Изменение pipeline её не затирает | 4 / 32 → 4 / 32 |
| Б и В · `d386b44c2` | Отказ создать заменяющий worker давал ложный успех. Хаб ждёт первый такт каждого кандидата. Смена использует проверенный профиль без повторного чтения файла | 4 / 32 → 4 / 32 |
| А–Г · `e24920796` | После 16 отказов в 29 слепых проверках исправлена проверка ответов и поколений. PM оставляет удержание после прерывания. Устранены выдача до общего решения и потеря владельца при замене топологии | 4 / 32 → 4 / 32 |
| А–Д · `bf6089fe8` | Гибель процессов, два робота, смешанный набор, кнопка Qt и откат. Независимая приёмка ограниченного стенда после исправления преждевременного released, повторены 50 проверок | 4 / 32 → 4 / 32 |
| Д · `d7746afd1` | Проверена подача дисков во время асимметричного чтения release. Пять новых отказов исправлены в проверках снимка и устойчивости читателя. Повторное ревью сохранило допуск стенда. По замечанию рецензента добавлен отдельный RED и запрет для aborted в режиме работы | 4 / 32 → 4 / 32 |

Итого принято 9 из 13, новых закрытий нет. Код 0.14b и 0.15 ждёт живой приёмки BCTL-ADR-007. F7a, C-136 и C-180 в работе. Для 2.15e требуются завершение F7a и согласованное слияние. Принятые участки 1.0 не пересчитывались. В выводе `scripts/plans_progress/plans_progress.py --queue` все первые 32 строки до 6.7 открыты. В кодовом срезе над входом добавлено 1966 строк, из них 1406 в тестах.

## Проверки и известные ограничения

Windows, Python 3.12.12 из виртуальной среды основной копии. Выборки пересекаются.

- Первый общий прогон на исходной реализации стенда дал 385 passed и 1 skipped. Повтор с проверками холодного старта и прерыванием после новой выдачи дал **391 passed, 1 skipped**, 51 предупреждение, G3/G4 = 0. Пропущен POSIX flock. Во время прогона добавлена последняя проверка невозможного aborted в режиме работы. Она выполнена отдельно в выборке итогового кода с потерями подписок, поздними ответами и исходами · **130 passed**, G3/G4 = 0. Целевой pre_report_gate прошёл повторно на итоговом коде.
- В промежуточном испытании второй робот однажды дал operation.start_timeout до начала миграции. Исправлена подготовка стенда, теперь перед выдачей проверяются пустые и рабочие заголовки обоих маршрутов. Два общих повтора прошли. Сроки и аппаратные настройки сохранены. Для гарантии по редкому отказу нужна длительная серия.
- При первом общем запуске app_module три теста `test_f1_task10_acceptance.py` автоматически подняли изолированный BackendHarness с локальным backend_ctl для minimal_app и line_sim, несмотря на `BACKEND_CTL=0`. Эти экземпляры остановлены. Подключений к эксплуатационной системе и физическим устройствам не было. Из 142 случаев 139 прошли, один пропуск, два отказа. В line_sim статус робота был пустым, в многопроцессном тесте записи наблюдался отказ выделения памяти OpenBLAS. Повтор с ограниченными потоками и без harness_smoke дал 138 passed, 1 skipped, 3 deselected. Сценарий line_sim не повторялся и остаётся неподтверждённым. Указанные в предыдущей сессии пять отказов сохранения рецептов и параметров камер в текущий прогон не входят.
- Sentrux остаётся красным. Quality 6601 → 6598 → 6599, сложные функции 408 → 412 → 409, циклы 0. Сохранились нарушения глубины и fan-out. Ruff и форматирование изменённых файлов прошли. Порог McCabe 10 пройден для координатора, его двух вспомогательных модулей, хаба device_change и планировщика. Во всём старом коде этот порог не выполнен.

## Воспроизведение из pair-red

Команды выполняются в PowerShell с Python основной виртуальной среды. В первой команде выбора тестов перечислен состав второго общего прогона. На последнем коде в него также входит проверка aborted.

```powershell
$env:BACKEND_CTL='0'
$env:QT_QPA_PLATFORM='offscreen'
$env:OPENBLAS_NUM_THREADS='1'
$env:MKL_NUM_THREADS='1'
$env:OMP_NUM_THREADS='1'
$env:PYTHONUTF8='1'
python -B -m pytest -p no:cacheprovider -q --tb=short -m 'not harness_smoke' Plugins/processing/word_layout/tests/test_line_pm.py multiprocess_prototype/backend/tests/test_device_change_pm.py multiprocess_prototype/backend/tests/test_device_change_evidence_blind.py multiprocess_prototype/backend/tests/test_device_change_checkpoint.py multiprocess_prototype/backend/tests/test_device_change_crash_pm.py Plugins/processing/word_layout/tests/test_route_migration.py multiprocess_prototype/backend/tests/test_device_change_running_pm.py multiprocess_prototype/backend/tests/test_device_change_multi_pm.py multiprocess_prototype/backend/tests/test_device_change_mixed_pm.py multiprocess_prototype/backend/assembly/tests/test_planner.py multiprocess_prototype/backend/tests/test_device_activation_path.py multiprocess_framework/modules/app_module/tests/test_manifest_store.py multiprocess_framework/modules/app_module/tests/test_active_pipeline_state_acceptance.py Plugins/hub/device_hub/tests/test_change_bridge.py Plugins/hub/device_hub/tests/test_worker_handoff.py Plugins/hub/device_hub/tests/test_operation_barrier.py Plugins/hub/device_hub/tests/test_operation_publisher.py Services/device_hub/tests/test_handoff_hazards.py Services/device_hub/tests/test_operation_handoff_blind.py multiprocess_prototype/backend/tests/test_orchestrator_hooks.py multiprocess_prototype/recipes/tests/test_operation_routes.py multiprocess_prototype/frontend/widgets/tabs/recipes/tests/test_activation_confirmation.py multiprocess_framework/modules/process_manager_module/tests/test_run_apply_gate_hazards.py multiprocess_framework/modules/process_manager_module/tests/test_run_state_hazards.py
python -B -m pytest -p no:cacheprovider -q --tb=short -m 'not harness_smoke' multiprocess_prototype/backend/tests/test_device_change_checkpoint.py multiprocess_prototype/backend/tests/test_device_change_evidence_blind.py Plugins/processing/word_layout/tests/test_job_outcome_slice.py Plugins/processing/word_layout/tests/test_outcome_consistency.py Plugins/io/robot_io/tests/test_forward_outcomes.py
python -B scripts/pre_report_gate.py --base 947708476 --tests multiprocess_prototype/backend/tests/test_device_change_evidence_blind.py multiprocess_prototype/backend/tests/test_device_change_checkpoint.py Plugins/hub/device_hub/tests/test_change_bridge.py Plugins/processing/word_layout/tests/test_route_migration.py
```

## Сверка документации

Отчёт, статусы и очередь зафиксированы в `6c7d81bf8`. После обновления README сервиса Атлас обнаружил устаревшие факты брифа. Блок пересобран штатным `atlas brief --write` с этой ревизии для `services/device_hub` и `DeviceManager`. Проверка свежести прошла. В `lint-brief` сверены 43 факта без ошибок и предупреждений, `lint-result` без нарушений. В `atlas check` нет новых блокирующих замечаний и предупреждений, пять информационных COMMIT_WITHOUT_DONE относятся к открытым задачам. Индекс пересобран и проверен, 211 строк, содержимое не изменилось. Проверены локальные ссылки в новых строках документации.

## Откуда продолжать

1. Сохранить запрет эксплуатации горячей смены. Для F7a и P7 проверить установление индивидуальных исходов после холодного удержания, в том числе у новых заданий после release, и основание для возобновления. Внутренний частичный upsert и ручные приборы остаются в C-180. Нужен контракт перехода при смене состава и профиля. Приоритет STOP и единственное право исполнения обязательны.
2. Обе копии плана устройств оставляют Task 0.1 в работе. Это ревью из ORDER 0.4. Для F7c сохранён [шаг 0](../../plans/2026-11-30_device-signal-foundation/reports/F7c-inventory.md) `04391fb14`. С этого коммита YAML рецептов в ветке не менялся. После ревью проверить девять строк v2 в трёх рецептах. Все пять poll_interval_s у ПЧ сохранить.
3. F7b ждёт F7a и F7c. F7d ждёт F7b. Для F8 нужны F7b, F8f и допуск журнала 4.1. По ORDER 6.6 сохраняется полный объём семи операций до решения 8г. Затем 5.1 и 5.2 на итоговой базе. P5b, P5c, P7, журнал 4.2 и 5.5, R2-S1e/f, S1 и F1o имеют собственные критерии. Результаты стенда их не закрывают.
