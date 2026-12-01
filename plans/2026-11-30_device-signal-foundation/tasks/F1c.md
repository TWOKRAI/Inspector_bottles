# Task F1c: команды класса «стоп» — `preempts` в `CommandManager` (правило П-СТОП)

- **Level:** Senior+ · **Assignee:** teamlead <!-- lint-language: allow -->
- **Module contract:** public-api-change (`register_command(preempts=…)`, ключ `preempt_repeat` в `ctx` наблюдателя;
  служебная запись `KeyedExecutor` больше не исполняется на месте)
- **Gate:** `pre_report_gate.py`
- **Dependencies:** F1k (ветка задачи построена на `feat/dsf-f1k-keyed-preempt`). Перед F1p, F1a. Журнал 1.3g уже в `main`.
  `plugins/base.py`: F1c → F1p → F8f. В `main` — только вместе с волной 1б после стенда S1

TASK: F1c — механизм П-СТОП во framework: снять ждущие команды прибора, выполнить стоп, повторить его после исполняемой     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
ROLE: teamlead
CHAIN: lead(DESIGN) -> tester(RED слепо по ACCEPTANCE) -> you(GREEN, хазард-тесты, break-injection) -> reviewer(concurrency, IPC)

## Проект: регистрация и порядок СТОП (Д1, Д2)

DESIGN (decided by the lead — you type it, you do not derive it):
  Д1. `register_command(..., preempts: str | None = None)`: имя исполнителя процесса, чьи ждущие операции снимаются
      (разрешается при регистрации через реестр `executors`).
      Допустимы ровно два сочетания: (а) `preempts` + `key_from`, БЕЗ своего `executor` — «вне очереди», поток приёма;
      (б) `preempts` + `targets="all"`, свой `executor` по желанию (так F1a регистрирует `robot_park_all`).
      Отказ регистрации (`False` + один WARNING, команда не зарегистрирована, значения негодных аргументов в тексте нет):
      `preempts` не непустая `str`; нет реестра или имени в нём; у найденного нет вызываемого `cancel_pending`
      (адаптеры PM); нет ни `key_from`, ни `targets`, или заданы оба; `key_from` вместе с `executor`; `executor` — тот же
      объект, что и `preempts`; `key_from` вместе с `metadata.manages_own_reply` (ревью стадии 5: обработчик, отвечающий
      сам, на повторе отвечал бы на тот же запрос второй раз). Правило «`key_from`/`targets` без `executor` — ошибка» снимается только при `preempts`.
  Д2. `handle_command` команды с `preempts` (порядок — п.6 П-СТОП):
      (а) СНАЧАЛА, на потоке `handle_command` и до любой подачи: `cancelled, busy = ex.cancel_pending(key)`; ключ —
          `frozenset({data[key_from]})`, при `targets="all"` — `None`. Делается и с `reply`, и без него.
      (б) Затем обработчик — как без `preempts`: тот же путь (синхронный либо свой исполнитель), тот же ответ байт в байт.
      (в) Повтор — только при `key_from` и `busy`: `ex.submit(<действие>, key, <свой reply>, sticky=<имя>)` после
          обработчика, в `finally` — независимо от его исхода (ответ-ошибка, `Exception`, `BaseException`). Имя — `"stop:" + <имя команды>`
          (владелец 2026-12-01, вопрос 10: повторять обе по порядку, не только последнюю; в приёмках 10 и 13 действует
          первый литерал). Повтор получает снимок сообщения (поверхностная копия `message` и `message["data"]`), снятый ДО первого
          обработчика. Действие повтора ловит `BaseException` и пишет одну ERROR (исход — как неуспешный ответ): иначе
          `SystemExit` обработчика на рабочем `io` закрыл бы очередь ВСЕХ приборов.
          `targets="all"`: своего повтора нет, чужие повторы не снимаются.
          Повтор НЕ ставится, если стоп вызван из самого повтора того же ключа на ТОМ ЖЕ исполнителе (поток уже
          исполняет повтор с пересекающимся ключом): ключ держит он сам, а иначе обработчик, зовущий свой же стоп, ставил бы повторы
          бесконечно и снимал все следующие команды прибора (ревью стадии 5).
      (г) Нет годного ключа в `data` (вариант `key_from`): снятия и повтора нет, обработчик вызван как без `preempts`,
          один WARNING (значение поля не в тексте). Отказа `key_missing` здесь НЕТ.
      (д) `cancel_pending` бросил (`Exception` или `BaseException`): считать `busy = True`, обработчик всё равно вызвать и
          повтор поставить; `Exception` — одна ERROR и обычный ответ; `BaseException` — пробросить после обработчика и повтора.
      (е) Свой исполнитель (вариант `targets="all"`) может отказать `executor_busy` / `system_stopping` уже после снятия:
          снятые остаются снятыми, ответ — как у любой команды с исполнителем. Это не нарушение П-СТОП п.5 (он про команды
          без своего исполнителя).

## Проект: наблюдение, опции, исполнитель (Д3–Д7)

  Д3. Наблюдатель: в `ctx` ключ `preempt_repeat: bool` ЕСТЬ ВСЕГДА (11 ключей), `True` только у повтора. Значение идёт
      аргументом `_notify` из замыкания повтора, не полем `message`. Не `origin`, `sender`, `author`, `refused_by`.
      Снятые — фаза `refused`, `refused_by = "preempted"` (это уже даёт нынешний путь отказа исполнителя).
      Исходы повтора: исполнился — как обычная команда (`received`/`finished`, метрики, WARNING при неуспехе пишет
      `_finish_command`, второго своего WARNING нет); не исполнился с `preempted` (заменён более поздним повтором) —
      МОЛЧА: ни WARNING, ни метрики ошибок, ни фазы; не исполнился с другим отказом — один WARNING, метрика ошибок, фаза
      `refused` с этим кодом и `preempt_repeat = True`. Ответ повтора отправителю не идёт никогда.
  Д4. `plugins/base.py`: `preempts` в `_COMMAND_OPTION_KEYS`. Регистрация отказана, и среди опций БЫЛ `preempts` —
      одна строка ERROR вместо INFO (защита СТОП пропала — это не может быть тихо); без `preempts` — как сегодня.
      Запасная регистрация прежняя: синхронная, `metadata` сохранена. Дополнить docstring `command_options`.
  Д5. ADR `command_module/DECISIONS.md`: правило П-СТОП (`design.md` §8); принцип «стоп важнее связанного пуска»
      (IEC 60204-1, по памяти — номер пункта не цитировать); «ctx — 11 ключей» (снимает «9 ключей» в прежнем ADR);
      остатки: медленный `reply` снятой команды задерживает СТОП; правило рассчитано на один поток приёма; повтор идёт на
      рабочем исполнителя и может пересечься с новым СТОП на потоке приёма — обработчик стоп-класса обязан быть
      потокобезопасным. Эти остатки — и в README.
  Д6. Успешная регистрация с `preempts` кладёт `metadata["preempts"] = <имя исполнителя>` (по нему хаб проверяет защиту,
      F1a Д7). Ключ `preempts` из переданной вызывающим `metadata` убирается всегда — в `register_command` и в
      `overwrite_command`; `update_command_metadata` чужое значение не принимает и настоящее не стирает.
      `metadata["executor"]` для команды без своего исполнителя НЕ ставится (по нему роутер решает, передавать ли
      `reply`). `overwrite_command` снимает и привязку `preempts`.
  Д7. `KeyedExecutor`: служебная запись (`sticky`) НИКОГДА не исполняется на месте — и при подаче из `action` того же
      исполнителя встаёт в очередь (замена по имени действует, `submit` -> `True`). Причина: на месте повтор СТОП
      исполнялся раньше конца прерываемой операции. Меняет F1k Д6: поправить docstring, `interfaces.py`, README,
      DECISIONS `worker_module`, тест `test_h3a_sticky_reentry_in_place_does_not_replace` (приёмка 23). В docstring и
      `interfaces.py` добавить: `action` не вправе ждать `reply` служебной записи — она встанет за ним в очередь.

## Файлы и красные

FILES (complete list — nothing else; need another file -> stop and ask the lead):
  1. `multiprocess_framework/modules/command_module/core/command_manager.py` — Д1–Д3, Д6
  2. `multiprocess_framework/modules/process_module/plugins/base.py` — Д4
  3. `multiprocess_framework/modules/command_module/tests/test_preempt_stop.py` — новый
  4. `multiprocess_framework/modules/process_module/tests/test_plugin_preempt_options.py` — новый (Д4)
  5. `multiprocess_framework/modules/command_module/DECISIONS.md` — Д5
  6. `multiprocess_framework/modules/command_module/README.md` — `preempts` в регистрации, `ctx` (`:148-150`), остатки
  7. `multiprocess_framework/modules/command_module/interfaces.py` — `preempts` в описании регистрации, `ctx` (`~:209`)
  8. `multiprocess_framework/modules/worker_module/keyed_executor.py`, `interfaces.py`, `README.md`, `DECISIONS.md` — Д7
  9. `multiprocess_framework/modules/worker_module/tests/test_keyed_executor_preempt_hazards.py` — только h3a (Д7)
  10. `multiprocess_framework/modules/process_module/README.md` — запасной путь опций (`~:1038`), ADR-PM-056 дополнить
      строкой в `process_module/DECISIONS.md`
  11. ТОЛЬКО добавить `"preempt_repeat"` в точный список ключей `ctx`: `command_module/tests/test_command_observer.py`,
      `..._hazards.py`, `..._unknown.py`
  12. `Services/journal/tests/test_command_origin.py` (`:59`, `:392`) — то же одно слово. Файл полосы «Журнал»: править
      разрешено координатором 2026-12-01: слово по алфавиту, назвать правку в сообщении коммита
  После правки `DECISIONS.md` — `python -m scripts.sync`.

REDS (predicted red tests, <= 10, `path::test_name`):
  - .../test_preempt_stop.py::test_rule1_waiting_preempted · ::test_rule2_running_then_repeat · ::test_rule3_after_stop_runs
  - ::test_rule5_stop_reply_unchanged · ::test_rule6_cancel_before_handler
  - ::test_rule7_idle_one_stop · ::test_targets_all_no_repeat · ::test_ctx_preempt_repeat
  - ::test_repeat_over_global_ceiling
  - .../test_plugin_preempt_options.py::test_refused_preempts_logs_one_error
  Остальные пункты приёмки — свои имена тестера, каждый пункт назван в докстринге теста.

## Приёмка: порядок на проводе

ACCEPTANCE (настоящие `CommandManager`, `KeyedExecutor`; литералы — правило `design.md` §8):
  Общие фейки: у прибора свой «провод» (список). `status` — медленная: ждёт события теста, затем пишет `'status'`.
  `run` пишет `'run'` и ставит ленту RUNNING; `stop` пишет `'stop'` и ставит STOPPED. Все обычные — с исполнителем
  `io` и `key_from="device_id"`; `stop` — `preempts="io"`, `key_from="device_id"`, без своего исполнителя.
  Названные «исполняемыми» `run` и `move` тоже ждут события теста и пишут своё имя после него. `park`,
  `clear_queue` — стоп-класс, как `stop`: пишут своё имя сразу.
  1. `io` с `max_workers=2`: исполняются `status` A и `status` B; ждут `run` A, `status` A, `status` B; `stop` A;
     отпустить -> провод A `['stop','status','stop']`, лента STOPPED; ждущие `run` A и `status` A получают
     `{"success": False, "error": "preempted"}` по одному разу (это и есть «снято 2»), обработчик не вызван; оба `status` B
     — успех
  2. `run` A взят рабочим, на провод не вышел -> `['stop','run','stop']`; `run`, поданный после `stop` ->
     `['stop','run','stop','run']`; пустая очередь -> `['stop']`
  3. исполняется `status` A, ждёт `run` A; обработчик `stop` после записи `'stop'` САМ отпускает `status` и держится ещё
     0,3 с -> провод `['stop','status','stop']`. Должно краснеть при снятии ПОСЛЕ обработчика (`['stop','status','run']`,
     лента RUNNING)
  4. ответ `stop` при полной очереди `io` и при обычной — байт в байт ответ той же команды без `preempts`; `executor_busy`
     и `preempted` `stop` не получает
  5. `io` с `max_workers=1`; `targets="all"` + `preempts="io"` (обработчик пишет `'park'` в провод R): исполняется `status` A, ждут `run` A и
     `run` B -> обе ждущие `preempted`, R `['park']`, после отпускания A `['status']` — повтора нет
  6. `ctx` (`stop` зарегистрирован с `metadata={"observe": "full"}`; исполняется `status` того же прибора): первый прогон — `preempt_repeat` `False`, повтор —
     `True`; снятые — `refused`, `refused_by == "preempted"`, `preempt_repeat` `False`
  7. `base.py`: хук отдаёт `preempts` + `key_from`, регистрация отказана -> ровно одна ERROR; команда зарегистрирована
     синхронной, `metadata` сохранена, ключа `preempts` в ней нет. Отказ опций без `preempts` -> ERROR нет (как сегодня)
  8. `max_workers=2, max_pending=2`, очередь занята ключом B (исполняется `status` B, ждут две), `stop` A при исполняемом
     `run` A -> `['stop','run','stop']`; ответ СТОП прежний; WARNING нет (ни `CommandManager`, ни `keyed_executor.<имя>`)
  9. `get_command_info("stop")["metadata"]["preempts"] == "io"`; ключа `executor` в `metadata` нет; `preempts`,
     подсунутый вызывающим в `metadata` команды без `preempts`, не виден — и через `overwrite_command`, и через
     `update_command_metadata`; последний у `stop` настоящее значение не стирает

## Приёмка: повторы, отказы, края

  10. `move` D исполняется; `stop` D, `clear_queue` D (обе стоп-класса) ->
     `['stop','clear_queue','move','stop','clear_queue']` («только последнюю»: `['stop','clear_queue','move','clear_queue']`)
  11. `run` A исполняется; `stop` A; команда `targets="all"` с `preempts` без своего исполнителя (пишет `'park'` в R) ->
     A `['stop','run','stop']`, R `['park']`, WARNING нет
  12. пять `stop` D при исполняемой `move` -> `['stop','stop','stop','stop','stop','move','stop']`; WARNING нет, метрика
     `command_manager.command.execution.errors` не растёт, фаз `refused` у `stop` нет
  13. `max_workers=1`: `move` D исполняется, ждёт `status` B; `park` D; `move` дошёл, рабочий занят B; `stop` D;
     отпустить B -> `['park','move','stop','park','stop']` («только последнюю»: `['park','move','stop','stop']`)
  14. `park_all`: `{"executor": "stop_ex", "targets": "all", "preempts": "io"}`, `stop_ex` `max_workers=1, max_pending=1`.
     С `reply`: ждущая `run` A получает `preempted` ДО возврата `handle_command`, даже когда `stop_ex` занят; возврат
     `DEFERRED`. Занят и очередь `stop_ex` полна -> ответ `park_all` `executor_busy`, а ждущая `run` A всё равно снята
  15. `stop` без `device_id` -> обработчик вызван и отвечает как без `preempts`; очередь не тронута; один WARNING
  16. `reply` снятой команды бросает свой `BaseException`: остальные снятые получили ответ, обработчик `stop` вызван, при
     исполняемой `status` A провод `['stop','status','stop']`, исключение вышло из `handle_command`
  17. при исполняемой `status` того же прибора обработчик `stop` ТОЛЬКО на первом вызове бросает `Exception` ->
     ответ-ошибка как без `preempts`, повтор поставлен; бросает `BaseException` -> вышло наружу, повтор поставлен.
     Обработчик, бросающий `BaseException` и на повторе -> одна ERROR, команда другого прибора после этого
     исполняется
  18. `stop` D вызван из исполняемой на `io` операции D (без `reply`), после чего она пишет `'move'` ->
     `['stop','move','stop']`
  19. снимок: при исполняемой `status` того же прибора обработчик `stop` на первом прогоне чистит `data` ->
     повтор получает прежний `device_id`
  20. обработчик `stop` закрывает `io` (`request_stop`) при исполняемой операции -> один WARNING о повторе с
     `system_stopping`, фаза `refused` с `preempt_repeat` `True`, ответ СТОП прежний
  21. каждый отказ регистрации из Д1 -> `False`, ровно один WARNING, `get_command_info` пуст
  22. после `overwrite_command` без `preempts` очередь этой командой не снимается
  23. `KeyedExecutor` (меняется h3a): служебная из `action` того же исполнителя встаёт в очередь, `submit` -> `True`,
     ждущая с тем же именем получает `preempted` до возврата, провод `['P','nested']`
  Инъекции: убрать снятие -> 1 и все приёмки с повтором (с ним пропадает `busy`); убрать повтор -> 2; снятие после
  обработчика -> 3; повтор без метки -> 6; повтор без `sticky` -> 8, 10, 11, 13, 18; имя без команды -> 10, 13;
  служебная снова на месте -> 18, 23; не считать `busy` при исключении -> 16; повтор не в `finally` -> 17; без
  снимка -> 19; заменённый повтор идёт обычным путём отказа -> 12; снятие после подачи в свой исполнитель -> 14;
  повтор не ловит `BaseException` -> 17.

## Прогоны и ловушки

TESTS: свои новые файлы — `light` (окно не нужно):
  `M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" PYTHONUTF8=1 bash $M/scripts/machine_gate.sh light <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short -p no:cacheprovider <файл>`
  Каталоги `command_module/tests`, `worker_module/tests`, `process_module/tests`, `Services/journal/tests`,
  `Plugins/hub/device_hub/tests` — по одному, только в окне (framework — в списке замеряемых, `process_module` — heavy).

OUT OF SCOPE: хаб (F1a); писатель журнала (4.1); проход паузы `system.run.stop` и аварии (F1p, П-ПАУЗА)
TRAPS: зонды `cto` (scratchpad `cto_stop_rule*.py`, `cto_stop_order.py`) — прототипы, не код; команды из нескольких потоков
  приёма — опровергатель (`design.md` §9); не вернувшаяся операция — повтора нет; `register_command` принимает `**kwargs` —
  неописанный параметр проглатывается молча.
HANDOFF IN: reports/F1c.review-r1.md
