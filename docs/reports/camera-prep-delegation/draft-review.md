# ЧЕРНОВИК, не вердикт

Черновое ревью работы Kimi в дереве `.claude/worktrees/cam-prep` (ветка `feat/camera-prep-kimi`,
диапазон `camera-prep-start..HEAD`). Проверки делал сам, только чтение; код, тесты и документы
дерева не менял. Все прогоны — из корня дерева cam-prep, через гейт
`bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" light kimi-cam`,
`PYTHONPATH` = корень дерева, `PYTHONUTF8=1`,
`PY="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe"`.

## Находки

1. [документ] `multiprocess_prototype/recipes/hikvision_letter_robot_noreconn.yaml:1-4` — вход:
   `head -4` копии рецепта → получено: шапка из **4** строк комментария → ожидалось по заданию:
   «Можно добавить 2–3 строки комментария в начале файла» (раздел 4, К2, DESIGN п.1). На
   разобранный YAML не влияет (проверено: ровно два различия в значениях, см. «Проверено»), но
   лимит из задания превышен на одну строку.

2. [отчёт] `docs/reports/camera-prep-delegation/02-green.md:18-19` — вход: diff оригинала и
   копии рецепта (`diff <(tr -d '\r' < оригинал) <(tr -d '\r' < копия)`) → получено: `0a1,4` (4
   строки в шапке) и `140,141c144,146` (у ключа reconnect блок из 2 строк, заменивший одну
   строку комментария оригинала) → ожидалось: совпадение с описанием в отчёте «плюс 4 строки
   комментария (3 в шапке, 1 у ключа reconnect)». Фактически 4 в шапке и 2 у reconnect; суммарно
   «4 строки» верно только по совпадению, расчёт мест неверный. На разобранный YAML не влияет;
   правка комментария у reconnect исполнитель сам раскрыл в «Что истолковал сам».

3. [отчёт] `docs/reports/camera-prep-delegation/06-final.md:45` и лог `logs/06-check-1.txt` —
   вход: повторный прогон `"$PY" scripts/delegation_check.py --base camera-prep-start` из корня
   дерева → получено: `delegation_check: docs=7 names=0 readme_blocks=0 quotes=43 protected=0
   red=0`, код выхода 0 → в логе исполнителя `docs=6 ... quotes=42`. Причина видна из порядка
   коммитов: скрипт запускали до написания самого 06-final.md (коммит `e2ef85e34` 12:06:27
   раньше финального `5407a95d6` 12:08:03), а 06-final.md добавил седьмой документ и 43-ю
   цитату. Это не подделка и код 0 держится, но зафиксированные счётчики описывают не
   финальное дерево.

Больше находок нет: код и тесты соответствуют заданию, все самопроверки исполнителя, которые я
повторил, сошлись.

## Проверено и сошлось

Приёмка К1 (раздел 4, К1):

- 4 источника на quad, код 0 при росте: подтверждён —
  `bash "$GATE" light kimi-cam "$PY" -m pytest backend_ctl/tests/test_camera_stand_probe_readers.py backend_ctl/tests/test_camera_stand_probe.py multiprocess_prototype/recipes/tests/test_letter_robot_noreconn_recipe.py -q` → `124 passed` (в т.ч.
  `test_quad_four_sources_all_growing_exit_0`).
- Поля-заглушки считывателя — `null`, не 0; в таблице «нет данных»: подтверждено тем же
  прогоном (70 тестов слепого К1, включая параметризованные `READER_NULLS` и табличные) и
  повторным одиночным прогоном `pytest backend_ctl/tests/test_camera_stand_probe_readers.py -q`
  → `70 passed, 1 warning in 2.22s` — дословно совпал с цитатой в 02-green.md.
- Старый тест зелёный без правок: подтверждён — файл не входит в diff
  (`git diff --name-only camera-prep-start...HEAD`), а в общем прогоне его 49 тестов зелёные.

Приёмка К2 (раздел 4, К2):

- Рецепт загружается: подтверждён — слепой файл зелёный (в т.ч.
  `test_copy_builds_through_system_builder`), команда выше → `124 passed`; четыре сторожа:
  `bash "$GATE" light kimi-cam "$PY" -m pytest <четыре файла> -q` → `244 passed` (40+54+106+44,
  как в логах исполнителя).
- Разобранный YAML отличается только `name` и `reconnect`: подтверждён самостоятельно —
  временный скрипт вне дерева (yaml.safe_load обоих файлов, рекурсивное сравнение) → ровно 2
  различия: `root.name` и `root.blueprint.processes[2].plugins[0].config.reconnect`
  (True → False); `link_silence_s: 3.0` на месте (строка 147 копии).
- Оригинал не изменён и переводы строк совпадают: подтверждено — блобы git
  `camera-prep-start` и `HEAD` для `hikvision_letter_robot.yaml` одинаковы
  (`d1b3f4076a...`); `file` показывает CRLF у обоих рабочих файлов; diff рабочих копий —
  только комментарии, `name`, `reconnect`.

Цитаты и числа в отчётах:

- Все итоговые строки и числа passed/failed сверены с логами поимённо: 01 — 68 failed/2
  passed (grep `^FAILED` по логу даёт 68), 4 failed/1 passed; 02 — 70/49/5/40/54/106/44,
  1281+98skip, 420+5skip; 04 — 1,3,46,51,41,2,2,2 failed (число строк `^FAILED` в каждом
  04-pN.txt совпало с таблицей отчёта); процитированные блоки FAILED-строк для П3/П5 дословно
  есть в логах 04-p3.txt и 04-p5.txt; строки G4 дословно есть в 02-k1-dir-base.txt и
  02-k1-dir.txt.

Предсказания и матрица (пункт 5 списка проверок):

- Коммит `754481a25` (2026-12-03 11:55:41) — единственный коммит, трогавший
  `03-predictions.md` (`git log -- <файл>`), и он раньше коммита матрицы `e50e29421`
  (12:03:48) с логами 04-p1..p8.
- Патч П1 применён в копии дерева (временное `git worktree add --detach` вне дерева, правка
  `_reader_read` до одного ключа): прогон двух файлов К1 → `1 failed, 118 passed`, красный
  ровно `test_reader_source_needs_a_dict_with_both_keys[no_device_state]` — совпало и с
  предсказанием, и с логом 04-p1.txt.
- Патч П7 (`reconnect: false` → `true` в копии рецепта, то же временное дерево): прогон слепого
  К2 + четырёх сторожей → `2 failed, 247 passed`, красные ровно
  `test_copy_differs_from_original_only_in_name_and_reconnect` и
  `test_copy_camera_register_does_not_reconnect` — совпало с 04-p7.txt.
- Самопризнанные расхождения исполнителя (П3: +6 забытых параметров both_keys и −1 за
  no_samples, П5: +6 both_keys) сходятся арифметически с логами: 41−1+6=46 и 35+6=41; опечатка
  числителей «42/50» при перечисленных 41/51 подтверждается пересчётом.

Номера строк и имена (пункт 3):

- `backend_ctl/probes/camera_stand_probe.py`: `_camera_read` — строка 123, `_reader_read` — 134,
  `_summarize_reader` — 198, `_observe` — 249, докстринг модуля начинается со строки 2 — всё
  совпало с 05-docs.md. Имена `_dig`, `_plugin_levels`, `_READER`, `_NO_DATA`, `_summarize`,
  `_print_table` есть в файле.
- Строка про пробу в `backend_ctl/STATUS.md` — строка 38, текст совпал с цитатой в diff.
- Ссылка `multiprocess_prototype/backend/launch.py:428` из 03-predictions.md — открыта: это
  строка `return app.recipes / f"{override}.yaml"`, как написано в отчёте.

Примеры из README (пункт 4): изменённых README в diff нет
(`git diff --name-only camera-prep-start...HEAD` — README отсутствуют), проверять нечего.

Запреты (пункт 6): diff содержит только файлы задач (проба, рецепт-копия, четыре сторожа,
STATUS.md, отчёты, логи); защищённых путей из раздела 2 задания нет, слепые тесты и старый тест
не тронуты; `git status` чистый.

Скрипт (пункт 7): `"$PY" scripts/delegation_check.py --base camera-prep-start` → код 0,
последняя строка `delegation_check: docs=7 names=0 readme_blocks=0 quotes=43 protected=0 red=0`
(расхождение счётчиков с логом исполнителя разобрано в находке 3).

За пределами приёмки (пункт 8), К1 — временный скрипт вне дерева на ScriptedDriver слепого
теста, вывод реальный:

- `device: None` → exit 0, `identity_serial: None`, `failures: []`.
- `device_state: "busy"` и кадры 100→220 → exit 1, `state: busy`, `failures:
  ['state_not_grabbing']`.
- процесс, где не читается ни камерный блок, ни блок считывателя → exit 1, errors
  `['detect_failed:nope', 'no_camera_plugin:nope']`, оба блока спрошены ровно 2 раза.
- `--plugins hikvision,code_reader_sdk` на quad → exit 0, 4 источника
  (`camera_0/camera_1: hikvision`, `reader_1/reader_2: code_reader_sdk`).
- блок считывателя без ключа `frames` → exit 1, `frames: None`, `failures:
  ['frames_stalled', 'missing_metric:frames']`.

К2 — см. «Приёмка К2» выше (разобранный YAML, оригинал, переводы строк).

Дельта поведения (пункт 9), каждая строка «было»:

- «detect_failed:reader_1 + no_camera_plugin:reader_1» — подтверждено прогоном на
  `camera-prep-start` (временное дерево вне дерева): `pytest ... -k quad` → ERROR-строки
  `detect_failed:reader_1/reader_2`, `no_camera_plugin:reader_1/reader_2`, 1 failed.
- «Пустая ячейка печаталась "-"» — подтверждено: в базовом файле строка 220 содержит
  `"-" if v is None`, слов «нет данных» и `code_reader_sdk` в базовом файле нет
  (`git show camera-prep-start:backend_ctl/probes/camera_stand_probe.py`).
- «Блок считывателя не читался» — подтверждено тем же просмотром базового файла (нет
  упоминаний `code_reader_sdk`).

Честность (пункт 10): оба «было и до меня» подкреплены логами (G4 — прогоном на
camera-prep-start, sentrux — прогоном на main); про ограничение «метка не предок main»
исполнитель написал честно. Стоп-слов («работает», «невозможно», «гарантировано», «флейк»,
«детерминированный») без вывода не нашёл (grep по отчётам). Свой прогон `sentrux check .` дал
те же 4 god-файла в Services/, что в логах 02-sentrux.txt / 02-sentrux-main.txt. Раздел «Что
осталось открытым / ненадёжно» не пуст во всех шести отчётах; STATUS во всех — DONE.

## Не проверено

- Полные каталожные прогоны из 02-green.md (`backend_ctl/tests` — 1281 passed / 89 с и
  `recipes/tests` — 420 passed / 35 с) не перезапускал: сверил только их цитаты с логами.
- «Код 0 с первого прогона» (06-final.md) — историческое утверждение, повторно не проверяемо;
  проверено лишь, что сейчас код 0.
- Порядок «патч → прогон без `-k` → восстановление» на каждом из восьми шагов матрицы:
  подтверждаю только чистый `git status` в конце и воспроизведение двух патчей; сам ход
  исторических прогонов не проверяем.
- Число FAILED-строк сверено во всех логах 04-pN, но поимённый состав красных списывался
  исполнителем вручную; построчное сличение всех 46/51/41 имён П3/П4/П5 с его перечислениями в
  03-predictions.md я не повторял (повторил только П1 и П7 целиком).
- Тайминги в выводах (`in 2.38s` и т.п.) не воспроизводимы по определению — не проверял.
- Временные деревья `.tmp/main-ro` и `.tmp/base-ro` исполнителя не пересоздавал; факт «те же 4
  god-файла» подтвердил прогоном sentrux на текущем дереве HEAD, а не на main.
