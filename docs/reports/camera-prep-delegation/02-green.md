# 02 — Реализация К1 и К2

STATUS: DONE

## Что сделано

К1. Проба backend_ctl/probes/camera_stand_probe.py читает и считыватели ID3013: источник —
блок processes.<p>.state.code_reader_sdk (удачный state.get, значение — dict с ключами
device_held и device_state), имя строки code_reader_sdk. Камерное чтение делается всегда;
detect_failed — только когда неудачны оба чтения; непроведённое чтение (фильтр --plugins без
имени считывателя) не в счёт. Числа frames/errors/dropped — из блока, state — device_state,
identity_serial — device["serial"] (device: None → null). Неотдаваемые считывателем поля —
null в JSON, не 0; fps из разности кадров не вычисляется. Пустое значение в таблице — словами
«нет данных» во всех строках. Докстринг модуля дополнен.

К2. multiprocess_prototype/recipes/hikvision_letter_robot_noreconn.yaml — копия оригинала
файлом (cp, переводы строк сохранены); отличия в значениях ровно два: name и reconnect: false
у камеры camera_0; прирост комментариев +4 строки: 3 новые строки в шапке и 2 строки у ключа
reconnect вместо одной строки оригинала (прирост +1). В app.yaml не
прописан, оригинал не менялся. Четыре сторожа обновлены (счётчики 29 → 30, записи копии в
таблицах collector'ов, докстринги). Правка шага 7: шапка сокращена с четырёх строк до трёх
по находке 1 чернового ревью (07-draft-fixes.md), здесь приведено конечное состояние.

## Коммиты

- f95d368a1 feat(recipes): копия hikvision_letter_robot без переподключения (H6) — К2
- de35eefe4 feat(probes): проба стенда камер читает и считыватели code_reader_sdk — К1
- отчёт и логи шага — отдельным коммитом документов (хеш в git log)

## Дельта поведения (вход / было / стало)

| Вход | Было (база) | Стало |
|---|---|---|
| Процесс только со считывателем (reader_1, камерных плагинов нет) | detect_failed:reader_1 + no_camera_plugin:reader_1, код 1 (цитата из 01-k1-readers.txt в 01-baseline.md) | строка code_reader_sdk с числами прибора, код 0 при росте frames |
| Ячейка таблицы со значением None (нет fps, нет link_outages, строка считывателя) | «-» | «нет данных» во всех строках |
| Процесс без считывателя (camera_0) | блок считывателя не читался | блок читается 2 раза (определение в начале и в конце), источник не заводится |

«Стало» для первых двух строк — из прогона вне приёмки (ниже), строка таблицы считывателя:

```output log=02-k1-extra.txt
reader_1  code_reader_sdk  2        0             нет данных  нет данных  220     0        0       running  нет данных  нет данных    ok
```

Принятая дыра (названа по требованию задания): если в конце прогона камерное чтение процесса
удачно, а чтение считывателя нет — ошибки detect_failed не будет (чтение считывателя при этом
проводилось). Дыра осознанная: правило «оба» нужно, чтобы у процесса только со считывателем не
было ложной ошибки; обратная сторона — такой отказ считывателя в конце прогона проходит молча.

## Приёмка К1

```bash
cd .claude/worktrees/cam-prep
export PYTHONPATH="$PWD" PYTHONUTF8=1
PY="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe"
GATE="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh"
bash "$GATE" light kimi-cam "$PY" -m pytest backend_ctl/tests/test_camera_stand_probe_readers.py -q > docs/reports/camera-prep-delegation/logs/02-k1-readers.txt 2>&1
```
```output log=02-k1-readers.txt
======================== 70 passed, 1 warning in 2.38s ========================
```

Старый тест без правок зелёный:

```bash
bash "$GATE" light kimi-cam "$PY" -m pytest backend_ctl/tests/test_camera_stand_probe.py -q > docs/reports/camera-prep-delegation/logs/02-k1-old.txt 2>&1
```
```output log=02-k1-old.txt
======================== 49 passed, 1 warning in 1.55s ========================
```

Весь каталог backend_ctl/tests (страховка от потерянных пользователей убранной функции
определения набора; grep по дереву других пользователей не нашёл):

```bash
bash "$GATE" medium kimi-cam "$PY" -m pytest backend_ctl/tests -q > docs/reports/camera-prep-delegation/logs/02-k1-dir.txt 2>&1
```
```output log=02-k1-dir.txt
=========== 1281 passed, 98 skipped, 1 warning in 89.24s (0:01:29) ============
```

В этом прогоне сторож G4 показал 1 поток без scope path в тесте test_overview.py
(aggregation-window-timer). Это было и до меня: тот же прогон на метке camera-prep-start во
временном дереве .tmp/base-ro (снят после прогона) дал ту же строку и тот же тест:

```bash
git worktree add --detach .tmp/base-ro camera-prep-start
cd .tmp/base-ro
export PYTHONPATH="$PWD" PYTHONUTF8=1
bash "$GATE" medium kimi-cam "$PY" -m pytest backend_ctl/tests -q > ../../docs/reports/camera-prep-delegation/logs/02-k1-dir-base.txt 2>&1
```
```output log=02-k1-dir-base.txt
G4 threads without scope path: 1
  backend_ctl/tests/test_overview.py::TestObservabilitySilence::test_all_three_fresh_planes_are_silent_for_real :: aggregation-window-timer
```
```output log=02-k1-dir.txt
G4 threads without scope path: 1
  backend_ctl/tests/test_overview.py::TestObservabilitySilence::test_all_three_fresh_planes_are_silent_for_real :: aggregation-window-timer
```

Черновик строки для plans/queue/defects.md (вносит проверяющий): «G4: поток
aggregation-window-timer без scope path после backend_ctl/tests/test_overview.py (прогон
каталога backend_ctl/tests); команда выше; есть и на базе ветки (метка camera-prep-start,
прогон во временном дереве) — то есть не от правок К1». Метка camera-prep-start не является
предком main (проверено git merge-base --is-ancestor), поэтому про main тут не утверждаю.

## Приёмка К2

```bash
bash "$GATE" light kimi-cam "$PY" -m pytest multiprocess_prototype/recipes/tests/test_letter_robot_noreconn_recipe.py -q > docs/reports/camera-prep-delegation/logs/02-k2-recipe.txt 2>&1
```
```output log=02-k2-recipe.txt
======================== 5 passed, 1 warning in 6.37s =========================
```

Четыре файла сторожей:

```bash
bash "$GATE" light kimi-cam "$PY" -m pytest multiprocess_framework/modules/process_manager_module/tests/test_dotted_process_name.py -q > docs/reports/camera-prep-delegation/logs/02-w-dotted.txt 2>&1
```
```output log=02-w-dotted.txt
40 passed, 1 warning in 6.17s
```
```bash
bash "$GATE" light kimi-cam "$PY" -m pytest multiprocess_framework/modules/process_manager_module/tests/test_unapplied_metadata_check.py -q > docs/reports/camera-prep-delegation/logs/02-w-unapplied.txt 2>&1
```
```output log=02-w-unapplied.txt
54 passed, 1 warning in 7.49s
```
```bash
bash "$GATE" light kimi-cam "$PY" -m pytest multiprocess_prototype/backend/tests/test_recipes_join_contract.py -q > docs/reports/camera-prep-delegation/logs/02-w-join.txt 2>&1
```
```output log=02-w-join.txt
======================= 106 passed, 1 warning in 8.46s ========================
```
```bash
bash "$GATE" light kimi-cam "$PY" -m pytest multiprocess_prototype/recipes/tests/test_save_noise_store.py -q > docs/reports/camera-prep-delegation/logs/02-w-noise.txt 2>&1
```
```output log=02-w-noise.txt
======================= 44 passed, 1 warning in 14.04s ========================
```

Весь каталог тестов рецептов (страховка: другие сторожа набора рецептов; grep по дереву
других литералов-счётчиков 29 не нашёл):

```bash
bash "$GATE" medium kimi-cam "$PY" -m pytest multiprocess_prototype/recipes/tests -q > docs/reports/camera-prep-delegation/logs/02-k2-dir.txt 2>&1
```
```output log=02-k2-dir.txt
================= 420 passed, 5 skipped, 1 warning in 34.91s ==================
```

## Линтеры и валидаторы

```bash
"$PY" -m ruff check backend_ctl/probes/camera_stand_probe.py multiprocess_prototype/recipes/tests/test_save_noise_store.py multiprocess_prototype/backend/tests/test_recipes_join_contract.py multiprocess_framework/modules/process_manager_module/tests/test_dotted_process_name.py multiprocess_framework/modules/process_manager_module/tests/test_unapplied_metadata_check.py
"$PY" -m ruff format --check backend_ctl/probes/camera_stand_probe.py multiprocess_prototype/recipes/tests/test_save_noise_store.py multiprocess_prototype/backend/tests/test_recipes_join_contract.py multiprocess_framework/modules/process_manager_module/tests/test_dotted_process_name.py multiprocess_framework/modules/process_manager_module/tests/test_unapplied_metadata_check.py
```
```output log=02-ruff.txt
All checks passed!
5 files already formatted
```

```bash
bash "$GATE" light kimi-cam "$PY" scripts/validate.py > docs/reports/camera-prep-delegation/logs/02-validate.txt 2>&1
```
```output log=02-validate.txt
  Ошибок нет!
  Предупреждений нет!
```

sentrux доступен, но даёт 1 нарушение (4 god-файла в Services/). Это было и до меня: тот же
прогон во временном дереве main (.tmp/main-ro, снят после прогона) дал те же 4 файла; мой
дифф Services/ не касается:

```bash
sentrux check . > docs/reports/camera-prep-delegation/logs/02-sentrux.txt 2>&1
```
```output log=02-sentrux.txt
✗ [Error] no_god_files: 4 god file(s) found (fan-out > 15)
    Services/journal/tests/test_command_origin.py (fan-out=17)
    Services/device_hub/tests/test_r2s1d_hazards.py (fan-out=17)
    Services/device_hub/drivers/robot_driver_v2/ops.py (fan-out=17)
    Services/device_hub/drivers/robot_driver_v2/driver.py (fan-out=16)
```
```bash
git worktree add --detach .tmp/main-ro main
cd .tmp/main-ro
sentrux check . > ../../docs/reports/camera-prep-delegation/logs/02-sentrux-main.txt 2>&1
```
```output log=02-sentrux-main.txt
✗ [Error] no_god_files: 4 god file(s) found (fan-out > 15)
    Services/journal/tests/test_command_origin.py (fan-out=17)
    Services/device_hub/drivers/robot_driver_v2/ops.py (fan-out=17)
    Services/device_hub/tests/test_r2s1d_hazards.py (fan-out=17)
    Services/device_hub/drivers/robot_driver_v2/driver.py (fan-out=16)
```

Черновик строки для defects.md не прилагаю: находка архитектурного сторожа, не теста, и она в
защищённом от этой пачки Services/ — по заданию такие дефекты описываются в отчёте (что и
сделано), владельцу решать, нужна ли строка реестра.

## Проверки за пределами приёмки (правило 5)

Временный скрипт (удалён после прогона) на дублёре из слепого теста; входы, которых в приёмке
нет: E1 — device без ключа serial; E2 — frames строкой; E3 — device_held False в середине
прогона (источник не должен теряться):

```bash
bash "$GATE" light kimi-cam "$PY" _tmp_extra_probe.py > docs/reports/camera-prep-delegation/logs/02-k1-extra.txt 2>&1
```
```output log=02-k1-extra.txt
E1 exit: 0
E1 identity_serial: None
E1 failures: []
```
```output log=02-k1-extra.txt
E2 exit: 1
E2 failures: ['frames_stalled', 'missing_metric:frames']
E2 frames: None
```
```output log=02-k1-extra.txt
E3 exit: 0
E3 samples: 2 failures: []
```

## Что истолковал сам

- «Чтение считывателя удачно» для правила detect_failed считаю по ответу state.get
  (status ok), даже если значение не dict с двумя ключами: опрос состоялся, источник не
  найден — это разные события. В слепых тестах этот случай всегда прикрыт удачным камерным
  чтением, поэтому различие тестами не закреплено.
- Для процесса без камерных плагинов introspect.telemetry не вызываю (задание оставляло на
  моё усмотрение): уровни нужны только камерным строкам.
- Если посреди прогона блок считывателя читается, но теряет ключи-признаки, такт считаю
  неудачным опросом (failed_poll), а не «источник пропал».
- Комментарий у ключа reconnect в копии рецепта поправил под reconnect: false — иначе он
  описывал поведение оригинала. На разобранный YAML комментарии не влияют.
- Копию рецепта сделал командой cp (переводы строк CRLF оригинала сохранены), правки —
  точечные.

## Что осталось открытым / ненадёжно

- К1 проверена только на дублёрах (ScriptedDriver без сокета), на приборах (камеры,
  считыватели ID3013) проба не запускалась — задание это запрещает. Форма блока считывателя
  списана с кода плагина, живым деревом состояния не подтверждена.
- Нарушение sentrux (4 god-файла в Services/) и находка G4 в test_overview.py существуют и
  на main/базе; я их не создавал и не исправлял (Services/ вне пачки).
- Код 75 гейта на этой машине при моих прогонах не встречался; все цитаты — из реальных
  прогонов.

## Вопросы проверяющему

- Мою трактовку «чтение удачно = state.get ответил ok» для detect_failed подтвердить или
  перевернуть (state.get ok + не-dict считать неудачей чтения)?
- Строку про god-файлы Services/ вносить в defects.md или это вне реестра тестовых находок?
