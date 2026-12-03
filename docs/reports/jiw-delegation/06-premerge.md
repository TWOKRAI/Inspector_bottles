# JIW — шаг 5: перед слиянием (06-premerge)

STATUS: DONE

Входное условие заменено ведущим (check-04b, «Дальше»): после В.1–В.3 шаг 5 выполняется
сразу, без третьего круга ревью; исправления принимаются по диффу.

## Дерево прогона

- ветка: `fix/journal-purge-interval-warn` (worktree `.claude/worktrees/jiw`)
- `git rev-parse HEAD` → `6a85e19d5f8eb768c5695dfaa062fc0afef3cc0d`
- `git rev-parse main` → `791a92d8f32124e57446838f9739bdd8a75d55dc`
- `git merge-base HEAD main` → `791a92d8f32124e57446838f9739bdd8a75d55dc` (ветка строго
  поверх main)
- `git merge-tree --write-tree main HEAD` → `59d3b0f00346c03976d385a8b5ffd98c0a612024`
  (виртуальное слияние собралось, конфликтов не напечатано, rc=0)

## Rebase

`git rebase main` — 40 коммитов переиграны, конфликтов не было (ловушка с перенесёнными
docs-коммитами не сработала: git сам распознал уже перенесённые патчи). Дерево после
rebase чистое (`git status --short` — пусто). После rebase контрольный прогон трио:
`python -m pytest process_module/tests/test_purge_interval_wiring_hazards.py
process_module/tests/test_purge_interval_warning.py process_module/tests/test_journal_seam.py -q`
из `multiprocess_framework/modules` → `54 passed, 1 warning in 1.18s`
(`/tmp/jiw/05_trio_after_rebase.log`).

Окно heavy запрошено через гейт: `bash scripts/machine_gate.sh request jiw-delegate heavy 60
"полный набор фреймворка run_framework_tests.py — шаг 5 JIW (06-premerge)"` →
`GRANTED until ~11:39` (заявка 2026-12-03 ~10:39).

## Прогоны (все команды из корня worktree, если не сказано иначе; `$PY` — `.venv`
репозитория, `PYTHONPATH=$ROOT`, гейт `scripts/machine_gate.sh`)

| Набор | Команда | Итог | Лог |
|---|---|---|---|
| validate.py | `bash "$GATE" light jiw-delegate "$PY" scripts/validate.py` | `Ошибок нет! Предупреждений нет!` | `/tmp/jiw/05_validate.log` |
| Services/documents | `bash "$GATE" medium jiw-delegate "$PY" -m pytest Services/documents/tests -q` | `313 passed, 2 warnings in 128.55s` | `/tmp/jiw/05_services_documents.log` |
| Services/journal | `bash "$GATE" medium jiw-delegate "$PY" -m pytest Services/journal/tests -q` | `759 passed, 2 warnings in 119.07s` | `/tmp/jiw/05_services_journal.log` |
| Plugins/io/otel_export | `bash "$GATE" medium jiw-delegate "$PY" -m pytest Plugins/io/otel_export -q` | `78 passed, 2 warnings in 19.86s` | `/tmp/jiw/05_otel_export.log` |
| prototype backend (К5) | `bash "$GATE" medium jiw-delegate "$PY" -m pytest multiprocess_prototype/backend/tests -q` | `463 passed, 21 warnings in 46.30s` | `/tmp/jiw/05_prototype_backend.log` |
| полный набор фреймворка | `cd multiprocess_framework/modules && bash "$GATE" heavy jiw-delegate "$PY" ../../scripts/run_framework_tests.py` | `3 failed, 15374 passed, 47 skipped, 2 xfailed, 552 warnings in 2777.26s (0:46:17)`, rc=1 | `/tmp/jiw/05_framework_full.log`, rc — `/tmp/jiw/05_framework_full.rc` |

Первая попытка полного набора оборвана на 67% закрытием приложения (лог усечён посреди
строки `process_module\tests\test_plugin_log_proc_name_mp.py`, «NO WINDOW» в логе нет;
окно продлевалось до ~12:09, затем до ~13:09); прогон перезапущен с нуля, итог выше — из
перезапуска.

## Красные полного набора — все по реестру `plans/queue/defects.md`, вне реестра нет

- `tests/test_gc_policy_guard.py::test_qt_tests_collect_through_policy` — **C-113**
  (открыт). Вывод: «R3: 6 голых в 3 файлах» — шесть `gc.collect()` в GUI-тестах
  `multiprocess_prototype/frontend/tests/` (`test_deferred_copy_hazards.py:174,:196`,
  `test_deferred_shm_copy.py:181,:276`, `test_frame_overload_real_objects.py:263,:356`) —
  список совпал с записью реестра. Файлы вне диффа ветки.
- `logger_module/tests/test_std_logger_guard.py::test_no_bare_stdlib_logger_outside_whitelist`
  — **C-106** (открыт). Вывод: «Голые stdlib-логгеры найдены», шесть мест:
  `Services/camera_device/plugin_base.py:956`, `:469`, `Services/camera_device/session.py:51`,
  `Services/hikvision_camera/driver.py:63`, `Services/hikvision_camera/service.py:13`,
  `multiprocess_prototype/frontend/widgets/chrome/run_control.py:32` — совпадает с поправкой
  реестра от 2026-11-29 (шесть мест, включая `service.py:13`). Файлы вне диффа ветки.
- `process_manager_module/tests/test_graceful_stop_acceptance.py::TestMessageToLiveReaderDeliveredBeforeExit::test_message_to_live_reader_is_delivered_before_exit`
  — **C-41** (открыт): флейк под нагрузкой полного suite, отдельно зелёный; ветка
  process_manager не меняет. (В подсказке задания названы C-106/113/127/132/20; этот
  красный — тоже из реестра, запись C-41.)

Красных вне реестра нет, блокировки нет.

## Что осталось открытым

- Три красных полного набора закрыты записями реестра (C-41, C-106, C-113), владельцы —
  другие полосы; сам я их не чинил (предписание — назвать, не чинить).
- C-41 в реестре назван флейком «под нагрузкой» со ссылкой на повторы полос Д/Р2; сам я
  отдельный прогон этого теста не делал — опираюсь на запись реестра, а не на свой прогон.
- Слияние и push не выполняются (предписание). Ветка отребейжена на `main` `791a92d8f`,
  дерево чистое, ждёт решения владельца.
- Окно heavy у координатора остаётся открытым за `jiw-delegate` до ~13:09 — закрытие окна
  (`release`/`close`) за владельцем/координатором, сам не закрывал.

## Вопросы проверяющему

1. Закрывать ли окно heavy у координатора (`machine_gate.sh release jiw-delegate`), или это
   делает координатор?
