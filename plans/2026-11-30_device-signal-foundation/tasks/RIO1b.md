# Task RIO1b: пауза прогона снимает задания robot_io — после СТОП роботу не уходит ни одно ждавшее задание

> Заведено 2026-12-09 по ревью волны (Opus) и воспроизведению debugger. Решение владельца 2026-12-09: «доработать RIO1 до слияния».
> Текст исправлен 2026-12-09 после стадии 0 (reviewer Sonnet, CHANGES REQUESTED, 14 пунктов).
> Воспроизведение: `C:/Users/INNOTECH/AppData/Local/Temp/claude/s/413275076529/scratchpad/rio1repro/test_rio1_stop_repro.py`
> (дерево `integ/servo-wave-rio1`). Метки сценариев → тесты повтора: А1 = `test_A1`; А2a/А2b = `test_A2` (hold_window 0,0 / 0,35);
> Б = `test_B`; В1/В2 = `test_C` (run / keyed); Е = `test_E`; Ж = `test_F`.

- **Level:** Middle+ (Sonnet), потоки → ревью Sonnet, Opus по слову владельца · **Assignee:** developer
- **Module contract:** публичный API не меняется: `RobotIoPlugin.pause(ctx)` / `resume(ctx)` — переопределения базовых (`base.py:1549`, `:1564`)
- **Ветка:** `feat/rio1b-pause` от `feat/rio1-impl` (`b37ba0686`); дерево `.claude/worktrees/rio1b-dev`
- **Dependencies:** RIO1 (повтор при `executor_busy`). Блокирует слияние RIO1 в `main`.
- **Gate:** `reviewer(concurrency)` по образцу RIO1 (`pre_report_gate.py`).

TASK: RIO1b — при `pause(ctx)` плагина `robot_io` сбросить очередь заданий и остановить повтор, чтобы после паузы прогона по `run_event` роботу не ушло ни одно ждавшее задание     PLAN: plans/2026-11-30_device-signal-foundation/plan.md

ПРОБЛЕМА (воспроизведено на настоящем коде, двойник робота): шаг «Стоп» прогона = `device_safe_stop_all` → `run_event.clear()` → оркестратор
зовёт `plugin.pause(ctx)` (`plugin_orchestrator.py:408`). У `RobotIoPlugin` своего `pause` нет (базовый — пустышка, `PAUSED` ставит
`_do_pause`, `base.py:1675`), а повтор после `executor_busy` (`_forward_job`, `_wait_to_retry`) и очередь `_deque` смотрят лишь на
`stop_event`, `_closed` и `pause_event`. Итог: задания из повтора и очереди уходят роботу после СТОПа (777/778/779 дошли до двойника, хаб уже
PAUSED). Громко отбрасываются только задания в окне закрытого приёма и при `shutdown`.

DESIGN:
  Общее. `pause(ctx)` зовётся на ЛЮБОЕ снятие `run_event`: шаг «Стоп», fault, потеря готовности (tick), apply рецепта
  (`process_manager_process.py:1164`). Сброс очереди на любую паузу выбран потому, что ждавшие задания несут устаревшие координаты ленты
  (`OPEN_QUESTIONS.md:3004`): после паузы их нельзя исполнять. Решение владельца 2026-12-09 говорит только про СТОП; расширение на любую паузу
  — решение лида, владельцу подтвердить при приёмке.
  Д1. `RobotIoPlugin.pause(ctx)` (переопределение; зовёт базовое `pause(ctx)`). Под `_deque_lock`: берёт все задания из `_deque`, ставит
      `_paused = True`, увеличивает `_pause_epoch` (целое), обнуляет `queue_len`. ПОСЛЕ освобождения замка (инвариант модуля: отчёты и
      state — вне `_deque_lock`, `plugin.py:97, :124, :194`): `jobs_dropped += N` (счётчик, которым `shutdown` учитывает то же; `jobs_preempted`
      НЕ менять — он только для отказа хаба `preempted`), одна запись `report_error` на всю снятую очередь (агрегат, как `_report_cancelled`)
      и `last_dropped_job`. `pause` учитывает ТОЛЬКО снятую из `_deque` очередь; задание в руках форвардера учитывает сам форвардер
      по Д2 (одна запись), задание в полёте — по Д5. Литерал «пауза прогона» дословно и в `last_dropped_job`, и в тексте записи health
      (ключ контекста записи свободный, но не `cancelled` и не `retry_stopped`). Причина — «пауза прогона»: почему — чтобы журнал и владелец отличали паузу от останова. Пустая очередь и нет
      задания в руках → ноль записей и ноль изменения счётчиков (breaker: каждый `report_error` кормит его, 5 подряд = degraded,
      `OPEN_QUESTIONS.md:2993-2996`). `pause` быстрый: не ждёт форвардера, не зовёт хаб (шаг «Стоп» ждёт `paused`, `_wait_all_paused`
      `:2159`; зависший хук держит замок сверки). Повторный `pause` при уже стоящем `_paused` ничего не учитывает второй раз.
      После взвода флага `pause` не бросает наружу: учёт и публикация — в `try`, ошибка → `ctx.log_error` (иначе `state` остаётся RUNNING,
      `_do_resume` не зовётся: `due = state is PAUSED`, `:437`, и `_paused` залипает навсегда).
  Д2. Задание в руках форвардера (запрос не в полёте). Форвардер запоминает `epoch` при взятии задания под `_deque_lock` (`popleft`,
      `:314-320`). Проверка: первая строка цикла `while True` в `_forward_job` (до `client.request`, после вычисления `label`; `_label`
      уже снят) и каждый срез `_wait_to_retry`: `_paused` или `epoch != _pause_epoch` → задание учитывается потерянным (`jobs_dropped` +1,
      одна запись, причина «пауза прогона»), роботу не отправляется. Эпоха нужна потому, что `pause → resume` внутри одного запроса
      (до `_HUB_REQUEST_TIMEOUT` = 1,0 с, `:42`) снимает булев флаг, а ответ `executor_busy` повторил бы задание уже после СТОПа.
      `_wait_to_retry` возвращает False и на паузу, и на останов (`:390-392` пишет «останов»): различать по состоянию — `stop_event`/
      `_closed` главнее; иначе пауза. Текст причины и `last_dropped_job` разные для останова и паузы.
  Д3. Пока `_paused` стоит, новое задание в `_enqueue` не принимается: учёт как в Д1 (одна запись на отказ, `jobs_dropped` +1),
      без исключения наружу. Почему: `PAUSED` уже режет `process()` (`plugin_runner.py:221-233`), Д3 закрывает только гонку «хук идёт, `state`
      ещё RUNNING». После `resume()` новые задания принимаются без потерь.
  Д4. `resume(ctx)` (переопределение; зовёт базовое) снимает `_paused`. Эпоха НЕ откатывается. Сброшенное не возвращается. `resume` без
      предшествующего `pause` ничего не меняет. Почему: снятый флаг — единственный признак «можно принимать».
  Д5. Задание, уже отправленное в хаб (запрос в полёте) к моменту `pause`: ответ `ok` → `jobs_forwarded` +1, не теряется; ответ
      `executor_busy` → повтор не делается (по Д2 эпоха сменилась), задание учитывается потерянным один раз; прочий отказ → как раньше
      (`hub_errors` +1). Отзыв отправленного — остаток.
  Д6. `pause_event` (пауза воркеров, `worker.pause_all`) и `shutdown` не меняются по поведению. `_report_cancelled` параметризуется (причина,
      тексты), дефолты и тексты останова не меняются: они закреплены в `test_robot_io_hub_busy.py:244+` и `test_stop_accounting_*`.
      `pause` затем `shutdown`: каждое задание учтено один раз. `registers.py`, `config.py` и ключи `_publish_state` не трогать (новых
      счётчиков нет). `_paused`, `_pause_epoch` объявляются в `configure()` рядом с `_closed` (`:100`); `start()` их не сбрасывает.

FILES: `Plugins/io/robot_io/plugin.py` (докстринг класса, `pause`/`resume`, проверки в `_enqueue`/`_forward_job`/`_wait_to_retry`,
  параметризация `_report_cancelled`); новый тест `Plugins/io/robot_io/tests/test_robot_io_pause_drop.py`; ADR-DH-019 в
  `Services/device_hub/DECISIONS.md` (последний там ADR-DH-017; 018 занят F1b на другой ветке — при слиянии сверка номеров; записей RIO1
  в `*DECISIONS.md` нет, у `robot_io` нет README/STATUS/DECISIONS); новый отчёт `docs/reports/kimi-2026-12-04/servo/RIO1b-final.md`
  (каталога в дереве нет — создать).

REDS (литералы; стенд — `_Rig` из `test_robot_io_hub_busy.py` и фейк `_Hub` из `test_rio1_blind_acceptance.py` (`hooks[i]`, `len(hub.calls)`);
  «роботу ноль» = хабу ноль запросов `robot_enqueue_job`). Тесты зовут `plugin.pause(ctx)` и `plugin._do_pause(ctx)` при `plugin.state=RUNNING`.
  1. Повтор после `executor_busy`, затем `pause(ctx)`, затем робот свободен → хабу после паузы ноль новых `robot_enqueue_job`; `jobs_dropped` +1,
     `jobs_forwarded == 0`, `jobs_preempted == 0`.
  2. Очередь из трёх заданий (одно в руках, два в `_deque`), `pause(ctx)` → хабу ноль; `jobs_dropped == 3`; `last_dropped_job` и
     контекст записи health содержат литерал причины паузы (не «отменено при останове»); записей не больше двух (агрегат очереди + задание в руках).
  3. После `pause + resume` новое задание уходит как обычно (`jobs_forwarded == 1`); сброшенные не возвращаются.
  4. Во время `_paused` `_enqueue` нового задания: хабу ноль, `jobs_dropped` +1, исключения нет.
  5. `pause_event` без `pause`: задание ждёт и уходит после снятия (сценарий Е без изменений).
  6. `shutdown` как раньше: все три учтены (тексты и счётчики по старым файлам тестов, которые зелёные без правки). `pause`, затем `shutdown`:
     `jobs_dropped == N` один раз.
  7. Гонка: `pause(ctx)` из другого потока при активном форвардере и повторе — ни зависания (поток-демон, join с дедлайном), ни двойного
     учёта: `jobs_dropped == N`, `jobs_forwarded == 0`, `_in_flight is None`. Отдельно: `pause(ctx)` зовётся из потока форвардера
     (`hooks[0]` зовёт `plugin.pause(ctx)`) — взаимоблокировки нет.
  8. Задание в полёте: 8a ответ `ok` → `jobs_forwarded == 1`, `jobs_dropped == 0`; 8b ответ `executor_busy` → запросов ровно 1, `jobs_dropped == 1`,
     причина пауза; 8c отказ хаба → `hub_errors` +1.
  9. Мигание: `pause → resume` внутри одного запроса, ответ `executor_busy` → задание не повторяется, `jobs_dropped == 1` (эпоха).
  10. Тишина: `pause` на пустой очереди и до первого задания; повторный `pause`; `resume` без `pause` → ноль записей, счётчики не меняются.
  11. Отказ в `pause`: ошибка учёта (подмена `report_error`, бросающая) не выпускается наружу, после неё `resume(ctx)` снимает флаг и
     новое задание уходит.
  12. Сквозной: настоящий `PluginOrchestrator` + `MockProcessServices` (как `Layout` в повторе): `run_event.clear()` → `PAUSED`, ждавшее
     задание сброшено; `run_event.set()` → `RUNNING`, новое задание уходит (фейк-стенду нужен один настоящий).

ИНЪЕКЦИИ (прогнозы пишет лид до прогона): (1) `pause` не чистит `_deque`; (2) проверка флага/эпохи убрана из `_wait_to_retry`; (3) `_enqueue`
  не проверяет `_paused`; (4) `resume` не снимает флаг; (5) учёт задания дважды; (6) очистка `_deque` вне замка; (7) эпоха не проверяется
  (только булев флаг); (8) `pause` бросает после взвода флага; (9) проверка перед `client.request` убрана; (10) `_report_cancelled`
  теряет дефолтный текст останова.

OUT OF SCOPE: драйвер робота v2 и его `park` (S1); отзыв уже отправленных заданий; изменения хаба и `CommandManager`; `pause_event`;
  сценарии А1 и В2 воспроизведения — это keyed `robot_stop`, `run_event` не трогается и `pause` не вызывается (`reconcile_run_event` только
  в `plugin_orchestrator.py:408`): RIO1b их не лечит, обещание «после СТОП ничего не уходит» относится к СТОПу по `run_event`.

ПРИЁМКА: `pytest -q --tb=short Plugins/io/robot_io/tests` через `machine_gate.sh medium <сессия>` (старые файлы зелёные без правки) и
  `ruff check -q Plugins/io/robot_io`.

ОСТАТОК: (а) окно «шаг `pre_stop` → `pause`»: `device_safe_stop_all` идёт при взведённом `run_event`, затем `clear`, опрос 0,05 с и хук
  (`_run_stop_sequence` `:2111-2112`); в этом окне повтор (период 0,2 с) может уйти на освободившегося робота — RIO1b его не закрывает,
  долю не измеряли; (б) отправленное задание не отзывается; (в) нет предела возраста задания на пути `pause_event` (OQ №4); вклад в breaker
  (OQ №2) ограничен агрегатом; (г) на живом роботе не проверялось; (д) сброс на любую паузу — решение лида, владельцу подтвердить.
