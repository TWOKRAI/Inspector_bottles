# Task F1g: общая команда не отправляет долю прибору, остановленному после её приёма

> **Бриф заведён задним числом 2026-12-06.** Задача уже реализована на ветке `feat/kimi-servo` (`9cad29b55`..`cfc0439f9`)
> по брифу исполнителя `docs/reports/kimi-2026-12-04/servo/F1g-brief.md` (в той же ветке). Имена `stopped_after` и
> `_preempt_accept` — трактовка исполнителя: источники их не дают. В `main` код не влит.

- **Level:** Senior · **Assignee:** исполнитель F1g <!-- lint-language: allow -->
- **Module contract:** public-api-change (`CommandManager.stopped_after`)
- **Статус:** ревью `servo-f1.md` 2026-12-05 — APPROVED с мелкими замечаниями; `cto` 2026-12-05 — принять; номер приёма
  не отдавать наблюдателям (доводка ниже, не сделана). `pre_report_gate.py` не зелёный (C-141, инструмент);
  слепого тестера не было; полный каталог `command_module/tests` не прогонялся
- **Dependencies:** F1c. Перед F1t. Волна 1б без F1g не вливается. Правило — `design.md` §8 п.8; вердикт
  `reports/F1c.cto-park-all.md`

TASK: F1g — доля прибора D в общей команде (`targets: "all"`), принятой до СТОП D и ещё не отправленной, не отправляется     PLAN: plans/2026-11-30_device-signal-foundation/plan.md

DESIGN (реализован; перенесён из брифа исполнителя):
  Д1. В `CommandManager` — монотонный номер приёма команды стоп-класса и отображение `(preempts-исполнитель, ключ
      прибора) -> номер последнего СТОП`; чтение и запись под одним коротким замком, без вызовов под замком.
  Д2. Стоп с `key_from`: номер записывается ДО `cancel_pending` и ДО обработчика. Повтор СТОП нового номера не
      получает. Стоп без годного ключа отображение не меняет.
  Д3. Общая команда (`preempts`, `targets="all"`) получает номер приёма ДО снятия; в КОПИЮ сообщения добавляется
      ключ `_preempt_accept: int`. Исходные `message` и `data` не меняются; присланный извне ключ перезаписывается.
  Д4. `CommandManager.stopped_after(message: dict, executor_name: str, key: str) -> bool` — `True`, если последний
      СТОП `(executor_name, key)` имеет строго больший номер, чем приём общей команды. Нет номера, `bool`,
      отрицательное, не `int` — `ValueError`.
  Д5. Подключение — F1t: `device_safe_stop_all` регистрируется с `expects_full_message=True`, перед `safe_stop`
      прибора D зовёт `stopped_after(message, "device_io", D)`; `True` — результат D `{"status": "skipped",
      "reason": "stopped"}` без вызова драйвера.
  Д6. История стопов живёт одно воплощение `CommandManager`. Номера не уходят в metadata, логи и ответ.

FILES (изменены): `command_module/core/command_manager.py`, `command_module/interfaces.py`, `command_module/README.md`,
  `command_module/DECISIONS.md` (дополнение ADR-CMD-009), `command_module/tests/test_preempt_stop_all.py` (новый) —
  всё под `multiprocess_framework/modules/`.

LITERALS (тесты `test_preempt_stop_all.py::`):
  - `test_t1_second_common_skips_stopped_device`: первая общая уже отправила D `park`, вторая принята до `stop D` ->
    провод D `['park','stop']`; второй ответ `devices.D == {"status": "skipped", "reason": "stopped"}`.
  - `test_t2_common_waiting_then_stop_never_calls_device`: общая ждёт занятый `device_stop`, затем `stop D` -> провод D
    `['stop']`, доля `skipped/stopped`.
  - `test_t3_stop_before_common_works_as_usual`: `stop D`, затем общая -> `['stop','park']`, доля `{"status": "ok"}`.
  - `test_other_key_stop_does_not_skip`: СТОП другого ключа не пропускает D; стоп D через другой исполнитель не влияет
    на запрос `(device_io, D)`.
  - `test_stop_number_exists_before_cancel_and_handler`: во время `cancel_pending` и внутри обработчика СТОП уже виден.
  - `test_bad_or_spoofed_accept_token_is_loud`: нет номера / `bool` / отрицательный -> `ValueError`; подсунутый номер
    перезаписан.

ЧТО ПОЛУЧЕНО (отчёт исполнителя и ревью): ревьюер прогнал новые тесты F1p+F1g — `19 passed`, старые 128 — зелёные.
  Инъекции исполнителя J1, J2, J4, J5 совпали с предсказанием; J3 (`>=` вместо `>`) выжил: при одном счётчике номера
  не совпадают, мутант эквивалентен (ревью согласно, LOW).

ДОВОДКА (не сделана):
  1. **Наблюдатели видят номер приёма** (ревью g1; на `feat/kimi-servo` подтверждено чтением: копия с
     `_preempt_accept` уходит в `_dispatch_command`, а тот передаёт `message` в `_notify`). Это против Д6, журнал 4.1
     увидит номер. `cto`: наблюдателям номер не отдавать. Исправление: наблюдатели получают сообщение без
     `_preempt_accept`, обработчик общей команды — с ним. Литерал: общая команда `targets: "all"` при подписанном
     наблюдателе -> ни в одной фазе в сообщении наблюдателя нет ключа `_preempt_accept`; `stopped_after` в обработчике
     работает как раньше. Проверить и путь повтора. Не прогонялось.
  2. Строка в README `command_module`: история `_last_keyed_stop` растёт по числу разных ключей за жизнь менеджера
     (ревью g2; рост не измерялся).

OUT OF SCOPE: хаб и `DeviceManager.safe_stop_all` (F1t); причина `park.failed` и экран «робот не дошёл домой» (N7)
ОСТАТОК: окно между запросом `stopped_after` и вызовом драйвера механизм не закрывает (`reports/F1c.cto-park-all.md`)
