# Предложение для `plans/robot-protocol-v2/plan.md` (чат «серво», полоса Р2)

От: manager, Task 0.1 плана `2026-11-28_foundation-hardening`, 2026-11-29, `main` = `ae8fc52ea`. План не правлю: его ведёт чат
«серво». Ниже — готовый текст строк и тел задач. Зона 1.0/2.0 — предложение manager; решения владельца — запись 30
`plans/queue/decisions.md`. Все задачи трогают файлы ветки `fix/robot-servo-intent` (`robot_driver_v2/{driver,jobs,state}.py`) —
только после её слияния.

## Строки для раздела задач

```
- Task R2-A1d: драйвер держит `job_id → CMD_SEQ` и отдаёт итог задания по ключу [PENDING] (после R2-S1; вместе с word-layout P5a, один исполнитель)
- Task R2-A2d: вытеснение задания в драйвере громко, ответ называет стадию [PENDING] (после R2-S1)
- Task R2-A4: `P_ZONE_MAX` в рецепте β и проверка досягаемости на ПК перед `CVT_JOB` [PENDING] (а — в R2-DAY или сразу после; г — после R2-S1)
- Task R2-C129: замок ПЧ знает режим робота после перезапуска (C-129; 1.0 — решение 30.6) [PENDING] (после R2-S1)
- Task R2-A3: отсчёт слежения от времени кадра [DEFERRED 2.0] (решение 30.3: сначала замер β12 на дне №2)
```

## R2-A1d (идея А1, драйверная половина; 1.0, M)

- **Level:** Senior+ · **Assignee:** teamlead (тот же, что word-layout P5a)
- **Files:** `Services/device_hub/drivers/robot_driver_v2/jobs.py`, `state.py`, тест в `Services/device_hub/tests/`.
- **Design:** `job_id` приходит в аргументах `robot_enqueue_job`; драйвер хранит таблицу `job_id → CMD_SEQ` (ограниченную); слова
  `CVT_JOB` не меняются (контракт прошивки `delta_v2.yaml`). Итог (`done`, `refused` с `reason_code`, `lost` при обрыве) кладётся
  в кольцо последних итогов состояния устройства; хаб публикует его тем же путём, что `status`. Журнал 4.1 пишет тот же итог как
  поздний `outcome` с тем же `job_id` — писатель один (хаб).
- **Acceptance:** сим v2: задание вне зоны → итог `refused` с причиной по `job_id`; DONE → `done`; обрыв с заданием в очереди →
  `lost` у каждого (сейчас очередь чистится молча, `state.py:411-412`).
- **Handoff:** lead -> reviewer(stage 0, concurrency) -> tester(RED, blind) -> teamlead(GREEN) -> reviewer

## R2-A2d (идея А2, драйвер; 1.0, S)

- **Level:** Middle+ · **Assignee:** developer
- **Files:** `robot_driver_v2/state.py` (`enqueue_job` `:660-663`), `jobs.py` (ответ `:178`), тест.
- **Acceptance:** очередь `job_queue_maxlen` 2, 4 задания → 2 строки журнала «задание вытеснено» с ключом (до P5a — буква и ячейка),
  счётчик вытеснений в состоянии устройства; ответ `robot_enqueue_job` — `{"status": "ok", "stage": "queued", "position": N}`, старое
  поле `queue_len` остаётся (FREEZE). Задание старше срока (диск уехал из зоны) отбрасывается до `CVT_JOB` с причиной «устарело».
- **Handoff:** developer(REDS first, break-injection) -> reviewer

## R2-A4 (идея А4 а, г; 1.0, S+S)

- (а) **Files:** `multiprocess_prototype/recipes/hikvision_letter_robot.yaml`, `recipes/tests/test_letter_robot_sim_diff.py` (`:220`
  сейчас требует отсутствия `robot_params` в β) — оба в ветке `fix/robot-day-servo-off`, поэтому внутри R2-DAY или сразу после.
  Значение `P_ZONE_MAX` — по досягаемости настоящего робота (T0.3, день №1), не 6000 сима. Умолчание протокола 5000 = 500 мм
  (`delta_v2.yaml:635`, `scale: 10`).
- (г) **Files:** `robot_driver_v2/jobs.py`, тест. Драйвер проверяет точку съёма и укладки против `P_ZONE_MIN/MAX` и `P_WS_R_MAX` из
  параметров устройства (не константой; `P_WS_R_MAX` — заглушка до GATE-1) и отказывает до `CVT_JOB` с причиной; word-layout P5a
  освобождает ячейку. Отличие от `ideas.md` («до решения о ячейке»): `word_layout` параметров робота не знает — меньше слоёв.
- **Acceptance:** (а) тест различий α/β требует ключ в β; (г) точка вне кольца → отказ «вне зоны: r = N мм > M мм» без `CVT_JOB` в
  журнале обмена.

## R2-C129 (C-129; 1.0 по решению 30.6, S–M)

- **Level:** Middle+ · **Assignee:** developer · **Files:** `robot_driver_v2/driver.py` (подключение), `state.py` (режим), тест; замок
  ПЧ — `plans/2026-10-27_system-run-state/tasks/2.13.md`, его не менять.
- **Acceptance:** робот в DRAW (`REG_MODE=1`), процесс `devices` перезапущен → после подключения режим драйвера = draw, `run`
  отказан с причиной «робот рисует»; на дублёре транспорта, как в ревью 2.13 (`a5cfcee3adc49b740`). Выбор «читать `REG_MODE`»
  или «сбрасывать режим при подключении» — лид Р2 до кода.
- **Строка очереди владельца (предложение, не ставлю):** «C-129 → `robot-protocol-v2` R2-C129, 1.0, после R2-S1» — рядом со
  строкой 7 (та же полоса, те же файлы драйвера).

## R2-A3 (идея А3; 2.0, M — по замеру)

`capture_ns` проходит `center_crop` (`_CARRY_KEYS`, `Plugins/processing/center_crop/plugin.py:33`) и `CameraServicePlugin` α до
задания; драйвер считает энкодер в момент кадра назад: энкодер сейчас − скорость (приращение энкодера в хабе, не уставка Пульта) ×
(сейчас − кадр); часы — `perf_counter_ns`; момент кадра — середина экспозиции. Поднять в 1.0 — только если β12 на дне №2 покажет
рост невязки со скоростью. Связано: `docs/claude/OPEN_QUESTIONS.md:1129`, C-87.
