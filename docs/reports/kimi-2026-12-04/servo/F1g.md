# F1g — общая команда после стопа прибора

STATUS: PARTIAL

Правило и его тесты/инъекции закончены. PARTIAL: обязательный `pre_report_gate` остаётся заблокированным известным C-141 (воспроизведён на этом же worktree в F1p), а независимого тестера и ревью не было, задача не проверена.

## Что сделано и коммиты

- `9cad29b55 docs(reports): вывести бриф F1g из правила парковки` — DESIGN/FILES/REDS до тестов, отдельный коммит.
- `5ff9f803a test(command): добавить красные литералы общей остановки F1g` — RED до реализации.
- `c71744dd8 feat(command): пропускать старую долю общей команды после стопа` — реализация, `ICommandManager`, README и дополнение ADR-CMD-009.
- `5b448b365 docs(reports): записать предсказания инъекций F1g` — предсказания до матрицы.

`CommandManager` теперь ведёт монотонный номер приёма и последний keyed-стоп по `(executor_name, key)` (`command_module/core/command_manager.py:524-546`). Запись стопа идёт до `cancel_pending` и обработчика; общая команда получает `_preempt_accept` в копии верхнего уровня сообщения (`:622-639`). `stopped_after` возвращает `last_stop > accept` и отказывается от негодного номера через `ValueError`. Исходный `message` и его `data` не меняются, объект исполнителя в сообщение не добавляется.

Файлы совпадают с F1g-brief; дополнительных исходников не потребовалось. `python -m scripts.sync` дал rc=0 и пустой лог, других DECISIONS не изменил (`logs/f1g-sync.txt`). Ruff: `All checks passed!` (`logs/f1g-code-lint.txt`).

## RED до кода

```bash
cwd=multiprocess_framework/modules
bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" light kimi-servo env PYTHONUTF8=1 PYTHONPATH="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-servo" QT_QPA_PLATFORM=offscreen "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" -m pytest -q --tb=short command_module/tests/test_preempt_stop_all.py > docs/reports/kimi-2026-12-04/servo/logs/f1g-red.txt 2>&1
```
```output log=f1g-red.txt
FFFFFFF                                                                  [100%]
...
7 failed, 1 warning in 4.62s
```

Все 7 пали на отсутствии `CommandManager.stopped_after`; это ожидаемый RED по новому контракту, не ошибка железа.

## GREEN и восстановление после матрицы

```bash
cwd=multiprocess_framework/modules
bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" light kimi-servo env PYTHONUTF8=1 PYTHONPATH="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-servo" QT_QPA_PLATFORM=offscreen "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" -m pytest -q --tb=short command_module/tests/test_preempt_stop_all.py > docs/reports/kimi-2026-12-04/servo/logs/f1g-restored.txt 2>&1
```
```output log=f1g-restored.txt
.......                                                                  [100%]
...
7 passed, 1 warning in 1.37s
```

Перед этим был неправильный запуск из корня worktree с относительным `command_module/tests`: pytest exit 4, тесты не найдены. Он не засчитан; повтор выше сделан из `multiprocess_framework/modules`.

## Старые тесты

Первый объединённый вызов получил `75 STAND WINDOW` и **не запускался** (`logs/f1g-existing.txt`). Ожидание запрошенного окна закончилось по сроку 10 минут; тесты разбиты на четыре light-процесса. Каждая команда выполнялась из `multiprocess_framework/modules` с теми же `PYTHONUTF8/PYTHONPATH/QT_QPA_PLATFORM`:

```bash
bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" light kimi-servo env PYTHONUTF8=1 PYTHONPATH="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-servo" QT_QPA_PLATFORM=offscreen "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" -m pytest -q --tb=short command_module/tests/test_preempt_stop.py > docs/reports/kimi-2026-12-04/servo/logs/f1g-existing-preempt.txt 2>&1
bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" light kimi-servo env PYTHONUTF8=1 PYTHONPATH="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-servo" QT_QPA_PLATFORM=offscreen "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" -m pytest -q --tb=short command_module/tests/test_preempt_stop_hazards.py > docs/reports/kimi-2026-12-04/servo/logs/f1g-existing-hazards.txt 2>&1
bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" light kimi-servo env PYTHONUTF8=1 PYTHONPATH="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-servo" QT_QPA_PLATFORM=offscreen "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" -m pytest -q --tb=short command_module/tests/test_command_manager.py > docs/reports/kimi-2026-12-04/servo/logs/f1g-existing-manager.txt 2>&1
bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" light kimi-servo env PYTHONUTF8=1 PYTHONPATH="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-servo" QT_QPA_PLATFORM=offscreen "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" -m pytest -q --tb=short command_module/tests/test_base_command_manager.py > docs/reports/kimi-2026-12-04/servo/logs/f1g-existing-base.txt 2>&1
```
```output log=f1g-existing-preempt.txt
53 passed, 1 warning in 1.41s
```
```output log=f1g-existing-hazards.txt
16 passed, 1 warning in 0.89s
```
```output log=f1g-existing-manager.txt
18 passed, 1 warning in 0.93s
```
```output log=f1g-existing-base.txt
10 passed, 1 warning in 0.82s
```

Итого: **97 passed**, красных 0; G3=0, G4=0. Заявка после прогонов освобождена (`RELEASED`).

## Предсказано / получено

Предсказания ниже закоммичены в `5b448b365` до первого патча. Каждый прогон — полный gated pytest `test_preempt_stop_all.py`, команда приведена в RED-блоке, лог — `logs/f1g-injection-j<N>.txt`.

| # | Предсказано | Получено | Итог |
|---|---|---|---|
| J1 — нет записи стопа | T1, T2, order, bad/spoof | те же 4; `4 failed, 3 passed` | совпало |
| J2 — запись после обработчика | order | тот же 1; `1 failed, 6 passed` | совпало |
| J3 — `>=` вместо `>` | T3 | красных нет, `7 passed` | **мутант выжил, прогноз неверен** |
| J4 — сохранить входной номер | bad/spoof | тот же 1; `1 failed, 6 passed` | совпало |
| J5 — стереть executor из адреса | other executor | тот же 1; `1 failed, 6 passed` | совпало |

J3 не выдаётся за полезную проверку: при едином монотонном генераторе стоп и общая команда получают разные номера, равенство на валидном пути не наступает. Поэтому `>`/`>=` неотличимы этим сценарием. См. `review.md` R4; код после прогона восстановлен на строгое `>`.

После J5 все патчи восстановлены, `git status --short` и `git diff --stat` пусты; контрольный GREEN — выше.

## Что исправлено в собственном диффе по прогонам

1. Первый implementation-прогон: номер записан в `snapshot`, но обработчик получал исходный `message` → 7 failed с `ValueError`. Исправлено: только общая команда вызывает `_dispatch_command(snapshot, ...)`; keyed-стоп идёт прежним путём. Лог неправильной версии — `logs/f1g-green-attempt1.txt`.
2. Мой новый тест `other_key_stop_does_not_skip[executor]` сначала ждал `['park']`. Вход на самом деле пишет стоп D через другой исполнитель, затем общая обязана сделать park: правильный литерал `['stop','park']`. Для стопа X остаётся `['park']`. Это исправление ошибки нового теста, не ослабление старого.
3. В T1 проверяется именно вторая общая: первая уже вернула D `ok`; итоговый провод D — `['park','stop']`.

## Дельта поведения

| Вход | Было | Стало |
|---|---|---|
| Общая принята, затем стоп D, доля D ещё не вызвана | общая не имела способа узнать порядок | `stopped_after(...) is True`; F1t сможет отдать `skipped/stopped` без вызова |
| Стоп D до общей | общая работала обычно | `False`; доля D работает обычно |
| Стоп X или тот же D через другой исполнитель | общего правила не было | не влияет на запрос `(io,D)` |
| Вход подсунул `_preempt_accept` | поля не было | фактический номер перезаписывает подмену в копии |
| Обработчик без номера/с `bool`/отрицательным | API не существовал | `ValueError`, нет молчаливого разрешения |

## Что истолкнул сам

- Имена `_preempt_accept` и `stopped_after` не даны источниками дословно; они зафиксированы в `F1g-brief.md` как трактовка исполнителя. Семантика номеров и порядок записи взяты из трёх назначенных источников.
- F1g не трогает хаб: его подключение — F1t. Поэтому здесь доказан общий механизм на настоящих менеджерах, но не настоящий `DeviceManager.safe_stop_all`.
- Экран «робот не дошёл домой» и `park.failed` остаются N7; этот отчёт не утверждает, что GUI уже показывает причину.

## Что осталось открытым / ненадёжно

- **Независимого тестера и ревью не было, задача не проверена.**
- `pre_report_gate` не зелёный из-за C-141; повторять запрещённый `uv sync` нельзя. Отдельные ruff/pytest зелёные, но это не заменяет независимый гейт.
- Полный `command_module/tests` одним каталогом не запускался: выбраны новый файл и 4 непосредственно затронутых старых файла, 104 passed суммарно. Полный пакет нужен перед возможным слиянием.
- Интеграция с `device_safe_stop_all`, настоящими драйверами и UI не проверялась; это F1t/S1/N7.
- История последних стопов живёт до конца воплощения менеджера и растёт по числу различных ключей; поведение при потоке постоянно новых id не измерялось.
