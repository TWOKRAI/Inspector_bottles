# Task F1a: СТОП не ждёт чужой прибор; хаб объявляет стоп-класс и метку паузы (П-СТОП, П-ПАУЗА)

- **Level:** Senior+ · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** public-api-change (`OpSpec.preempts`); хаб, конфиг — impl-only
- **Gate:** `pre_report_gate.py`; вопросы 1–4 владельца; без П-СТОП и П-ПАУЗА не вливать
- **Dependencies:** F1k, F1c, F1p, R215; до журнала 4.1. Дефекты C-138, «команда после аварийной паузы». Первый писатель `spi.py`.
  Тело `robot_park_all` — FREEZE (общая остановка — F1s, F1t)

TASK: F1a — команды приборов в исполнитель по ключу; стоп-класс — данные каталога; метка паузы на `device_io`     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> tester(RED слепо) -> you(шаг 0, GREEN, хазард-тесты, break-injection) -> reviewer(concurrency) -> S1

DESIGN (decided by the lead — you type it, you do not derive it):
  Шаг 0 (≤ 5 строк лиду): вреден ли второй подряд `clear_queue` / `jog_abort` v1 (`robot_driver.py`; опровергатель 4,
      `design.md` §9); вреден — стоп, лиду.
  Д1. `plugin.py::command_options` (`:325-358` main): не-`immediate` операции без `spec.executor` — `executor: "device_io"`,
      `key_from: source.key_from`; так же `device_read`, `device_write` (`:1227-1237`), `hik_open`, `hik_close`,
      `hik_get_params`, `hik_set_params`. `hik_enum` (прибора нет) и `hik_release` (`device_id?`) — как сегодня: с
      `key_from` и `data={}` -> `key_missing` (зонд `p10.py`, `command_manager.py:441-452`).
  Д2. `spi.py::OpSpec` (`:45-60`): `preempts: bool = False`, только при `immediate=True` (иначе `ValueError`). Стоп-класс
      (`design.md` §8): `vfd_stop`, `robot_stop`, `robot_abort`, `robot_program_abort`, `robot_park`, v1 `robot_draw_abort`,
      `robot_jog_abort`, `robot_clear_queue`. Исключения: `robot_jog_hold`, `robot_jog_release`, `robot_set_servo`.
      `spec.preempts` -> `{"preempts": "device_io", "key_from": source.key_from}` (без `executor`). `robot_servo` — не стоп.
  Д3. `robot_park_all` снять с барьера `device_io`: `{"executor": "device_stop", "targets": "all", "preempts": "device_io",
      "metadata": …}` (`command_manager.py:351-352`). Тело и сторож (`plugin.py:1216-1220`) не менять.
  Д4. `base.yaml` (`:37-38`): `device_io: {max_workers: 4, max_pending: 64, max_pending_per_key: 8, preempt_on_pause: true}`,
      `device_stop: {max_workers: 1, max_pending: 4}`. При приборов+1 > `max_workers` — WARNING
      `device_hub: device_io.max_workers=<n> меньше числа приборов+1 (<m>) — команды приборов могут ждать друг друга`.
  Д5. Потребители формы отказа (`{"success": False, "error": …}`) — `git grep` до правки (`devices_common/reply.py`,
      вкладки, `robot_io`, `backend_ctl`); несовместимый — стоп, лиду.
  Д6. ADR-DH-016 -> superseded новым ADR-DH (`Plugins/hub/device_hub/DECISIONS.md`, ссылки на П-СТОП, П-ПАУЗА).
  Д7. Проверка защиты при `configure`: у каждой команды стоп-класса `metadata["preempts"] == "device_io"` (F1c Д6), у
      `device_io` в `describe()` `"preempt_on_pause": True` (F1k Д4); иначе одна причина `failure` на процесс, START
      заблокирован, текст `СТОП не защищён: очередь команд приборов не снимается (<имена через ", ">)` и одна ERROR.
      `code: config.invalid` — в N7 Д4.

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `Plugins/hub/device_hub/plugin.py` — Д1–Д4 (WARNING), Д7
  2. `Services/device_hub/spi.py` — Д2
  3. `multiprocess_prototype/backend/topology/base.yaml` — Д4
  4. `Plugins/hub/device_hub/tests/test_stop_not_blocked.py` — новый
  5. `Plugins/hub/device_hub/DECISIONS.md` — Д6
  LITERALS: счёт метаданных `test_op_commands.py`, `test_spi_contract.py`, `test_plugin_command_options.py`

REDS (predicted red tests, <= 10, `path::test_name`):
  - Plugins/hub/device_hub/tests/test_stop_not_blocked.py::test_other_device_starts_fast · ::test_stop_preempts_waiting_same_device
  - ::test_running_then_stop_repeat · ::test_park_all_off_device_io · ::test_no_device_io_targets_all
  - ::test_immediate_ops_classified · ::test_flood_on_a_refuses_only_a · ::test_workers_warning
  - ::test_pause_scenarios_r1_r3 · ::test_unprotected_stop_reason

ACCEPTANCE: настоящие плагин, `DeviceManager`, `CommandManager`, `KeyedExecutor`, `PluginOrchestrator`; фейк — драйвер.
  1. операция A спит 3,0 с: команда B, `device_read` B, `vfd_stop`, `robot_stop` B, `robot_park_all` — начаты < 0,3 с
  2. ПЧ A, B, `get_status` фейка спит 1,0 с. t=0 `vfd_get_status` A и B; t=0,05 `vfd_run` A, `vfd_get_status` A и B;
     t=0,1 `vfd_stop` A -> провод A `['stop','get_status','stop']`; `vfd_run` A и второй `vfd_get_status` A —
     `{"success": False, "error": "preempted"}` по разу; обе B `ok`; снято 2. t=0 `vfd_run` A (пишет через 0,5 с), t=0,05
     `vfd_stop` A -> `['stop','run','stop']`; ещё `vfd_run` A в t=0,1 -> `['stop','run','stop','run']`; пусто -> `['stop']`
  3. `get_command_info("robot_park_all")["metadata"]["executor"] == "device_stop"`; ни одна команда хаба не стоит в
     `device_io` с `targets: "all"`
  4. каждая `immediate` операция `ROBOT_V2_OPS`, `ROBOT_V1_OPS`, `VFD_OPS` — в литерале стоп-класса Д2 или исключений;
     новая неразобранная — красный. 70 команд на A -> `executor_busy` только у A
  5. 5 приборов при `max_workers: 4` -> одна WARNING Д4
  6. замер: `robot_stop` A (фейк висит в `call("stop")` 3,0 с), затем `robot_stop` B — время начала B в отчёт
  7. сценарии `p8.py` на плагине (F1p): R1 `['stop','run','stop']`, `run` `ok`; R2 и R3 `['stop','get_status','stop']`,
     `run` `preempted`
  8. `base.yaml` без `preempt_on_pause` -> одна причина Д7 с `(device_io)`, одна ERROR, START отказан
  Инъекции: убрать Д1 -> 1; `preempts` нет у `vfd_stop` -> 2; `robot_park_all` в `device_io` -> 3; убрать
  `preempt_on_pause` -> 7 (R2, R3) и 8.

TESTS: `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh medium <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short Plugins/hub/device_hub/tests`

OUT OF SCOPE: мост ПЧ (F1b); `command_manager.py`; проход паузы (F1p); общая остановка (F1s, F1t); поток на прибор (2.0)
TRAPS: порядок между приборами больше не общий (`vfd_driver.py:366-375`, вопрос 8а); защёлка драйвера для П-СТОП не годится
  Из ревью кода F1k: не добавлять на `device_io` команды с `key=None` — ждущая такая запись по ключу прибора не
  снимается, в «занято» не входит и исполнится ПОСЛЕ СТОП; нужна такая команда — спросить лида.
ИЗ РЕВЬЮ КОДА F1c (стадия 5, 2026-12-01), решить ДО стадии 0 F1a:
- Вердикт `cto` (`reports/F1c.cto-park-all.md`): Д3 делать как написано, повтор здесь не нужен. Дыра «park после
  СТОП» закрывается правилом п.8 (F1g), а не раскладкой исполнителей; она есть уже на `main`. Шаг 0: проверить
  сторож `cmd_robot_park_all` (`plugin.py:1373-1375`) при `executor: "device_stop"`. Остаток замороженной
  `robot_park_all` — строкой в ADR-DH (Д6).
- Повтор один на пару (имя команды, прибор): из двух одноимённых стопов с разными аргументами повторится один снимок —
  проверить для стоп-команд с аргументами.
- Обработчик стоп-класса не зовёт через `handle_command` стоп другого прибора или другого `preempts`-исполнителя:
  повторы зациклятся друг о друга (прогон: ~340 вызовов за 0,5 с, поздние команды получают `preempted`).
HANDOFF IN: none

## Доводка после ревью и вердикта `cto` (2026-12-05, §8) — добавлено 2026-12-06

Вся доводка идёт после F1p-R (порядок вердикта §11). Напрямую от кода F1p-R зависят пп. 2, 4, 5; п. 6 (прогоны и
инъекции по сценариям паузы) имеет смысл только на новом проходе; пп. 1 и 3 кода F1p-R не требуют. Эти пункты
**заменяют** то, что сказано в Д4 (текст и условие WARNING) и Д7 (откуда читается метка и откуда зовётся проверка).

1. `_check_stop_protection` звать из `start()`; переопределение приватного `_do_configure` в хабе убрать. Если в
   `start()` реестр команд неполон — стоп и вопрос лиду. (`start()` идёт после авторегистрации команд:
   `plugins/base.py:1657` — авторегистрация, `:1661` — `_do_start`.)
2. Метку читать через `executor_manager.preempt_on_pause()` (F1p-R), не из словаря `describe()`.
3. `"device_io"`, `"device_stop"` — две константы модуля.
4. В `_update_counters` условие предупреждения — `total > workers`; текст без «+1» и без слова «барьер». В отчёте —
   вход / было / стало для теста WARNING. Новый текст дословно вердикт не задаёт (в нём сегодня есть «числа
   приборов+1») — лид утверждает литерал до правки; это меняет и литералы ревью A2 (`(5)` / `(6)`).
5. Ревью A1: в `test_pause_scenarios_r1_r3` срок PAUSED — литералом (R1: не позже 0,8 с).
6. Пять обязательных шагов ревью (`servo-f1.md`): (1) ADR-DH взамен ADR-DH-016 (Д6) с остатками `robot_park_all` и
   замером приёмки 6; (2) предсказания и матрица инъекций брифа с логами (убрать Д1 -> 1; без `preempts` у `vfd_stop`
   -> 2; `robot_park_all` в `device_io` -> 3; без `preempt_on_pause` -> 7 и 8); (3) A1 и A2 (A2: изменение литерала
   своего RED-теста — в отчёт; добавить случай «реестр из 5 приборов до `start()` -> одна WARNING»); (4) прогон всего
   `Plugins/hub/device_hub/tests`, `Services/device_hub/tests` и `test_plugin_command_options.py`; (5) отчёт: шаг 0,
   время начала B в приёмке 6, изменённые старые тесты (вход / было / стало).

7. **Команды на потоке приёма (решение владельца 1а; дополнение лида 2026-12-06, зависит от F1p-R).** Пока хотя бы
   у одного меченого исполнителя `held` истинно, хаб отвечает `{"success": False, "error": "preempted"}` на
   операцию драйвера `immediate` вне стоп-класса, и прибор её не получает. Проходят стоп-класс (`preempts`) и
   операции с новым признаком `OpSpec.passes_hold` (по умолчанию `False`); признак получает только `jog_release`
   (он лишь прекращает движение). Собственные команды хаба (`hik_enum`, `hik_release`) не закрываются:
   оборудование они не двигают. Шаг 0: перечислить все регистрации `immediate` без `preempts` и для каждой
   записать «проходит» или «отказ»; движущая оборудование команда вне этого описания — вопрос лиду.
   FILES: `Services/device_hub/spi.py`, `Plugins/hub/device_hub/plugin.py`,
   `Plugins/hub/device_hub/tests/test_hold_immediate.py` (новый).
   Литералы (прибор `p1` занят `vfd_get_status` 1,0 с): J1 — пауза, один такт, `robot_jog_hold` -> `preempted`,
   драйвер робота не вызван; J2 — там же `robot_jog_release` -> драйвер вызван; J3 — там же `robot_stop` ->
   драйвер вызван; J4 — там же v1 `robot_set_servo` -> `preempted`; J5 — после подтверждённой паузы
   `robot_jog_hold` -> как сегодня (драйвер вызван).
   Остаток (записать в ADR): команда, прошедшая проверку прямо перед закрытием приёма, исполнится.

8. **Исполнитель стоп-команд не может быть меченым** (проверка задания F1p-R, находка F9, по чтению; добавлено лидом
   2026-12-06, зависит от F1p-R). Команда с `preempts` и своим `executor` (`robot_park_all` в `device_stop`) при
   закрытом приёме получит `preempted`, и стоп не уйдёт. `_check_stop_protection`: если `executor` такой команды есть
   в `executor_manager.preempt_on_pause()` — одна причина `failure`, START заблокирован, одна ERROR, текст
   `СТОП не защищён: исполнитель стоп-команд закрывается паузой (<имена исполнителей через ", ">)`.
   Литерал J6 (`test_hold_immediate.py`): у `device_stop` стоит `preempt_on_pause: true` -> ровно одна такая причина с
   `(device_stop)`, одна ERROR, START отказан. Инъекция: убрать проверку -> J6.

Согласовано лидом (ревью A3): правки вне FILES — `test_robot_park_all_command.py`,
`test_robot_park_all_plugin_acceptance.py`, `test_robot_v2_commands.py`.
