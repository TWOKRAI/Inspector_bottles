# 01 — База

STATUS: DONE

## Что сделано

Прогнаны два слепых файла и старые тесты из приёмок К1 и К2, плюс тесты скрипта проверки
сдачи. Перед первым прогоном проверен путь импорта пакета multiprocess_framework — он внутри
рабочего дерева cam-prep:

```bash
cd .claude/worktrees/cam-prep
export PYTHONPATH="$PWD" PYTHONUTF8=1
PY="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe"
"$PY" -c "import multiprocess_framework as m; print(m.__file__)" > docs/reports/camera-prep-delegation/logs/01-env.txt 2>&1
```
```output log=01-env.txt
D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\cam-prep\multiprocess_framework\__init__.py
```

## Числа

| Прогон | Итог | Ожидание | Совпало |
|---|---|---|---|
| test_camera_stand_probe_readers.py (слепой К1) | 68 failed, 2 passed | красный | да |
| test_letter_robot_noreconn_recipe.py (слепой К2) | 4 failed, 1 passed | красный | да |
| test_camera_stand_probe.py (старый К1) | 49 passed | зелёный | да |
| test_dotted_process_name.py (сторож К2) | 39 passed | зелёный | да |
| test_unapplied_metadata_check.py (сторож К2) | 53 passed | зелёный | да |
| test_recipes_join_contract.py (сторож К2) | 103 passed | зелёный | да |
| test_save_noise_store.py (сторож К2) | 43 passed | зелёный | да |
| test_delegation_check.py (скрипт проверки) | 100 passed | зелёный | да |

Расхождений с ожиданием нет, находок нет. Два зелёных теста в слепом файле К1 — это сторожа
фильтра --plugins (в их докстрингах записано «зелёный и до реализации»); зелёный тест в слепом
файле К2 — сторож неизменности оригинала рецепта.

## Тип ошибки красных

К1: AssertionError — в отчёте пробы процессы reader_1 и reader_2 получают detect_failed и
no_camera_plugin, строки считывателя в отчёте нет (старый код блок code_reader_sdk не читает):

```output log=01-k1-readers.txt
E   AssertionError: assert ['detect_fail...gin:reader_2'] == []
E  
E     Left contains 4 more items, first extra item: 'detect_failed:reader_1'
```
```output log=01-k1-readers.txt
E   AssertionError: reader_2: строки считывателя нет, errors=['detect_failed:reader_1', 'detect_failed:reader_2', 'no_camera_plugin:reader_1', 'no_camera_plugin:reader_2']
```

К2: AssertionError — файла копии рецепта ещё нет:

```output log=01-k2-recipe.txt
E   AssertionError: нет файла рецепта: hikvision_letter_robot_noreconn.yaml
```

## Команды и вывод

Все прогоны — из корня дерева cam-prep, через гейт, с PYTHONPATH на корень дерева и
PYTHONUTF8=1:

```bash
cd .claude/worktrees/cam-prep
export PYTHONPATH="$PWD" PYTHONUTF8=1
PY="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe"
GATE="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh"
bash "$GATE" light kimi-cam "$PY" -m pytest backend_ctl/tests/test_camera_stand_probe_readers.py -q > docs/reports/camera-prep-delegation/logs/01-k1-readers.txt 2>&1
```
```output log=01-k1-readers.txt
=================== 68 failed, 2 passed, 1 warning in 3.05s ===================
```

```bash
bash "$GATE" light kimi-cam "$PY" -m pytest multiprocess_prototype/recipes/tests/test_letter_robot_noreconn_recipe.py -q > docs/reports/camera-prep-delegation/logs/01-k2-recipe.txt 2>&1
```
```output log=01-k2-recipe.txt
=================== 4 failed, 1 passed, 1 warning in 2.65s ====================
```

```bash
bash "$GATE" light kimi-cam "$PY" -m pytest backend_ctl/tests/test_camera_stand_probe.py -q > docs/reports/camera-prep-delegation/logs/01-k1-old.txt 2>&1
```
```output log=01-k1-old.txt
======================== 49 passed, 1 warning in 1.83s ========================
```

```bash
bash "$GATE" light kimi-cam "$PY" -m pytest multiprocess_framework/modules/process_manager_module/tests/test_dotted_process_name.py -q > docs/reports/camera-prep-delegation/logs/01-w-dotted.txt 2>&1
```
```output log=01-w-dotted.txt
39 passed, 1 warning in 13.19s
```

```bash
bash "$GATE" light kimi-cam "$PY" -m pytest multiprocess_framework/modules/process_manager_module/tests/test_unapplied_metadata_check.py -q > docs/reports/camera-prep-delegation/logs/01-w-unapplied.txt 2>&1
```
```output log=01-w-unapplied.txt
53 passed, 1 warning in 7.82s
```

```bash
bash "$GATE" light kimi-cam "$PY" -m pytest multiprocess_prototype/backend/tests/test_recipes_join_contract.py -q > docs/reports/camera-prep-delegation/logs/01-w-join.txt 2>&1
```
```output log=01-w-join.txt
======================= 103 passed, 1 warning in 8.48s ========================
```

```bash
bash "$GATE" light kimi-cam "$PY" -m pytest multiprocess_prototype/recipes/tests/test_save_noise_store.py -q > docs/reports/camera-prep-delegation/logs/01-w-noise.txt 2>&1
```
```output log=01-w-noise.txt
======================= 43 passed, 1 warning in 15.62s ========================
```

```bash
bash "$GATE" light kimi-cam "$PY" -m pytest scripts/tests/test_delegation_check.py -q > docs/reports/camera-prep-delegation/logs/01-delegation-check.txt 2>&1
```
```output log=01-delegation-check.txt
======================= 100 passed, 1 warning in 37.20s =======================
```

## Коммиты

Коммитов кода на этом шаге нет; отчёт и логи входят в коммит шага 1
(docs(reports): база перед реализацией К1 и К2). Хеш виден в git log после коммита — отчёт
является частью самого коммита, поэтому хеш сюда не вписан.

## Что истолковал сам

- В «старые тесты из приёмок» включил четыре файла сторожей из К2 и тесты скрипта проверки
  сдачи: в приёмках они названы, отдельной строки «старые тесты» для них в задании нет.
- Тайминги в выводе (in 3.05s и т.п.) переписаны из логов как есть; на воспроизводимость
  секунд не претендую.

## Что осталось открытым / ненадёжно

- К1 и К2 проверяются только на дублёрах (ScriptedDriver, разобранный YAML); на приборах
  (камера, считыватель ID3013) проба не запускалась — задание это запрещает.
- Форма блока считывателя в слепом тесте списана с плагина по коду (так записано в докстринге
  теста); совпадение с живым деревом состояния стендом не проверено.

## Вопросы проверяющему

- Нужно ли в следующих отчётах цитировать и строки G3/G4 (сторожа утечек из conftest) или
  достаточно итоговой строки pytest?
