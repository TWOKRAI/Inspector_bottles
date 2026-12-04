# 04 — Матрица патчей

STATUS: DONE

Каждый патч применялся к закоммиченному коду по одному, прогон — те же файлы без -k, после
каждого файл восстановлен (git checkout -- <путь>). Предсказания — 03-predictions.md (коммит
754481a25, до первого прогона матрицы).

## Сводная таблица «предсказано / получено»

| Патч | Предсказано красных | Получено красных | Совпадение поимённо |
|---|---|---|---|
| П1 признак (оба ключа) | 1 | 1 | да |
| П2 «нет данных» вместо 0 | 3 | 3 | да |
| П3 device_state != "running" | 42 (перечислено 41) | 46 | нет: 2 расхождения по составу + опечатка в числе |
| П4 опрос считывателя без уровней | 50 (перечислено 51) | 51 | состав совпал, опечатка в числе |
| П5 detect_failed при двух неудачах | 35 | 41 | нет: 1 расхождение по составу |
| П6 фильтр --plugins | 2 | 2 | да |
| П7 reconnect: false | 2 | 2 | да |
| П8 name копии | 2 | 2 | да |

Полученные списки красных — из логов 04-p1.txt … 04-p8.txt (строки FAILED). Итоговые строки
прогонов:

```output log=04-p1.txt
================== 1 failed, 118 passed, 1 warning in 3.21s ===================
```
```output log=04-p2.txt
================== 3 failed, 116 passed, 1 warning in 3.17s ===================
```
```output log=04-p3.txt
================== 46 failed, 73 passed, 1 warning in 3.55s ===================
```
```output log=04-p4.txt
================== 51 failed, 68 passed, 1 warning in 4.15s ===================
```
```output log=04-p5.txt
================== 41 failed, 78 passed, 1 warning in 4.22s ===================
```
```output log=04-p6.txt
================== 2 failed, 117 passed, 1 warning in 3.17s ===================
```
```output log=04-p7.txt
================== 2 failed, 247 passed, 1 warning in 25.86s ==================
```
```output log=04-p8.txt
================== 2 failed, 247 passed, 1 warning in 26.92s ==================
```

## Находки (несовпадения предсказания и прогона)

Все три несовпадения — мои ошибки предсказания, а не эквивалентность патча и не слабость
теста: каждый патч покрасил тесты своего свойства (П3 — 46 тестов при однострочной правке).
Тесты не правились.

1. П3: test_reader_failure_codes[no_samples] предсказан красным, получен зелёный. Причина:
   в сценарии no_samples оба такта неудачны, образцов нет, проверка device_state не
   выполняется — лишней причины state_not_grabbing не возникает. Этот же случай в П4 я
   разобрал верно, а в П3 упустил.
2. П3 и П5: test_reader_source_needs_a_dict_with_both_keys (все 6 параметров) предсказаны
   зелёными, получены красные. Причина в обоих случаях одна: я смотрел только на процесс
   reader_1 из сценария и забыл про контрольную строку reader_2 того же прогона. В П3 она
   получает ложный state_not_grabbing (её device_state "running" != "grabbing"), в П5 —
   лишний detect_failed:reader_2 (её камерное чтение по сценарию неудачно). Строки лога:

```output log=04-p3.txt
FAILED backend_ctl/tests/test_camera_stand_probe_readers.py::test_reader_source_needs_a_dict_with_both_keys[no_device_held]
FAILED backend_ctl/tests/test_camera_stand_probe_readers.py::test_reader_source_needs_a_dict_with_both_keys[no_device_state]
FAILED backend_ctl/tests/test_camera_stand_probe_readers.py::test_reader_source_needs_a_dict_with_both_keys[string]
FAILED backend_ctl/tests/test_camera_stand_probe_readers.py::test_reader_source_needs_a_dict_with_both_keys[list]
FAILED backend_ctl/tests/test_camera_stand_probe_readers.py::test_reader_source_needs_a_dict_with_both_keys[none]
FAILED backend_ctl/tests/test_camera_stand_probe_readers.py::test_reader_source_needs_a_dict_with_both_keys[state_error]
```
```output log=04-p5.txt
FAILED backend_ctl/tests/test_camera_stand_probe_readers.py::test_reader_source_needs_a_dict_with_both_keys[no_device_held]
FAILED backend_ctl/tests/test_camera_stand_probe_readers.py::test_reader_source_needs_a_dict_with_both_keys[no_device_state]
FAILED backend_ctl/tests/test_camera_stand_probe_readers.py::test_reader_source_needs_a_dict_with_both_keys[string]
FAILED backend_ctl/tests/test_camera_stand_probe_readers.py::test_reader_source_needs_a_dict_with_both_keys[list]
FAILED backend_ctl/tests/test_camera_stand_probe_readers.py::test_reader_source_needs_a_dict_with_both_keys[none]
FAILED backend_ctl/tests/test_camera_stand_probe_readers.py::test_reader_source_needs_a_dict_with_both_keys[state_error]
```

3. П3 и П4: опечатка в числителе («42» при перечисленных 41, «50» при перечисленных 51);
   перечисленные списки в П4 совпали с прогоном поимённо целиком, в П3 — с поправкой на
   находки 1 и 2.

Побочное наблюдение (не находка): контрольная строка reader_2 в тесте признака ловит оба
соседних свойства (П3, П5) — тест оказался сильнее, чем требовал его собственный сюжет.

## Команды

Каждый прогон — из корня дерева cam-prep, через гейт, один pytest-процесс на файлы приёмки
(для К1 — оба файла пробы, для К2 — слепой К2 и четыре сторожа), после прогона восстановление:

```bash
cd .claude/worktrees/cam-prep
export PYTHONPATH="$PWD" PYTHONUTF8=1
PY="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe"
GATE="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh"
bash "$GATE" light kimi-cam "$PY" -m pytest backend_ctl/tests/test_camera_stand_probe_readers.py backend_ctl/tests/test_camera_stand_probe.py -q > docs/reports/camera-prep-delegation/logs/04-pN.txt 2>&1
git checkout -- backend_ctl/probes/camera_stand_probe.py
```
```bash
bash "$GATE" light kimi-cam "$PY" -m pytest multiprocess_prototype/recipes/tests/test_letter_robot_noreconn_recipe.py multiprocess_framework/modules/process_manager_module/tests/test_dotted_process_name.py multiprocess_framework/modules/process_manager_module/tests/test_unapplied_metadata_check.py multiprocess_prototype/backend/tests/test_recipes_join_contract.py multiprocess_prototype/recipes/tests/test_save_noise_store.py -q > docs/reports/camera-prep-delegation/logs/04-pN.txt 2>&1
git checkout -- multiprocess_prototype/recipes/hikvision_letter_robot_noreconn.yaml
```

(04-pN.txt — по одному логу на патч, N = 1..8; команды идентичны, менялся только патч.)

Контрольный прогон после восстановления всех файлов и чистый git status:

```bash
bash "$GATE" light kimi-cam "$PY" -m pytest backend_ctl/tests/test_camera_stand_probe_readers.py backend_ctl/tests/test_camera_stand_probe.py multiprocess_prototype/recipes/tests/test_letter_robot_noreconn_recipe.py -q > docs/reports/camera-prep-delegation/logs/04-clean.txt 2>&1
git status --short
```
```output log=04-clean.txt
======================= 124 passed, 1 warning in 7.15s ========================
```

git status --short после всех восстановлений пуст (вывод выше команде нечего показать —
пустой вывод; последняя проверка выполнена после контрольного прогона).

## Коммиты

Только этот отчёт и логи (коммит шага 4; хеш в git log). Код на этом шаге не менялся: все
патчи откачены, diff к коммиту de35eefe4/f95d368a1 нулевой.

## Что истолковал сам

- Порядок FAILED-строк в логе использовал как «полученный список»; поимённое сравнение делал
  множествами (порядок не считал расхождением).

## Что осталось открытым / ненадёжно

- Матрица гонялась на дублёрах; на приборах проба не запускалась.
- Поимённое сравнение в П3/П4/П5 делал вручную по FAILED-строкам; ошибка сличения возможна
  там же, где уже были ошибки предсказания. Счётчики сверены с итоговыми строками pytest.

## Вопросы проверяющему

- Находки 1–2 — это «тест сильнее предсказания», тесты не трогал. Достаточно ли такого разбора
  или нужен отдельный патч, доказывающий силу контрольной строки reader_2?
