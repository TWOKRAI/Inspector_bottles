# R215, шаг 1 — ветка серво 2.15 на свежем main

**Дата:** 2026-11-30. **Исполнитель:** teamlead (Opus 5.5). **План:** `plans/2026-11-30_device-signal-foundation/plan.md`.
**Дерево:** `.claude/worktrees/servo-215`, ветка `feat/run-state-2-15-servo-ready`.

## Итог

| Что | Значение |
|---|---|
| Метод | `git merge main` в ветку (решение лида взамен Д1–Д3); rebase прерван |
| Резервная ветка | `backup/servo-215-pre-rebase` = `bbe37ddd0790c7cba080c1ee67fc3bbb5459ebbf` |
| База (`main`) | `f92f8d2489c5fbd7dacc3f5c7c49ea960cf5d4bb` |
| Новый HEAD | `7db07c166b9f0d594a38a7ec208506b50f28d590` (merge, родители `bbe37ddd0` + `f92f8d248`) |
| Отставание от `main` | `git rev-list --left-right --count main...HEAD` → `0	32`; `git merge-base --is-ancestor main HEAD` → rc 0 |
| `scripts/validate.py` | rc 0, «Ошибок нет! Предупреждений нет!» |
| `python -m scripts.sync` | rc 0, вывод пуст, `git status --porcelain` → 0 строк; коммита нет |

## Ход работы

1. До работы: 402 позади, 31 впереди, база слияния `55c1bf164`, дерево чистое.
2. `git branch backup/servo-215-pre-rebase HEAD`.
3. `git rebase main` остановился на первом же коммите (1/31) `0eb198ec3`: конфликт в
   `plans/2026-10-27_system-run-state/decisions.md`. Причина: `main` уже получил копией записи решений и документы ветки
   (коммит `ce595b533` «разбор сигналов, хаба и основания конструктора»), но с другими SHA, поэтому `git cherry` пометил все
   31 коммит как «+». Пробное слияние этого не показало: итоговый файл одинаков с обеих сторон, а rebase накатывает
   промежуточные состояния. По Д3 — `git rebase --abort`; HEAD вернулся на `bbe37ddd0`, дерево чистое.
4. Разведка до решения лида: 22 файла изменены и в ветке, и в `main`; у 18 итог одинаков (`decisions.md`, 15 файлов
   `docs/reports/2026-11-30_hub-signals/`, handoff паузы, урок `project_framework_vision_automation_constructor.md`),
   у 4 различается: `docs/claude/OPEN_QUESTIONS.md`, `docs/claude/memory/MEMORY.md`,
   `docs/claude/memory/feedback_framework_first.md`, `multiprocess_framework/modules/process_module/DECISIONS.md`.
   Rebase дал бы конфликты на коммитах `0eb198ec3`, `64243cdea`, `23f91175e`, `80381165c`, `ce0d1d59c`, `b7969ad01`,
   `91407ecf9`, `c5a89511e`, `3b739a821`, `ad970a77d`, `20720713c` (оценка по пересечению файлов, не прогон).
5. Решение лида: слияние вместо rebase. `git merge --no-commit --no-ff main` → один конфликт.

## Конфликт и решение

`docs/claude/memory/feedback_framework_first.md`: обе стороны дописали раздел в конец файла.
Оставлены оба: сначала раздел `main` «Owner, 2026-11-27: assemble from services AND framework modules», затем раздел ветки
«Частная вставка в общем слое — назвать ДО реализации (2026-11-29)». Маркеров конфликта не осталось (`grep -c` → 0).

`plans/2026-10-27_system-run-state/decisions.md` при слиянии не конфликтовал: итог совпадает с `main` байт в байт.
`OPEN_QUESTIONS.md` и `MEMORY.md` слились сами; `git diff main` по ним пуст.

## Номера ADR (Д4)

- `process_module/DECISIONS.md`: повтор `ADR-PM-038` — это заголовок ADR и его «дополнение» (`main`, строки 2044 и 2631),
  есть на `main` до слияния. Ветка в этом файле меняет только абзац «Связь с 3.3 (ADR-PMM-048)», новых номеров нет.
- `process_manager_module/DECISIONS.md`: повторы `ADR-PMM-020`, `ADR-PMM-021` — тоже «дополнения» на `main`. Ветка
  добавляет подраздел «Поправка 2026-11-29 (Task 2.15f)» без нового номера.
- Повторов `## ADR-` верхнего уровня нет ни в одном файле. Столкновений номеров из-за слияния нет.

## Импорты (Д5)

Команда из корня дерева, `PYTHONPATH=D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/servo-215`,
Python `M/.venv/Scripts/python.exe`:

```
D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\servo-215\multiprocess_framework\__init__.py
D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\servo-215\Plugins\hub\device_hub\plugin.py
```

## Тесты

Все через `bash M/scripts/machine_gate.sh medium inspector-bottles-4f M/.venv/Scripts/python.exe -m pytest -q --tb=short
-p no:cacheprovider <пути>`, cwd = корень дерева, `PYTHONPATH` = корень дерева.

| Набор | Пути | Итог |
|---|---|---|
| (a) | `Plugins/hub/device_hub/tests` + `multiprocess_prototype/recipes/tests/test_letter_robot_sim_diff.py` | 618 passed, 0 failed, 16 warnings, 318 с; rc 0 |
| (b) | 14 файлов из `git diff --name-only main...HEAD -- '*test_*.py'` | **NO WINDOW**: гейт вернул 75, «NO WINDOW — skipped (machine_gate: medium, inspector-bottles-4f)» |

Почему (b) пропущен: 6 файлов `Services/device_hub/tests/…` и 4 файла
`multiprocess_framework/modules/process_module/tests/…` попадают в `scripts/machine_gate_timed.txt`
(`Services/device_hub/`, `multiprocess_framework/`), а timed-medium требует своего окна сессии в `machine.lock`. Окна у
`inspector-bottles-4f` нет; субагент окно не берёт. Остальные 4 файла (b) лежат в `Plugins/hub/device_hub/tests` и
прошли в составе (a).

Не прогнаны после слияния (нужно окно):
`Services/device_hub/tests/test_no_private_driver_state.py`, `test_park_keep_servo.py`, `test_park_keep_servo_hazards.py`,
`test_robot_v2_state_acceptance.py`, `test_servo_state.py`, `test_servo_state_hazards.py`;
`multiprocess_framework/modules/process_module/tests/test_heartbeat_readiness_push.py`,
`test_heartbeat_readiness_push_hazards.py`, `test_heartbeat_warning_push.py`, `test_heartbeat_warning_push_hazards.py`.

В прогнанном (a) красных нет — классификация по `M/plans/queue/defects.md` не нужна.

## Что я истолковал, а не выполнил дословно

- Путь из брифа `multiprocess_prototype/backend/tests/test_letter_robot_sim_diff.py` не существует ни в ветке, ни в `main`
  (pytest: «file or directory not found», rc 4). Единственный файл с этим именем —
  `multiprocess_prototype/recipes/tests/test_letter_robot_sim_diff.py`; прогнал его.
- Тема merge-коммита: `merge: main (f92f8d248) в ветку серво 2.15` — к заданной теме добавлен SHA по формату владельца для
  синхронизации (`feedback_git_main_merge_hook_traps.md`). `Layer: mixed`, потому что из `main` входит код всех слоёв.
- `Co-Authored-By: Claude Opus 5.5` — по фактической модели исполнителя, а не `Sonnet 5.5` из брифа.
- Набор (b) включает 4 файла из `Plugins/hub/device_hub/tests`, которые уже прошли в (a); прогнаны повторно, как задано.

## Что осталось открытым или ненадёжным

- Rebase отвергнут, история ветки — с merge-коммитом. Если позже понадобится линейная история при слиянии в `main`,
  те же 11 коммитов снова дадут конфликты.
- Тесты — только наборы (a) и (b). Весь `Services/device_hub/tests`, весь `process_manager_module/tests` и весь
  `process_module/tests` после слияния не прогнаны (шаг 2). Код `main` за 402 коммита мог задеть 2.15c/2.15f вне этих файлов.
- Проверка «повторов ADR» — по заголовкам `#+ ADR-…`; ссылки на номера ADR в тексте не сверялись.
- Оценка «какие коммиты конфликтовали бы при rebase» — по пересечению файлов, не по прогону.
- Остались ли дочерние процессы pytest после остановки прогона 11-29 — не проверял (вне задачи, без глобального taskkill).

## Состояние на паузе (лид, 2026-11-30)

Разделы выше — про шаг 1. Дальше сделаны стадия 0 спек и слепые тесты; код не начат, долгие прогоны, инъекции, ревью,
стенд и слияние в `main` не делались. Что осталось и открыто — `docs/handoffs/2026-11-30_servo-r215-pause.md`.
Слепые тесты (тестер, гейт `medium`): 5 файлов -> 28 failed, 9 passed до правки кода, совпало с прогнозом тестера;
3 файла `Services/device_hub/tests` не запускались (нет окна).
