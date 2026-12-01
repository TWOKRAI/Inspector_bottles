# Задача 1.5k — отчёт разработчика

Дата: 2026-11-30. Ветка: `feat/journal-sections` (от `8b880cf40`). Коммит кода: `5d1a1ae97`.
План: `plans/2026-11-27_journal-unified-service`, карточка `tasks/1.5k.md`, поправка 94.

## Что сделано

- `multiprocess_prototype/backend/config/system.yaml`: `undeclared: reject`, `ts_past_max_sec: 604800`,
  `ts_future_max_sec: 300`; журнал `command_unknown`; `commands.unknown`; каталог `groups` (5 групп) и
  `classify` (5 правил); `group` последней колонкой у `device_command` и `command_refusal`.
- `observability_tabs.py`: раздел «Неизвестные команды» третьим среди журналов, два докстринга.
- `test_journal_launch_config.py`: литерал конфига, новый `test_system_yaml_journal_parses_clean`.
- `test_journal_panel_hazards.py`: новый `test_unknown_commands_section_present`.
- `test_journal_panel.py`: только п. 7 поправки 94.
- Два снимка сборки: только перегенерацией `UPDATE_BUILD_SNAPSHOTS=1`.

## Полоса «серво» (п. 0 карточки)

Сообщение отправил лид. Ответ полосы: `system.yaml` они не трогают. У них есть неслитая правка
`hikvision_letter_robot.build.json` (две строки `"servo_off_running": "warning"`, ветка
`feat/run-state-2-15-servo-ready`).

Проверено 2026-11-30: `main` их слияния ещё не получил. В снимке на `main` строк `servo_off_running` — 0,
в `git log HEAD..main` по путям задачи коммитов нет. На их ветке строки есть:

```
86:                      "servo_off_running": "warning",
1865:                      "servo_off_running": "warning",
```

## Тесты

Все прогоны — `machine_gate.sh medium inspector-bottles-ab`, python основной копии, `PYTHONPATH` дерева.
Импорт проверен: `multiprocess_framework`, `multiprocess_prototype`, `Services.journal` берутся из
`.claude/worktrees/journal-t18`.

| набор | до правки | новые тесты, конфиг старый | после |
|---|---|---|---|
| `test_journal_launch_config.py` + `test_build_characterization.py` | 31 passed | 2 failed, 26 passed (только первый файл) | 32 passed |
| `frontend/widgets/tabs/journals/tests` | 33 passed | 4 failed, 30 passed | 34 passed |
| `frontend/widgets/tabs/observability/tests` | 75 passed | не гонялся | 75 passed |

Красный вывод до правки конфига:

```
FAILED test_journal_launch_config.py::test_system_yaml_enables_journal_factory
FAILED test_journal_launch_config.py::test_system_yaml_journal_parses_clean   (assert '' == 'command_unknown')
FAILED test_journal_panel.py::test_device_command_section_columns_from_yaml
FAILED test_journal_panel.py::test_refusal_section_columns_from_yaml
FAILED test_journal_panel.py::test_journal_sections_follow_stats
FAILED test_journal_panel_hazards.py::test_unknown_commands_section_present
```

`ruff check` по изменённым python-файлам — чисто. Хуки коммита прошли; `ruff format` переложил одну
строку литерала до коммита.

## Diff снимков

```
.../snapshots/hikvision_letter_robot.build.json    | 1118 +++++++++++++++++++-
.../tests/snapshots/phone_sketch.build.json        |  774 +++++++++++++-
```

Разбор HEAD против нового JSON по всем путям (характеризация до правки была зелёной):

- `hikvision_letter_robot`: блоков `documents` 13, различий 117 = 9 видов × 13, вне блоков — 0.
- `phone_sketch`: блоков `documents` 9, различий 81 = 9 видов × 9, вне блоков — 0.
- 9 видов: добавлены `undeclared`, `ts_past_max_sec`, `ts_future_max_sec`, `groups`, `classify`,
  `commands.unknown`, `journals.command_unknown`; `"group"` в конце `columns` у `device_command` и
  `command_refusal`.
- Удалённые строки diff — только строки, получившие запятую: `"default": "command_refusal"` (22),
  `"repeats"` (44), `}` (22).

## Открыто

- **Живой запуск не делался — это приёмка лида** (окно `stand`). Не проверено:
  `documents.declared == true`, `undeclared_rejected == 0`, `group_rule_bad == 0` у каждого процесса;
  `stand_no_such_command` в `command_unknown` и отсутствие в `command_refusal`; строка `robot_point_list`
  с `key_missing` и `group devices`; раздел окна после «Обновить»; число строк `command_unknown` за 60 с по
  `op` и `process`; S1–S3 стенда 1.3g и C-139. Приложение и бэкенд не запускались.
- `undeclared: reject` меняет поведение живой системы: запись в журнал без паспорта теперь отклоняется.
  Тесты задачи не показывают, кто из процессов пишет в такой журнал. Это видно только по
  `undeclared_rejected` на стенде.
- Другие тесты, читающие `system.yaml`, не запускались (указание лида — только названные наборы):
  в том числе `test_journal_launch_config_hazards.py`, `backend/config/tests`,
  `Services/documents/tests/test_verdict_plane.py`, `backend_ctl/tests/test_journal_tools.py`. Полный
  прогон и `sentrux check` не делались.
- После слияния полосы «серво» снимок `hikvision` сводить с их двумя строками и повторить
  `test_build_characterization.py`.
- `test_null_journal_section_shows_reason` обходит два прежних раздела (поправка 94: другие проверки не
  менять). Третий раздел с `NullJournal` держит новый тест в hazards.
- Тема коммита `5d1a1ae97` — 84 знака; хук дал предупреждение (порог 72). Историю не переписывал.
- qex не использовался: список файлов задан карточкой, потребителей искал `git grep`.
