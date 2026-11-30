# Task F7c: миграция рецептов — мёртвые ключи v1 у робота v2, двусмысленный `poll_interval_s`

- **Level:** Middle+ · **Assignee:** developer <!-- lint-language: allow -->
- **Module contract:** n/a (рецепты) + impl-only (миграция)
- **Gate:** `pre_report_gate.py`
- **Dependencies:** 0.1; рецепты букв после F2 (ветка серво влита). До F7b: без миграции отказ на неизвестный ключ кладёт робота букв (10 §6 п.3)

TASK: F7c — рецепты проходят будущую строгую схему настроек: ключи читает реальный драйвер записи     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: developer
CHAIN: lead(DESIGN) -> you(шаг 0, REDS, GREEN) -> reviewer(express)

DESIGN (decided by the lead — you type it, you do not derive it):
  Шаг 0: таблица «рецепт -> запись -> вид/протокол -> ключи `params` -> кто читает (path:line)» по всем
  `multiprocess_prototype/recipes/*.yaml` с `devices:`. Ключи `word_order`, `feed_poll_s`, `telemetry_interval_s` читает
  только драйвер v1 (`robot_driver.py:98-99, 995` по 10 §6 п.3 — сверить).
  Д1. У записей робота v2 ключи, которые v2 не читает, — убрать из рецепта (в YAML-комментарий не переносить).
  Д2. `poll_interval_s`: назвать в таблице, у какого вида он что значит; двусмысленность — переименование только если
      драйвер уже читает новое имя; иначе — строка в отчёт и вопрос лиду (код драйверов здесь не меняется).
  Д3. Поле версии формата рецепта не вводится здесь (F7b).

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `multiprocess_prototype/recipes/hikvision_letter_robot.yaml` — Д1, Д2
  2. `multiprocess_prototype/recipes/letter_robot_sim.yaml` — Д1, Д2
  3. `multiprocess_prototype/recipes/robot_demo.yaml` — только если робот там v2 (шаг 0)
  4. `multiprocess_prototype/backend/tests/test_recipe_params_known.py` — новый
  5. снимок сборки рецепта, если краснеет

REDS (predicted red tests, <= 10, `path::test_name`):
  - multiprocess_prototype/backend/tests/test_recipe_params_known.py::test_robot_v2_params_all_read_by_driver
  - ::test_letter_recipes_keep_servo_keys

ACCEPTANCE: для каждой записи робота v2 в рецептах букв множество ключей `params` ⊆ ключей, которые читает `RobotDriverV2`
  (список — литералом в тесте, из шага 0); `servo_off_running: warning` (F2) на месте. Инъекция: вернуть `word_order` в
  `letter_robot_sim.yaml` -> первый тест красный.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh light <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short multiprocess_prototype/backend/tests/test_recipe_params_known.py multiprocess_prototype/backend/tests/test_letter_robot_sim_diff.py`

OUT OF SCOPE: схемы в коде (F7b); драйверы; рецепты word-layout P6 (его ключи — после согласия «серво»)
TRAPS: `data/robot/<id>/params.yaml` на машине перекрывает рецепт (OPEN_QUESTIONS 11-27) — не путать с `params` записи
HANDOFF IN: none
