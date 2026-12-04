# final.md — поток start (Промт 0), 2026-12-04

STATUS: DONE

## Что сделано

1. Рабочий дифф в `main` сверен со списком Промта 0: ровно 7 камерных файлов + `plans/queue/ORDER.md` +
   этот файл заданий. Чужих изменений не было.
2. Ссылка на несуществующий `docs/reports/2026-12-04_camera-fps-1gb.md` убрана из комментариев
   `hikvision_dual.yaml` и `hikvision_id3013_quad.yaml` (файла нет, отчёт и цифры не сочинял). Остальные
   ссылки в диффе проверены, все на месте (`docs/claude/OPEN_QUESTIONS.md`, `docs/reports/2026-10-26_stage0-eval.md`,
   `plans/2026-11-26_device-common-base/plan.md`, `docs/reports/2026-12-04_camera-h7-window.md`).
3. Коммиты в `main`:
   - `b946d1e49` feat(camera): dual-рецепт на два серийника, профили 26/20 FPS (7 камерных файлов)
   - `b96a139c4` docs(plans): пауза задач с железом в ORDER.md и файл заданий Kimi
   - `28dd60ce2` docs(plans): Task H7 — [PARTIAL] на [BLOCKED], ждёт железа (разовое разрешение владельца)
4. Ревью камерного диффа и коммита c92dfa8a3 — `review.md` (8 находок, R1–R8).
5. Тег `pre-kimi-2026-12-04` и три дерева — после коммита этого отчёта.

## Команды и выводы

### validate.py (первый прогон, до правки H7)

```bash
export PYTHONUTF8=1 PYTHONPATH=/d/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles && bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" light kimi-start D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe scripts/validate.py > docs/reports/kimi-2026-12-04/start/logs/validate.txt 2>&1
```

```output log=validate.txt
  [FAIL] планы: новая блокирующая находка или проверка не запустилась
    UNKNOWN_STATUS 2026-11-26_device-common-base:H7 blocking — пункт Task H7 без слова набора статуса
    ...
    Итог: проверено планов 96; блокирующих 11, из них новых 1; информационных 162; устаревших строк базы 0
```

Доказательство, что находка на чистом `HEAD` (временное дерево `.claude/worktrees/kimi-start-clean` @ c92dfa8a3):

```bash
cd .claude/worktrees/kimi-start-clean && bash /d/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh light kimi-start D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe scripts/plans_progress/plans_progress.py --root . --check --baseline plans/queue/progress-baseline.txt > docs/reports/kimi-2026-12-04/start/logs/plans_check_clean_head.txt 2>&1
```

```output log=plans_check_clean_head.txt
UNKNOWN_STATUS 2026-11-26_device-common-base:H7 blocking — пункт Task H7 без слова набора статуса
Итог: проверено планов 96; блокирующих 11, из них новых 1; информационных 161; устаревших строк базы 0
```

После правки H7 (разрешённой владельцем) — повтор, зелёный:

```bash
export PYTHONUTF8=1 PYTHONPATH=/d/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles && bash scripts/machine_gate.sh light kimi-start D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe scripts/validate.py > docs/reports/kimi-2026-12-04/start/logs/validate_after_h7.txt 2>&1
```

```output log=validate_after_h7.txt
  Ошибок нет!
  Предупреждений нет!
```

### Пакетные тесты (Services/camera_device, code_reader, hikvision_camera, recipes/tests, backend/tests)

```bash
export PYTHONUTF8=1 PYTHONPATH=/d/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles && bash scripts/machine_gate.sh heavy kimi-start D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe -m pytest Services/camera_device/tests Services/code_reader/tests Services/hikvision_camera/tests multiprocess_prototype/recipes/tests multiprocess_prototype/backend/tests -q > docs/reports/kimi-2026-12-04/start/logs/tests_packages.txt 2>&1
```

```output log=tests_packages.txt
FAILED multiprocess_prototype/recipes/tests/test_stand_camera_packet_size.py::test_stand_cameras_set_packet_settings_explicitly
FAILED multiprocess_prototype/recipes/tests/test_stand_camera_packet_size.py::test_packet_settings_reach_register
===== 2 failed, 2720 passed, 19 skipped, 76 warnings in 452.37s (0:07:32) =====
```

Оба красных доказаны на чистом `HEAD` (временное дерево, quad-рецепты с `packet_delay: 0` из c92dfa8a3
уже ломают тест, ожидающий 400):

```bash
cd .claude/worktrees/kimi-start-clean && bash /d/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh light kimi-start D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe -m pytest multiprocess_prototype/recipes/tests/test_stand_camera_packet_size.py -q > docs/reports/kimi-2026-12-04/start/logs/packet_size_clean_head.txt 2>&1
```

```output log=packet_size_clean_head.txt
FAILED multiprocess_prototype/recipes/tests/test_stand_camera_packet_size.py::test_stand_cameras_set_packet_settings_explicitly
FAILED multiprocess_prototype/recipes/tests/test_stand_camera_packet_size.py::test_packet_settings_reach_register
======================== 2 failed, 1 warning in 20.29s ========================
```

В `plans/queue/defects.md` записи нет (grep `packet|stand_camera` пусто). Черновик строки реестра:
`test_stand_camera_packet_size (2 теста) — ожидает packet_delay=400; quad/quad_hw на 0 с c92dfa8a3, рабочий дифф добавляет dual; красный на main c92dfa8a3, docs/reports/kimi-2026-12-04/start/logs/packet_size_clean_head.txt`.

### «Outward-looking» тесты фреймворка (heavy, окно kimi-start)

```bash
cd multiprocess_framework/modules && export PYTHONUTF8=1 PYTHONPATH=/d/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/multiprocess_framework/modules && bash /d/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh heavy kimi-start D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe ../../scripts/run_framework_tests.py $({ git grep -lE '^\s*(from|import) (Services|Plugins|multiprocess_prototype)\b|parents\[[2-9]\]|REPO_ROOT|PROJECT_ROOT|repo_root|_REPO\b' -- '*/test_*.py'; git ls-files 'tests/test_*.py'; } | sort -u) > docs/reports/kimi-2026-12-04/start/logs/framework_outward.txt 2>&1
```

```output log=framework_outward.txt
FAILED logger_module/tests/test_std_logger_guard.py::test_no_bare_stdlib_logger_outside_whitelist
FAILED process_manager_module/tests/test_dotted_process_name.py::test_a5_recipe_set_has_the_literal_count_and_robot_demo
FAILED process_manager_module/tests/test_unapplied_metadata_check.py::test_m10_recipe_set_is_the_known_23
FAILED tests/test_gc_policy_guard.py::test_qt_tests_collect_through_policy - ...
...
==== 14 failed, 1415 passed, 28 skipped, 19 warnings in 1078.03s (0:17:58) ====
```

Первый прогон той же команды упал по таймауту задачи-обёртки на 900 с (лог оборвался на 79%);
перезапрошенное окно `request kimi-start heavy 40` и повтор без таймаута — выше.

Разбор 14 красных (13 без вложенного `test_declarations_leak_order_independence`, у которого внутри
повторяются те же 4 красных сторожа — класс C-20/C-145):

| Красный | Где | Что |
|---|---|---|
| `test_no_bare_stdlib_logger_outside_whitelist` | C-106, открыт | 7 Hit, на HEAD; c92dfa8a3 добавил седьмое место `Services/code_reader/driver.py:23` (review R7) |
| `test_a5_recipe_set_...` / `test_m10_recipe_set_...` | C-94, класс повторяется | `assert 31 == 30`; 31-й рецепт `hikvision_capture.yaml` из c92dfa8a3 (review R8) |
| `test_qt_tests_collect_through_policy` | C-113, открыт | ровно те 6 `gc.collect()` в 3 GUI-файлах из записи C-113 |
| `test_module_tiers::test_no_test_dir_is_invisible_to_every_runner` | C-74, открыт | 510 «невидимых» каталогов `data/atlas/checkout/*` (игнорируемые, не в git) — подпись совпадает с записью; одиночно 3/3 зелёный |
| `test_after_shutdown_outcome::test_warning_race_no_true_after_shutdown_returns` | C-127, открыт (гонка ~1/5) | в массовом прогоне красный, одиночно 3/3 зелёный — подпись совпадает с записью |
| 4 теста `test_gc_policy_guard` (reenable, allowlist, freeze, gui) + 2 `test_static_own_shutdown_count` | в реестре нет | в массовом прогоне падали не ассертом, а `git ls-files` retcode 3221225794 (0xC0000142, под нагрузкой); одиночно 3/3 зелёные, лог ниже |
| `test_reader_gone_hazards::test_writer_exits_soon_after_late_mark` | в реестре по имени нет | в массовом прогоне красный, одиночно 3/3 зелёный; черновик строки ниже |

Доказательство «на чистом HEAD» для четырёх сторожей (временное дерево):

```bash
cd .claude/worktrees/kimi-start-clean/multiprocess_framework/modules && bash /d/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh medium kimi-start D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe -m pytest <13 красных поимённо> -q > docs/reports/kimi-2026-12-04/start/logs/framework_reds_clean_head.txt 2>&1
```

```output log=framework_reds_clean_head.txt
FAILED logger_module/tests/test_std_logger_guard.py::test_no_bare_stdlib_logger_outside_whitelist
FAILED process_manager_module/tests/test_dotted_process_name.py::test_a5_recipe_set_has_the_literal_count_and_robot_demo
FAILED process_manager_module/tests/test_unapplied_metadata_check.py::test_m10_recipe_set_is_the_known_23
FAILED tests/test_gc_policy_guard.py::test_qt_tests_collect_through_policy - ...
4 failed, 9 passed, 1 warning in 48.45s
```

Три прогона «флейков» на главном дереве (main tree, те же тесты по одному списку):

```bash
cd multiprocess_framework/modules && for i in 1 2 3; do bash /d/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh medium kimi-start D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe -m pytest <8 тестов поимённо> -q | tail -3; done > docs/reports/kimi-2026-12-04/start/logs/framework_flakes_3runs.txt 2>&1
```

```output log=framework_flakes_3runs.txt
=== RUN 1 ===
9 passed, 1 warning in 26.09s
=== RUN 2 ===
9 passed, 1 warning in 24.90s
=== RUN 3 ===
9 passed, 1 warning in 25.19s
```

Черновики строк реестра для красных вне реестра:

- `test_gc_policy_guard (4 теста: reenable/allowlist/freeze/gui) и test_manager_shutdown_1_2b_2_acceptance::test_static_own_shutdown_count — в массовом прогоне git ls-files умирает с retcode 3221225794 (0xC0000142) под нагрузкой; одиночно 3/3 зелёные на main b946d1e49, docs/reports/kimi-2026-12-04/start/logs/framework_flakes_3runs.txt`.
- `test_reader_gone_hazards::TestH3MarkAfterWriterLooked::test_writer_exits_soon_after_late_mark — красный в массовом прогоне (framework_outward.txt), одиночно 3/3 зелёный на main b946d1e49; тайминг под нагрузкой, родственник C-2 (order-dependence H8/H9 того же файла)`.

Дополнения к существующим записям: C-106 — новое место `Services/code_reader/driver.py:23` (c92dfa8a3);
C-94 — очередное повторение класса, литералы 30 при 31 рецепте (`hikvision_capture.yaml`, c92dfa8a3).

### Невлитые ветки (`git branch --no-merged main --sort=-committerdate | head -15`)

```output log=branches.txt
+ test/jiw-read-field
+ trial/journal-premerge
  docs/queue-transfer-3
+ docs/plans-review
+ test/journal-unknown
+ test/journal-safeguard
+ test/journal-names
  backup/r2s1-85b84d815
  backup/r2s1-ddda95174
+ feat/journal-bench16
  tests/memory-plugin-blind
  backup/servo215-c8290810d
+ feat/journal-bench17
  integ/213-214
  integ/25-c125
```

Вливать не стал (Промт 0, п.5).

## Предсказано / получено

- Предсказано: правка H7 уберёт единственную новую блокирующую находку validate.py. Получено: зелёный
  (exit=0), `validate_after_h7.txt`.
- Предсказано: красные `test_stand_camera_packet_size` воспроизводятся на чистом HEAD (причина в
  c92dfa8a3, не в рабочем диффе). Получено: 2 failed на HEAD — `packet_size_clean_head.txt`.
- Предсказано: 4 сторожа (C-106/C-94/C-113) красные и на чистом HEAD; остальные 9 — одиночно зелёные
  (нагрузка/тайминг). Получено: `framework_reds_clean_head.txt` (4 failed/9 passed) и
  `framework_flakes_3runs.txt` (3/3 зелёные).

## Что истолковал сам

- Ссылку на несуществующий отчёт убрал только из двух комментариев; сами числа (26/20 FPS, экспозиция,
  packet_delay) не трогал — это данные владельца, их источником назвать не могу.
- Реклассификация гейта: мультидир-pytest ушёл в heavy (код 75 — не запускался); окно запрошено отдельно.
- Первое окно (`GRANTED until ~19:25`) застряло от старого запроса — сделал `release` и повторный
  `request` (до ~20:01). Повторный heavy-прогон без таймаута задачи-обёртки.
- «Вложенный» красный `test_declarations_leak_order_independence` отдельно на HEAD не доказывал:
  его внутренние падения — те же 4 сторожа, доказанные по отдельности (класс C-20/C-145).

## Дельта поведения

| Вход | Было | Стало |
|---|---|---|
| `hikvision_dual.yaml` camera_1 | серийник-плейсхолдер, 25 FPS, экспозиция 40000 мкс, packet_delay 400, без reconnect | серийник DA1689977, 26 FPS, экспозиция 30000 мкс, packet_delay 0, reconnect (silence 3 с, интервал 2 с), source_target_fps 60 |
| `hikvision_id3013_quad.yaml`, `..._quad_hw.yaml` | 25 FPS, source_target_fps 25 | 20 FPS, source_target_fps 60 |
| `Services/camera_device/plugin_base.py` readiness | прямое `type(self).READINESS_TEXT` | getattr с запасным значением (review R6) |
| `plans/queue/ORDER.md` | без отметки о железе | отметка «задачи с железом отложены» |
| `plans/2026-11-26_device-common-base/plan.md` H7 | [PARTIAL] | [BLOCKED] (ждёт железа) |

## Находки ревью (review.md)

| Метка | Важность | Суть |
|---|---|---|
| R1 | MEDIUM | `test_stand_camera_packet_size` красный на main с c92dfa8a3 (ожидает 400, рецепты на 0) |
| R2 | MEDIUM | `_ENUM_NAMES TriggerSource`: 9→"SelfTrigger" сверяет не то, что записано; неизвестный код вернёт int |
| R3 | LOW | дубль счётчика ссылок `MvcrSdk`/`MvsSdk` |
| R4 | LOW | ветка `ident is None` в `MvcrPort.open` против не-Optional контракта |
| R5 | LOW | `source_target_fps: 60` без пояснения при 20–26 FPS камер |
| R6 | LOW | getattr с запасным значением для READINESS_TEXT |
| R7 | MEDIUM | c92dfa8a3 добавил голый `logging.getLogger` (C-106 стал с 7 местами) |
| R8 | MEDIUM | c92dfa8a3 добавил 31-й рецепт, литералы сторожей остались 30 (C-94) |

Три самых полезных: R7 (новое нарушение правила логгеров — правится одной строкой), R8 (литералы
сторожей рецептов), R2 (честная сверка enum при read-back триггера).

## Что осталось открытым / ненадёжно

- Независимого тестера и ревью не было, задача не проверена.
- Цифры FPS в комментариях рецептов остались без файла-источника (отчёт `2026-12-04_camera-fps-1gb.md`
  отсутствует) — владелец либо добавит отчёт, либо снимет числа.
- «Флейки» доказаны только 3 одиночными прогонами каждого списка; под нагрузкой массового прогона
  они красные — различие «нагрузка», а не «код», строго не доказано.
- Вложенный `test_declarations_leak_order_independence` на чистом HEAD целиком не прогонял (18 мин);
  вывод — по составу внутренних падений.
- Стенд не запускался (железа нет): reconnect-параметры и FPS-профили на приборах не проверял.
- Временное дерево `.claude/worktrees/kimi-start-clean` оставлено до конца Промта 0; удаляю после метки.
