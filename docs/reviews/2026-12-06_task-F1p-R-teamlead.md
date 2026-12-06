# F1p-R — отчёт исполнителя (teamlead)

Ветка `feat/f1pr-impl` (дерево `.claude/worktrees/f1pr-dev`), основа `84f248c10`. Задание:
`plans/2026-11-30_device-signal-foundation/tasks/F1p-R.md` (дерево review-servo-f1).

## Коммиты

| SHA | Что |
|---|---|
| `0063f990b` | слепые приёмки `cd337bc97` без правок (R1–R19, H1–H6) |
| `e63c01525` | реализация: `hold/release/held`, `preempt_on_pause()`, такт П-ПАУЗА ред. 2, `pause_uncommitted` |
| `b322c81eb` | хазард-тесты автора (2 файла, FILES п.12) |
| `c822c15b4` | ADR-PM-071 ред. 2 (с остатками (а), (б)), ADR-WRK-005 «Дополнение (F1p-R)» |
| `2983d0944` | `Pre:`/`Post:` новых членов протоколов (atlas `PRE_POST_MISSING`) |

## Импорт из дерева

`python -c "import multiprocess_framework as m; print(m.__file__)"` (cwd = корень f1pr-dev, тот же `PYTHONPATH`) →
`D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\f1pr-dev\multiprocess_framework\__init__.py`.

## Красное на старом коде (`0063f990b` = 84f248c10 + слепые файлы)

Лог `docs/reports/kimi-2026-12-04/servo/logs/f1pr-red-old-code.txt`: **18 failed, 7 passed**. Набор совпал с брифом:
красные R4, R5, R8–R12, R14, R15, R17–R19, H1–H6; зелёные R1–R3, R6, R7, R13, R16.
Упавшие проверки: H1–H6 — `AttributeError: 'KeyedExecutor' object has no attribute 'hold'`; R5, R14 — `KeyError: 'held'`;
R12 — `после 1-го такта причины нет: []` (сбой перечня на старом коде: `preempt_on_pause` нет, старый код идёт через
`describe()` и подмену не видит); R15 — `aux.hold ни разу не вызван`; R8, R10 — ответ `{'status': 'ok'}` вместо
`preempted`; R9 — `1.203 < 0.3` (сосед ждал барьер); R11 — `resume_calls == 0`; R17 — нет причины упавшего `resume()`;
R18 — `pause()` 1 раз вместо 2; R4 — стенд: нет наблюдений у 1,6 с (старый проход держал такт до 1,8 с).

## Зелёное

- Слепые 25 литералов, два прогона подряд (`light`): `f1pr-green-blind-run1.txt` — **25 passed in 32.90s**,
  `f1pr-green-blind-run2.txt` — **25 passed in 32.97s**. `git diff cd337bc97 HEAD -- <оба слепых файла> | wc -l` → `0`.
- Регрессия раздела TESTS + хазард-файлы (`test_run_watcher.py`, `test_run_watcher_hazards.py`, `test_preempt_stop.py`,
  `test_pause_preempt_hazards.py`, `test_keyed_executor_hold_hazards.py`; `classify` → `light`): `f1pr-tests-section-regress.txt`
  — **92 passed in 9.11s**.
- `worker_module/tests`, `command_module/tests`, `process_module/tests` целиком: **NO WINDOW** — `medium` на учётном пути,
  попытка без окна → exit 75 (`NO WINDOW — skipped`). Окно `heavy` было в очереди (`QUEUED position 1`) за окном journal до ~04:13; запрос снят при сдаче (`release`), чтобы окно не осталось без хозяина.

## Хазард-тесты (FILES п.12)

- `worker_module/tests/test_keyed_executor_hold_hazards.py` (4): гонка N2 — подача в очередь и на месте против `hold()`;
  окно гонки открыто детерминированно (флаг — свойство подкласса: первое чтение на потоке подачи запускает `hold()` в
  другом потоке и ждёт 0,3 с; под замком `hold()` ждёт, вне замка — возвращается, и запись исполняется после него);
  повторная подача из `reply` снятой при закрытом приёме; `hold/release` после `shutdown`.
- `process_module/tests/test_pause_preempt_hazards.py` (4): одна ERROR на серию сбоев перечня и `hold` (только тип,
  текст исключения в лог не попадает; новая серия — после такта без сбоя); `release()` всем до первого `resume()`,
  сбой `release()` одного не держит соседа; при `_stopping` ни `release()`, ни `resume()`.

## Инъекции

Предсказания записаны до прогона: `docs/reports/kimi-2026-12-04/servo/logs/f1pr-injections-predicted.txt` (J1–J14 из
задания, J15–J17 — свои на хазард-тесты). Прогонщик: `logs/f1pr-inject.py.txt` (якоря всех 17 проверены сухим ходом:
каждый найден ровно нужное число раз). **Матрица НЕ прогнана: NO WINDOW** (матрица — `heavy`).
Запуск, когда окно дано (из корня f1pr-dev):
`PYTHONUTF8=1 PYTHONPATH=<f1pr-dev> <M>/.venv/Scripts/python.exe logs/f1pr-inject.py.txt J1,...,J17 <M>/scripts/machine_gate.sh claude-servo-f1pr <M>/.venv/Scripts/python.exe docs/reports/kimi-2026-12-04/servo/logs`
(путь к файлу — полный; скрипт сам откатывает каждую правку `git checkout`).

## Статика

- ruff: pre-commit (`ruff`, `ruff format`) прошёл на всех 5 коммитах; `ruff check -q` по изменённым файлам — пусто.
- `python -m scripts.atlas check --base 84f248c10`: **1 new blocking** — `REF_TO_MISSING commit:0063f990b
  device-signal-foundation#F1p-R` (трейлер `Task:` моего первого коммита: в `plan.md` этой ветки задачи F1p-R нет).
  Переписать историю не дали (классификатор запретил `filter-branch`). `PRE_POST_MISSING` ×5 закрыты коммитом `2983d0944`.
- `sentrux check .` (`f1pr-sentrux-head.txt`): 1 нарушение `no_god_files` — 4 файла `Services/device_hub/...`,
  `Services/journal/tests/...`; `git diff 84f248c10 HEAD -- Services/` пуст → нарушение есть и на основе, новых нет.
- `python -m scripts.sync` — exit 0, перегенерировать нечего; `scripts/validate.py` — «Ошибок нет».

## Что я истолковал, а не выполнил дословно

1. Ветка «событие взведено» прекращает такт, если событие снова снято (`_resume_tick`), — и у процесса без меченых: там
   прежде такой такт сразу паузил остальных `commit=True`; теперь — следующим тактом (+0,05 с). Записано в ADR-PM-071 п.6.
2. `release()`, бросивший исключение: ERROR (только тип), исполнитель снимается со списка, повтора нет.
3. Серию ERROR сбоя перечня/`hold` кончает только такт, где перечень и все `hold` прошли (в т.ч. перечень вернул `[]`);
   смена цели на «работу» серию не кончает (буква задания).
4. Такт без занятости, где не все `due` стали `PAUSED` (повтор хука ещё не наступил): `_pause_since` не сбрасывается
   (буква псевдокода).
5. TESTS задания помечен `medium`; `classify` даёт `light` (файлы) — запущен как `light`; каталоги — `medium`, без окна.
6. pre-commit `trailing-whitespace` переписал пробелы в 38 строках `ARCHITECTURE.md` (только пробелы в концах строк).

## Что осталось открытым / ненадёжным

- Матрица 17 инъекций и три каталога тестов не прогнаны (NO WINDOW): совпадение предсказаний не доказано.
- `REF_TO_MISSING` atlas из-за трейлера `Task: device-signal-foundation#F1p-R` — решает лид (план или переписывание).
- Хазард-тест N2 опирается на имя атрибута `_held` (свойство подкласса): переименование атрибута сделает тест
  «стенд: чтение флага не перехвачено» — красным, не ложнозелёным.
- `release_paused()` (отказ воркера `run_watch`) не открывает приём и не зовёт `resume()` плагинам с `pause_uncommitted`:
  вне псевдокода; при отказе воркера `hold` не вызывается, поэтому сегодня безопасно.
- Литералы шли под нагрузкой соседних окон (journal `heavy`); оба прогона зелёные, перепроверка красных не понадобилась.

## После ревью (этап 5, CHANGES REQUESTED)

Изменено (`f6e215e59` — код, хазард-тесты, прогонщик; следующий коммит — доки и этот раздел):
1. `_release_held()` первым проверяет `_stopping`: `request_stop()` изнутри `pause()` на незанятом подтверждающем такте
   больше не открывает приём. Тест `test_stop_requested_inside_confirming_pause_keeps_intake_closed` (настоящие
   `ExecutorManager`/`KeyedExecutor`): `held` остаётся `True`, команда получает `preempted`, не исполняется.
2. Трактовка (2) отменена: бросивший `release()` остаётся в `_pause_held`, повторяется каждым тактом-точкой открытия,
   одна ERROR на серию (только тип), серия кончается, когда открыты все. Тест
   `test_failed_release_is_retried_every_tick_with_one_error_per_series`; из теста порядка убрана проверка «повтора нет»
   (прежняя строка около :210). Слепые тесты не тронуты.
3. ADR-PM-071: старые п.1 и п.4 помечены заменёнными редакцией 2; ред. 2 п.4 — охранник `_stopping` и повтор
   `release()`; остаток (в) «по пробе ревьюера» о задержке `pause()` при двух плагинах. `worker_module/README.md`:
   `hold()`/`release()`/`held`, `preempt_on_pause()`, ключ `held` в `describe()`, фраза про защиту СТОП заменена.

Красное -> зелёное (`light`, сессия `claude-servo-f1pr-fix`):
- на `1bd2aaa26` (код без правки, новые тесты): `logs/f1pr-fix-red.txt` — **2 failed, 4 passed in 1.55s**
  (`бросивший release() не повторяется на следующих тактах`; `приём открыт после request_stop() внутри такта`);
- после правки: слепые + хазард + регрессия TESTS (7 файлов) — `logs/f1pr-fix-green.txt` — **119 passed in 41.55s**.

Прогонщик: J13 в новой редакции (release в ветке `_stopping` + снят охранник), J18, J19; сухой ход — 19 инъекций,
`mismatches 0`. Предсказания лида дописаны отдельным разделом до прогона.

После матрицы (дерево во время матрицы не правлю): таблица «инъекция | предсказано | наблюдено | совпало» по
`logs/f1pr-inj-J*.txt` и прогоны трёх каталогов — делает скрипт лида; запись итогов в этот отчёт — после него.

## Итоги матрицы и каталогов (лид, 2026-12-06, 90cc3cbcb)

Первый заход матрицы не дал ни одного результата: `subprocess` из Python нашёл WSL-`bash` (`System32`), а не Git Bash
(`logs/f1pr-inj-summary-run1-wsl-bash-failed.txt`). Второй заход — прогонщик с полным путём
(`logs/f1pr-inject-fixed.py.txt`), одно окно, 19 инъекций по 4 файла (35 тестов), `git diff` после матрицы пуст.

| Инъекция | Предсказано (слепые) | Наблюдено | Итог |
|---|---|---|---|
| J1 | R8, R10, R19, H1 | те же + 4 хазард-теста | совпало |
| J2 | R9, R11, R14, R15 | те же + 2 хазард-теста | совпало |
| J3 | R1–R4, R6–R9, R12, R17, R18 | то же + **R14** + 3 хазард-теста | предсказание узко: лишний красный R14 |
| J4 | R9, R11, R14, R17 | те же + 2 хазард-теста | совпало |
| J5 | R12 | R12 | совпало |
| J6 | R1–R4, R6–R9, R11, R12, R14, R17, R18 | то же + **R10, R19** + 3 хазард-теста | предсказание узко: лишние R10, R19 |
| J7 | R8, R10, R19 | те же + **R14, R15** + 3 хазард-теста | предсказание узко: лишние R14, R15 |
| J8 | R14 | R14 | совпало |
| J9 | R15 | R15 | совпало |
| J10 | R16 | R16 | совпало |
| J11 | R17 | R17 | совпало |
| J12 | R18 | R18 | совпало |
| J13 (ред. 2) | R19 + 2 хазард-теста | R19 + `stopping_process_neither_releases_nor_resumes` + `stop_requested_inside_confirming_pause_keeps_intake_closed` | совпало |
| J14 | H6 | H6 + 2 хазард-теста | совпало |
| J15 | 2 хазард-теста, слепых нет | 2 хазард-теста + **H6** | предсказание узко: лишний слепой H6 |
| J16 | 2 хазард-теста | те же | совпало |
| J17 | 1 хазард-тест | тот же | совпало |
| J18 | 1 хазард-тест | тот же | совпало |
| J19 | 1 хазард-тест | тот же | совпало |

Вывод: все 19 поломок краснеют, наблюдённое всегда включает предсказанное; четыре расхождения (J3, J6, J7, J15) — лишние
красные, то есть предсказания лида были уже, чем ловят тесты. Ни одно свойство не осталось без красного.

Каталоги (одно окно, `logs/f1pr-dir-*.txt`): `worker_module/tests` 169 passed; `command_module/tests` 170 passed, 1 failed —
`test_pickle_round_trip_drops_observers` (не от F1p-R: падает на `feat/kimi-servo` от `_preempt_lock` задачи F1g,
исправлено там коммитом `05080e8e5`); `process_module/tests` 4142 passed, 1 xfailed, 1 failed — слепой
`test_r4_not_confirmed_reason_appears_at_1_8_and_pause_ends_after_retry`: «стенд: нет наблюдений у отметки 1,6 с», пока шли
4000 тестов; одиночно 6 прогонов из 6 passed (5,6–8,1 с) и 2 из 2 при приёмке. Считаю провалом выборки стенда под нагрузкой,
не дефектом кода; слепой тест не правится. **Не воспроизведено** под нагрузкой повторно.
