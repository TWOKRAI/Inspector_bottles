# Предложение для `plans/robot-protocol-v2/plan.md` (чат «серво», полоса Р2)

От: manager, план `2026-11-28_foundation-hardening`, 2026-11-29, `main` = `ae8fc52ea`; редакция раунда 2 стадии 0. План не правлю:
его ведёт чат «серво». **Это ещё не задачи** — они появятся, когда чат внесёт текст. Зона — предложение manager; решения
владельца — запись 30 `plans/queue/decisions.md`. Все задачи — после R2-S1 и run-state 2.15 (`feat/run-state-2-15-servo-ready`
правит `V2/state.py` и хаб `plugin.py`).

## Строки для раздела задач

```
- Task R2-A1d: итог задания по ключу `job_id`, вытеснение громко, ответ называет стадию [PENDING] (после R2-S1, run-state 2.15; вместе с word-layout P5a, один исполнитель)
- Task R2-A4: `P_ZONE_MAX` в рецепте β и проверка досягаемости на ПК перед `CVT_JOB` [PENDING] (а — в R2-DAY или сразу после; г — после R2-S1)
- Task R2-C129: замок ПЧ знает режим робота после перезапуска (C-129; 1.0 — решение 30.6) [PENDING] (после R2-S1)
- Task R2-A3: отсчёт слежения от времени кадра [DEFERRED 2.0] (решение 30.3: сначала замер β12 на дне №2)
```

## R2-A1d (идеи А1 и А2, драйверная половина; 1.0, M; бывшая R2-A2d влита — вытеснение один из итогов)

- **Level:** Senior+ · **Assignee:** teamlead (тот же, что word-layout P5a)
- **Files:** `Services/device_hub/drivers/robot_driver_v2/jobs.py`, `state.py` (кортеж `_Job`; распаковка `x, y, z, ecap, place,
  *admitted = job` в `jobs.py`), `Services/device_hub/spi.py:164` (`_ENQUEUE_JOB.args_schema` + `job_id`), `Plugins/hub/device_hub/plugin.py`
  (публикация `job_outcomes`), тест в `Services/device_hub/tests/`. Пометка журнала обмена — в том месте, где пишется блок `CVT_JOB`
  (`Services/device_hub/drivers/exchange_log.py` или вызов в `jobs.py`; назвать на стадии 0).
- **Design:** итоги — таблица «конец задания → итог → ячейка» в `plans/word-layout.md`, Phase 5 (`queued` с позицией → `sent` →
  `done` / `refused` / `cancelled` / `dropped` / `unknown`). Таблица `job_id → (CMD_SEQ, стадия)` — не больше `job_queue_maxlen`
  (256) записей ожидания; кольцо `job_outcomes` в состоянии устройства — 64 последних итога с монотонным `seq` (разрыв `seq`
  потребитель видит сам). Пишут два потока: команда постановки (`queued`, `cancelled` при вытеснении) и тик (`sent`, `done`,
  `refused`, `unknown`) — под замком `state.py`. Перед блоком `CVT_JOB` в журнал обмена ПК — пометка `# job=<job_id> cmd_seq=<n>`;
  слова `CVT_JOB` не меняются (контракт прошивки `delta_v2.yaml`).
- **Acceptance:** сим v2: DONE → `done`; NAK зоны → `refused` с причиной; `job_queue_maxlen` 2, 4 задания → 2 итога `cancelled`
  «вытеснено из очереди» по ключу и строка журнала на каждое; обрыв после отправки → `unknown`; конец park с заданиями в очереди →
  `cancelled` у каждого (сейчас очередь чистится молча, `state.py:984-985`, `:411-412`); ответ `robot_enqueue_job` —
  `{"status": "ok", "stage": "queued", "position": N, "job_id": …}`, поле `queue_len` остаётся (FREEZE).
- **Стадия 0:** не пройдена (раунд 2, Н-1, Н-2); дизайн — teamlead после слияния `fix/robot-servo-intent`. Итоги в Acceptance
  выше — до решения пунктов ниже.
- **Дизайн открыт:** Н-1 — кольцо не видит итогов, рождённых до драйвера (`dropped` в `robot_io`, отказ хаба при постановке). Н-2 —
  таймаут транспорта `robot_io` (1 с, `status=error, message=timeout`) должен быть `unknown`; `RobotAborted`, `RobotCommandError` из
  `wait_done` (`client_v2.py:752-753`) ловятся вместе с `RobotNak` — нужен свой итог; `SessionChanged` до провода — `cancelled`, не
  `unknown`; «линия — стоп» при `unknown`: драйвер сегодня шлёт роботу HARD, линию не останавливает — исполнителя нет.
- **Handoff:** lead -> reviewer(stage 0, concurrency) -> tester(RED, blind) -> teamlead(GREEN, break-injection) -> reviewer(concurrency)
- **Out of scope:** «задание старше срока» (из прежней R2-A2d) — снято: без меры возраста диска на ПК это догадка; вернуть вместе
  с R2-A3, где есть время кадра.

## R2-A4 (идея А4 а, г; 1.0, S+S)

- (а) `hikvision_letter_robot.yaml`, `recipes/tests/test_letter_robot_sim_diff.py` (`:220` требует отсутствия `robot_params` в β) —
  оба в ветке `fix/robot-day-servo-off`: внутри R2-DAY или сразу после. Значение — по досягаемости настоящего робота (T0.3, день №1),
  не 6000 сима; умолчание протокола 5000 = 500 мм (`delta_v2.yaml:635`, `scale: 10`).
- (г) `robot_driver_v2/jobs.py`, тест. Проверяется точка, которая уходит в `CVT_JOB`, — после расчёта слежения (`jobs.py:162-175`),
  в момент отправки; кольцо `P_ZONE_MIN/MAX` и `P_WS_R_MAX` — из параметров устройства, не константой (`P_WS_R_MAX` — заглушка до
  GATE-1). Вне кольца — `refused` «вне зоны: r = N мм > M мм», `CVT_JOB` не уходит.
- **Acceptance:** (а) тест различий α/β требует ключ в β; (г) точка вне кольца → итог `refused` с этой причиной, в журнале обмена
  блока нет.

## R2-C129 (C-129; 1.0 по решению 30.6, S–M)

- **Level:** Middle+ · **Assignee:** developer · **Files:** `robot_driver_v2/driver.py` (подключение), `state.py` (режим), тест; замок
  ПЧ — `plans/2026-10-27_system-run-state/tasks/2.13.md`, его не менять.
- **Acceptance:** робот в DRAW (`REG_MODE=1`), процесс `devices` перезапущен → после подключения режим драйвера = draw, `run`
  отказан с причиной «робот рисует»; на дублёре транспорта, как в ревью 2.13 (`a5cfcee3adc49b740`). «Читать `REG_MODE`» или
  «сбрасывать режим при подключении» — выбирает лид Р2 до кода.
- **Строка очереди владельца (предложение, не ставлю):** «C-129 → `robot-protocol-v2` R2-C129, 1.0, после R2-S1» рядом со строкой 7.

## R2-A3 (идея А3; 2.0, M — по замеру β12)

`capture_ns` проходит `center_crop` (`_CARRY_KEYS`, `center_crop/plugin.py:33`) и `CameraServicePlugin` α; драйвер считает энкодер в
момент кадра назад: энкодер сейчас − скорость (приращение энкодера в хабе) × (сейчас − кадр); часы `perf_counter_ns`; момент кадра —
середина экспозиции. В 1.0 — только если β12 покажет рост невязки на 3 мм и больше. Связано: `docs/claude/OPEN_QUESTIONS.md:1129`, C-87.
