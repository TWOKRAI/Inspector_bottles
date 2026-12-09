# Task F1p-R: переделка прохода паузы — убрать барьер, ввести «приём закрыт»

- **Level:** Senior+ · **Assignee:** исполнитель F1p (тот же); приёмка — слепой тестер Claude, отдельная сессия <!-- lint-language: allow -->
- **Module contract:** public-api-change (`OrderedExecutor.hold/release`, `ExecutorManager.preempt_on_pause`,
  `IProcessServices.executor_manager`, `ProcessModulePlugin.pause_uncommitted`, `_do_pause(commit=…)`)
- **Gate:** `pre_report_gate.py`; `scripts.atlas check`, `sentrux check .` без новых нарушений; инъекции с предсказанием;
  `reviewer` (concurrency); повторная приёмка `cto` на названном SHA — только после неё слияние 1б
- **Dependencies:** F1k, F1c (в `main`); код F1p на ветке `feat/kimi-servo`. Заменяет F1p Д2, Д3, Д5 и источник меченых
  исполнителей из Д1. Перед F1a-доводкой: `worker_module` открывается снова, писатель один — эта задача
- **Источник:** вердикт `cto` 2026-12-05, `docs/reports/kimi-2026-12-04/claude-review/cto-signals-verdict.md` §2, §8;
  решения владельца 2026-12-06 (`owner-decisions.md`: 1а, 7а). Правило — `design.md` §8а, редакция 2

TASK: F1p-R — пока остановка процесса не подтверждена, новая обычная команда приборам не запускается и получает отказ сразу; барьера в очереди нет     PLAN: plans/2026-11-30_device-signal-foundation/plan.md
CHAIN: lead(DESIGN) -> tester(слепая приёмка по этому файлу, RED, до реализации) -> implementer(RED на старом коде,
GREEN, хазард-тесты, break-injection) -> reviewer(concurrency) -> cto(повторная приёмка на SHA)
HANDOFF IN: код F1p (`feat/kimi-servo`); отчёт проверки задания, круг 1 — `claude-review/f1pr-spec-review.md` (F1–F10 внесены)

**Правило тестера и исполнителя.** Тестер пишет приёмочные тесты до реализации и не смотрит код F1p на ветке
исполнителя. Исполнитель приёмочные тесты тестера не правит, не удаляет, не пропускает и не помечает `xfail`. Тест,
который он считает неверным, — вопрос лиду с доказательством (упавшая проверка и строка этого файла).

## Зачем

Проход паузы F1p ждёт конца исполняющейся команды барьером в очереди (`key=None`, `sticky="pause"`). Тесты F1p шли
на одном рабочем потоке, в `base.yaml` их 4. На 4 рабочих получено (зонд `cto`, повторён лидом):

- команда `vfd_run p2`, принятая во время остановки, исполнилась: ответ `ok`, провод p2 `['stop','run','stop']`;
- после неподтверждённой паузы и цели «работа» команда соседнему прибору ждала 1,187 с (без паузы — 0,000 с);
- цель сменилась на «работу» во время ожидания: `pause()` 1 раз, `resume()` 0 раз;
- перечень исполнителей бросает: `pause()` не вызван ни разу, стоп не ушёл ни одному прибору.

## DESIGN (решён `cto`; исполнитель его набирает, а не выводит заново)

### Правило П-ПАУЗА, редакция 2 (заменяет п.3–п.5 в `design.md` §8а)

1. Первый такт паузы: у каждого меченого исполнителя закрыть приём и снять ждущие обычные записи
   (`preempted`); затем `pause()` плагинов.
2. Пока приём закрыт, обычная команда получает `preempted` сразу, в очередь не встаёт. Команды стоп-класса и их
   повторы работают как всегда.
3. Пауза подтверждена тактом, в котором ничего не исполняется и не ждёт повтор стопа: в этом такте `pause()`
   зовётся ещё раз и плагин становится PAUSED. После подтверждения всех плагинов приём открывается.
4. Не подтвердилось за 1,8 с — причина `failure` «пауза не подтверждена», `pause()` повторяется раз в 1,0 с.
5. Цель сменилась на «работу» — приём открывается сразу, а каждому плагину, чей `pause()` уже отработал,
   зовётся `resume()` (один успешный вызов; упавший повторяется раз в 1,0 с). Останавливающийся процесс приём не
   открывает и `resume()` не зовёт.
6. Сбой перечня исполнителей или самого `hold` стоп не отменяет: `pause()` зовётся, пауза не подтверждена,
   причина видна сразу.
7. Исполнители без метки и другие процессы не затронуты.

Инвариант, который проверяют литералы: **последняя запись на проводе перед PAUSED — стоп, выданный, когда ничего
не исполнялось; между первым стопом и PAUSED ни одна новая обычная команда не начата.**

**Решение владельца 1а (2026-12-06):** пока остановка не подтверждена, отклоняется с `preempted` каждая команда,
кроме команд стоп-класса, в том числе «Серво ВЫКЛ» робота v2 (`robot_servo {on: false}`, операция `servo`).
Эта задача закрывает команды, поданные в меченый исполнитель. Команды на потоке приёма вне стоп-класса закрывает
F1a-доводка, п.7 (в эту задачу не входит, тестер F1p-R их не проверяет).

### Контракт (исполнителю не додумывать)

`KeyedExecutor` (`worker_module/keyed_executor.py`), оба метода — в протокол `OrderedExecutor`:

- `hold() -> tuple[int, bool]`. Под замком исполнителя: поставить флаг «приём закрыт»; снять все ждущие обычные
  записи и прочитать «занято» ровно так, как `cancel_pending(None)` (исполняется хоть что-то ИЛИ ждёт служебная
  запись). Ответы `preempted` снятым — вне замка, на вызывающем потоке, в порядке подачи. Идемпотентен. После
  `request_stop` не бросает.
- Пока флаг стоит, `submit` обычной записи (`sticky is None`), если это не вложенная операция на месте:
  `reply({"success": False, "error": "preempted"})` на вызывающем потоке, возврат `False`, WARNING нет.
  Флаг читается под замком исполнителя в том же захвате, в котором запись ставится в очередь или захватывает ключ
  (`inline_if_idle`): после возврата `hold()` обычная не вложенная запись, не попавшая в очередь до него, в очередь не
  встаёт и на месте не исполняется. Ответ `preempted` — вне замка. Литералы эту гонку не ловят: на неё нужен
  хазард-тест исполнителя (FILES п. 12), и её проверяет ревью кода.
  `submit(..., sticky=...)` и вложенная операция работают как раньше. Отказ `system_stopping` (исполнитель закрыт или
  `should_reject()` истинно) проверяется **раньше** флага: остановленный исполнитель отвечает `system_stopping`, а не
  `preempted`.
- `release() -> None`: снять флаг. Идемпотентен, очередь не трогает.
- Свойство только для чтения `held: bool` у исполнителя (и в протоколе `OrderedExecutor`) и тот же ключ `held` в
  записи исполнителя в `ExecutorManager.describe()` (решение лида 2026-12-06).

`ExecutorManager.preempt_on_pause() -> list[OrderedExecutor]`: исполнители с `preempt_on_pause: true` в порядке
конфига; читает только свой реестр. Объявляется и в `IExecutorManager`. Оркестратор и хаб берут метку отсюда, не из
словаря `describe()`.

Исполнитель, в который поданы команды стоп-класса (`executor` вместе с `preempts`), не может быть меченым: при
закрытом приёме стоп получил бы `preempted` и не ушёл бы прибору. Ядро этого не проверяет; проверка — самопроверка
хаба, `tasks/F1a.md`, «Доводка», п.8.

Сервисы процесса: атрибут `executor_manager` объявить в интерфейсе сервисов и в `MockProcessServices`
(сегодня `getattr(..., None)`). Интерфейс — `class IProcessServices(Protocol)` в
`multiprocess_framework/modules/process_module/plugins/interfaces.py:169`; двойник — `class MockProcessServices` в
`multiprocess_framework/modules/process_module/plugins/testing.py:242`.

`ProcessModulePlugin` (`plugins/base.py`): `_do_pause(ctx, commit=False)` после штатного возврата `pause()`
ставит `_pause_uncommitted = True`; `commit=True` его снимает. `_do_resume` зовёт `resume()` при `PAUSED` ИЛИ при
(`RUNNING` и `_pause_uncommitted`). Флаг снимается **только после штатного возврата** `resume()`; бросил — флаг
остаётся, повтор раз в 1,0 с. Пока `pause_uncommitted` истинно и цель «работа», запись отказа `resume` отдаётся в
`reasons` и при состоянии `RUNNING` (сегодня `_hook_failure_reason` гасит запись, когда состояние равно цели).
Свойство только для чтения `pause_uncommitted`.
Сигнатура — `_do_pause(self, ctx, *, commit: bool = True)` (F1p Д4, остаётся): `PAUSED` — только при `commit` и
прежнем `RUNNING`; прочие вызовы без аргумента ведут себя как раньше.

### Такт сверки

`PluginOrchestrator` (`generic/plugin_orchestrator.py`). Состояние под `_reconcile_lock`: `_pause_held`
(список исполнителей с закрытым приёмом), `_pause_since` (время первого занятого такта или `None`). Удалить:
`_pause_barriers`, `_pause_second_pass`, ветку `second`. Один такт при снятом событии и непустом `due`:

```
manager = getattr(services, "executor_manager", None)
listed = True; failed = False
если manager is None: executors = []           # это НЕ сбой
иначе: executors = manager.preempt_on_pause()  # исключение -> executors = [], listed = False, failed = True
если не executors и не failed:                 # меченых нет — сегодняшний цикл без отличий; выход
если listed: _pause_held = executors           # ДО вызовов hold; сбой перечня список не трогает
busy = failed
для каждого executor: (_, occupied) = executor.hold(); busy |= occupied   # исключение -> busy = failed = True
если не busy:  каждому due без ждущего повтора — хук с commit=True;
               все due стали PAUSED -> release() всем, _pause_since = None; выход
если _pause_since is None:                     # первый занятый такт
    _pause_since = now; каждому due без идущего интервала повтора — хук с commit=False;
    если failed -> записать причину сразу;     выход
если не failed и now - _pause_since < 1.8:     # ждём
    каждому due с записью отказа самого pause() (направление «пауза», без своего текста причины) и истёкшим
    интервалом — хук commit=False, при успехе запись стереть
    выход
для каждого due без ждущего повтора:
    есть запись отказа паузы -> хук commit=False, при успехе записать причину заново (повтор через 1.0 с)
    нет записи -> только записать причину (первый раз после срока стоп не дублируется)
```

«Без ждущего повтора» — `not _hook_retry_pending(plugin, True)`. Перед **каждым** хуком проверить `_stopping` и
событие. `_stopping` истинно — прекратить такт в любой ветке. В ветках паузы такт прекращается, если событие взведено;
в ветке «событие взведено» — если событие снова снято. Плагинам вне `due` — `_clear_hook_failure`.

Причина при `failed` пишется только плагину, чей хук прошёл (у упавшего остаётся запись об отказе хука). Сбой перечня
или `hold` — одна ERROR на серию, в тексте только тип исключения; серия кончается тактом, в котором перечень и все
`hold` прошли.

Точки `release()` всем из `_pause_held` (и `_pause_since = None`): событие взведено; `due` пуст. **При `_stopping`
приём не открывается**: такт ничего не делает, флаг умирает вместе с исполнителем (решение лида 7 внизу).
В ветке «событие взведено» сначала `release()` всем, **затем** первый `resume()`; каждый `release()` под своим `try`.
Цикл возобновления берёт плагины `PAUSED` и плагины с `pause_uncommitted` и соблюдает интервал повтора упавшего
`resume()`.
Текст причины без слова «прибор» (ядро приборов не знает): `"pause: пауза не подтверждена — команда ещё
исполняется"`; константа `_PAUSE_PASS_S = 1.8` остаётся. Замок сверки в одном такте держится не дольше суммы хуков
этого такта (у хаба хук до 1,5 с) — расчёт «1,8 < 2,0 с» больше не нужен.

## FILES (полный список; нужен другой файл — стоп и вопрос лиду)

1. `multiprocess_framework/modules/worker_module/keyed_executor.py`
2. `multiprocess_framework/modules/worker_module/interfaces.py`
3. `multiprocess_framework/modules/worker_module/executor_manager.py`
4. `multiprocess_framework/modules/worker_module/tests/test_keyed_executor_hold.py` (новый)
5. `multiprocess_framework/modules/process_module/generic/plugin_orchestrator.py`
6. `multiprocess_framework/modules/process_module/plugins/base.py`
7. `multiprocess_framework/modules/process_module/plugins/interfaces.py` (`IProcessServices`, `:169`) и
   `multiprocess_framework/modules/process_module/plugins/testing.py` (`MockProcessServices`, `:242`)
8. `multiprocess_framework/modules/process_module/tests/test_pause_preempt.py` (переписать стенд и литералы)
9. `multiprocess_framework/modules/process_module/DECISIONS.md` (ADR-PM-071),
   `multiprocess_framework/modules/worker_module/DECISIONS.md`
10. (снят проверкой задания: двойники в `command_module/tests/test_preempt_stop.py` наследуют настоящий исполнитель
    или неполны намеренно; файл не править)
11. `multiprocess_framework/modules/process_module/ARCHITECTURE.md` — копия протокола `IProcessServices`
12. Хазард-тесты исполнителя (новые):
    `multiprocess_framework/modules/process_module/tests/test_pause_preempt_hazards.py`,
    `multiprocess_framework/modules/worker_module/tests/test_keyed_executor_hold_hazards.py`

Приёмки тестера: коммит `cd337bc97` (ветка `tests/f1pr-blind`); взять оба файла оттуда без правок. Импорт
`Services.device_hub` в `test_pause_preempt.py` остаётся (решение лида 2026-12-06).

Файлы 4 и 8 — приёмочные литералы тестера. Правки `design.md` §8а и пометка в `tasks/F1p.md` — сделаны лидом.
В ADR-PM-071 записать два остатка: ответы снятым идут на потоке сверки под замком (при `hold` это только первый
такт); вечно падающий `pause()` держит приём закрытым до цели «работа».

## Стенд приёмки

Настоящие объекты; фейк — только драйвер прибора. **`device_io: {max_workers: 4, preempt_on_pause: true}`, два
прибора `p1`, `p2`** вида ПЧ; для R6 — ещё прибор `g1` вида `gate`. Второй меченый исполнитель для R15:
`create("aux", {"max_workers": 1, "preempt_on_pause": True})`. Сверка идёт тактом 0,05 с из потока теста — помощник `tick_until(условие, срок)`,
каждый такт — вызов `reconcile_run_event()`. «Ровно два вызова сверки» больше не литерал; литерал — число вызовов
`pause()` и срок. Вызов, который может зависнуть, — в daemon-потоке со сроком `join`.

Имена, нужные тесту (все есть в дереве без F1p, кроме помеченных «новое»):

| Что | Как |
|---|---|
| Воркеры | `WorkerManager(name)`, `initialize()` — `multiprocess_framework.modules.worker_module` |
| Исполнители | `ExecutorManager(name, worker_manager=wm)`, `initialize()`, `create("device_io", {"max_workers": 4, "preempt_on_pause": True})`, `get("device_io")`, `describe()` — `…worker_module.executor_manager` |
| Исполнитель напрямую | `KeyedExecutor(name, worker_manager=wm, max_workers=…, should_reject=…)`; `request_stop()`, `shutdown(deadline)`; `submit(action, key: frozenset[str] \| None, reply, *, inline_if_idle=False, sticky=None) -> bool`; `cancel_pending(key)` — `…worker_module.keyed_executor` |
| Команды | `CommandManager(name, executors=em)`, `initialize()` — `…command_module.core.command_manager`; `register_command(name, handler, executor=…, key_from=…, targets=…, preempts=…)`; подача: `handle_command({"command": c, "data": d}, reply=fn)` |
| Менеджер приборов | `DeviceManager(None, spawn=scope.spawn)`, `scope = open_scope(name, budget_s=3.0)` (`…modules.base_manager`); `register_driver_factory(kind, cls)`, `initialize()`, `upsert(entry)`, `connect(id)`, `get_driver(id)`, `call(id, op, args)`, `pause_all(deadline)` — `Services.device_hub.manager` |
| Запись прибора | `{"id": "p1", "name": "p1", "kind": "vfd", "protocol": "", "transport": {"type": "tcp", "host": "127.0.0.1", "port": 50999}}` |
| Драйвер-фейк | наследник `BaseDeviceDriver` (`Services.device_hub.drivers.base`): `pause_action = ("stop", {})`; `is_connected`, `connect()`, `disconnect()`, `tick(stop_event=None)`, `call(op, args) -> {"status": "ok"}`. `call` спит заданную задержку, затем дописывает `op` в свой список — это «провод» прибора. Вид `gate`: `pause_action = None` |
| Плагин-двойник | наследник `ProcessModulePlugin` (`name = "device_hub"`, `category = "hub"`); `configure(ctx)` регистрирует команды; `pause(ctx)` считает вызовы и зовёт `manager.pause_all(time.monotonic() + 1.5)`; `resume(ctx)` считает вызовы |
| Команды двойника | `vfd_run`, `vfd_get_status`: `executor="device_io", key_from="device_id"`; `vfd_stop`: `preempts="device_io", key_from="device_id"`; `robot_park_all`: `executor="device_io", targets="all"`; для `gate`: `gate_open` — как `vfd_run`, `gate_close` — как `vfd_stop`. Обработчик зовёт `manager.call(device_id, op, {})` с `op` = `run` / `get_status` / `stop` / `open` / `close`. Обработчик `robot_park_all` только возвращает `{"status": "ok"}` и на провод не пишет |
| Сервисы | `MockProcessServices(name="devices")` (`…process_module.plugins.testing`); тест задаёт `_current_process_status = "running"`, `_run_event = threading.Event()` (взведён), `_run_watch_enabled = lambda: True`, `device_manager`, `executor_manager`, `worker_manager`, `command_manager` |
| Оркестратор | `PluginOrchestrator(services)` (`…process_module.generic.plugin_orchestrator`); `load_and_configure_managers([{"plugin_class": f"{__name__}.<Класс>", "plugin_name": "device_hub"}])`, `boot()`, `plugins[0]`, `reconcile_run_event()`, `readiness_snapshot()`, `shutdown()` |
| «Пауза» / цель «работа» | `event.clear()` / `event.set()` |
| Наблюдаемое | `plugin.state` (`PluginState.RUNNING` / `PAUSED`, `…plugins.base`); `readiness_snapshot()["paused"]`, `["reasons"]` — элементы `node`, `severity`, `reason`, `source`; провод фейка; список ответов `reply`; число вызовов `pause()` / `resume()` |
| Закрытие | `event.set()`, затем `shutdown` у оркестратора, менеджера приборов, исполнителей, воркеров, команд; `scope.close()` |
| **Новое** | `executor.hold() -> (снято, занято)`, `executor.release()`, `em.preempt_on_pause() -> list`, `em.describe()["executors"]["device_io"]["held"]`, `plugin.pause_uncommitted` |

Отказ снятой или не принятой команды — ровно `{"success": False, "error": "preempted"}`. Успех фейка —
`{"status": "ok"}`. Причина неподтверждённой паузы — элемент `reasons` с `severity == "failure"`, в тексте
«пауза не подтверждена»; полный текст — `pause: пауза не подтверждена — команда ещё исполняется`.

## LITERALS (вход -> ожидаемое)

«Пауза» — `event.clear()` и такты сверки. `t = 0` — первый такт после `event.clear()`. «X исполняется N с» — задержка
фейка N с, и фейк уже вошёл в `call` до паузы. Запись «ждёт» — подана после этого входа и ещё не взята рабочим
(ключ тот же прибор или `targets: "all"`).

| # | Вход | Ожидается |
|---|---|---|
| R1 | `vfd_run p1` исполняется 0,5 с; пауза (такты до PAUSED) | ответ `run` — `{"status": "ok"}`; провод p1 `['stop','run','stop']`; `pause()` ровно 2 раза; плагин PAUSED не позже 0,8 с |
| R2 | `vfd_get_status p1` исполняется 1,0 с; ждут `robot_park_all`, затем `vfd_run p1`; пауза до PAUSED | обе ждущие получают `preempted` по одному разу; провод p1 `['stop','get_status','stop']`; `pause()` ровно 2 раза; PAUSED не позже 1,3 с |
| R3 | `vfd_get_status p1` исполняется 1,0 с; ждёт `vfd_run p1` (без `robot_park_all` — авария без шага `pre_stop`); пауза до PAUSED | `run`: `preempted` один раз; провод p1 `['stop','get_status','stop']`; `pause()` ровно 2 раза; PAUSED не позже 1,3 с |
| R4 | `vfd_get_status p1` исполняется 2,6 с; пауза, такты продолжаются | к 1,6 с причины нет; между 1,8 и 2,0 с причина есть, провод p1 `['stop']`, плагин RUNNING; итог: провод p1 `['stop','get_status','stop']`, `pause()` ровно 2 раза, PAUSED между 2,8 и 3,1 с |
| R5 | очередь пуста; пауза, один такт | провод p1 `['stop']`; PAUSED уже после этого такта; приём открыт (`held` `False`) |
| R6 | прибор `g1` вида `gate` (без `pause_action`); `gate_open g1` исполняется 0,5 с; `gate_close g1`, поданный после входа фейка в `open`; пауза до PAUSED | провод g1 `['close','open','close']`; `pause()` ровно 2 раза; PAUSED не позже 0,8 с |
| R7 | `vfd_run p1` исполняется 0,5 с; сразу после входа фейка в `run` подан `vfd_stop p1`; сразу после него пауза до PAUSED | провод p1 `['stop','stop','run','stop','stop']`; `pause()` ровно 2 раза; PAUSED не позже 0,8 с |
| R8 | `vfd_get_status p1` исполняется 0,6 с; пауза; через 0,2 с `vfd_run p2`; такты до PAUSED | ответ на `run` — `preempted` быстрее 0,05 с от подачи; провод p2 `['stop','stop']`; `pause()` ровно 2 раза; PAUSED не позже 0,9 с |
| R9 | `vfd_get_status p1` исполняется 3,0 с; пауза; такты до появления причины; `event.set()`, такт; `vfd_run p2` | `{"status": "ok"}` быстрее 0,3 с от подачи; `resume()` ровно 1 раз |
| R10 | `vfd_get_status p1` исполняется 4,0 с; пауза, ровно один такт; `vfd_run p2` без новых тактов | `preempted` быстрее 0,05 с; в проводе p2 нет `run` |
| R11 | `vfd_get_status p1` исполняется 1,0 с; пауза, ровно один такт; `event.set()`; 5 тактов; `vfd_run p2` | `pause()` ровно 1 раз, `resume()` ровно 1 раз, плагин RUNNING; ответ `vfd_run p2` — `{"status": "ok"}` |
| R12 | `em.preempt_on_pause` подменён на бросающий; пауза; такт; через 1,1 с ещё такт | после 1-го такта: провод p1 `['stop']`, причина есть; после 2-го: провод p1 `['stop','stop']`, `pause()` ровно 2 раза, плагин RUNNING |
| R13 | пауза доведена до PAUSED (событие остаётся снятым); `vfd_run p2` | `{"status": "ok"}` быстрее 0,3 с (приём открыт) |
| R14 | `vfd_get_status p1` исполняется 1,0 с; пауза, один такт (приём закрыт); затем `em.preempt_on_pause` подменён на бросающий; такт; `event.set()`; такт; `vfd_run p2` | `{"status": "ok"}` быстрее 0,3 с; `em.describe()["executors"]["device_io"]["held"]` — `False`; `resume()` ровно 1 раз; плагин RUNNING |
| R15 | меченые `device_io` и `aux`; `aux.hold` подменён на бросающий `RuntimeError`; пауза, один такт; `event.set()`, такт; `vfd_run p2` | `{"status": "ok"}` быстрее 0,3 с; `held` у `device_io` — `False` |
| R16 | `services.executor_manager = None`; пауза, один такт | плагин PAUSED; `pause()` ровно 1 раз; причин паузы нет |
| R17 | `vfd_get_status p1` исполняется 1,0 с; пауза, ровно один такт; `resume` бросает `RuntimeError` один раз; `event.set()`, такт; через 1,1 с ещё такт | после 1-го такта «работы»: в `reasons` текст «resume() упал: RuntimeError», `pause_uncommitted` `True`; после 2-го: `resume()` ровно 2 раза, `pause_uncommitted` `False`, этой причины нет |
| R18 | `vfd_get_status p1` исполняется 3,0 с; первый вызов `pause()` бросает `RuntimeError` до обращения к приборам; пауза, такты до 1,5 с | `pause()` ровно 2 раза, второй вызов между 1,0 и 1,2 с; провод p1 `['stop']`; плагин RUNNING |
| R19 | `vfd_get_status p1` исполняется 4,0 с; пауза, ровно один такт; `orchestrator.request_stop()`; такт; `event.set()`; такт; `vfd_run p2` | `preempted` быстрее 0,05 с; `held` у `device_io` — `True`; `resume()` ни разу |
| H1 | исполнитель пуст; `hold()`; обычная подача; `release()`; обычная подача | `hold()` -> `(0, False)`; первая подача: `submit` вернул `False`, ответ `preempted` ровно один раз, операция не вызвана; вторая исполнена |
| H2 | `max_workers=1`; исполняется операция с ключом `{"a"}`; ждут вторая с ключом `{"a"}` и третья с ключом `{"b"}`; `hold()` | `hold()` -> `(2, True)`; обе ждущие получают `preempted` в порядке подачи; исполняемая отвечает своим итогом |
| H3 | приём закрыт, одна операция исполняется; `submit(op, <её ключ>, reply, sticky="stop:x")` | запись принята (`submit` вернул `True`), исполнена после текущей |
| H4 | из исполняемой операции при закрытом приёме — вложенная обычная подача с ключом, входящим в ключ родителя | вложенная исполнена на месте, `preempted` нет |
| H5 | `hold()` дважды, `release()` дважды | без ошибок; `held` в `describe()`: `True` после `hold`, `False` после `release` |
| H6 | (а) `hold()`, `request_stop()`, обычная подача; (б) исполнитель с `should_reject=lambda: True`, `hold()`, обычная подача | в обоих случаях `submit` вернул `False`, ответ `{"success": False, "error": "system_stopping"}` ровно один раз |

H1–H6 — `tests/test_keyed_executor_hold.py`; H5 читает `held` через `ExecutorManager.describe()` (решение лида 2).
R1–R19 — `tests/test_pause_preempt.py`.

## Что красное на старом коде

Сначала красные тесты R8–R19 и H1–H6 на коде F1p (ветка `feat/kimi-servo`), потом реализация. **R8, R9, R11, R12
обязаны быть красными** — это зонды `cto` PB, PA, PC, PD. H1–H6 не могут пройти: `hold` там нет. R12 и R14 на коде
F1p упадут не так, как в зонде (`preempt_on_pause` там нет), — по каждому записать фактическую упавшую проверку. По
остальным (R10, R13, R15–R19) цвет не предписан — записать фактический. В дереве без F1p тестер увидит и другие
красные; прогон «красное на старом коде» делает исполнитель на своей ветке, не правя тесты. Зонд, с которого списаны
литералы, — `docs/reports/kimi-2026-12-04/claude-review/cto_probe.py.txt` (улика, не код проекта).

## Что удалить

- `PluginOrchestrator._pause_barriers`, `_pause_second_pass`, ветку `second`, барьер `sticky="pause"`;
- тест `test_barrier_refusal_is_not_confirmation` (его предмета больше нет);
- замечание ревью M4 (ветка «занято во втором захвате») снимается вместе с веткой.

## Что нельзя менять

- `cancel_pending` и правило `sticky`;
- литералы провода R1–R7;
- поведение исполнителей без метки и процесса без меченых исполнителей;
- `_PAUSE_PASS_S = 1.8`; повтор упавшего хука раз в 1,0 с.

## Инъекции (14; предсказание записать до прогона)

Все 14 наборов измерены на прототипе проверкой задания, круг 2 (`claude-review/f1pr-spec-review.md`): расхождений 0.

| # | Поломка | Должны покраснеть |
|---|---|---|
| 1 | убрать ветку отказа в `submit` | R8, R10, R19, H1 |
| 2 | не открывать приём при цели «работа» | R9, R11, R14, R15 |
| 3 | `commit=True` во всех «занятых» ветках | R1, R2, R3, R4, R6, R7, R8, R9, R12, R17, R18 |
| 4 | не звать `resume()` неподтверждённым | R9, R11, R14, R17 |
| 5 | ранний выход при сбое перечня | R12 |
| 6 | убрать вызов хука в первом занятом такте (запись причины при `failed` остаётся) | R1, R2, R3, R4, R6, R7, R8, R9, R11, R12, R14, R17, R18 |
| 7 | `release()` в конце каждого занятого такта | R8, R10, R19 |
| 8 | при сбое перечня затирать `_pause_held` пустым списком | R14 |
| 9 | писать `_pause_held` только в такте без сбоя (после вызовов `hold`) | R15 |
| 10 | считать `executor_manager is None` сбоем | R16 |
| 11 | снимать `_pause_uncommitted` до возврата `resume()` | R17 |
| 12 | не повторять упавший `pause()` внутри окна ожидания | R18 |
| 13 | открывать приём при `_stopping` | R19 |
| 14 | проверять флаг приёма раньше `should_reject` и закрытия | H6 |

## TESTS

`M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles; PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh medium <session> $M/.venv/Scripts/python.exe -m pytest -q --tb=short multiprocess_framework/modules/process_module/tests/test_pause_preempt.py multiprocess_framework/modules/worker_module/tests/test_keyed_executor_hold.py multiprocess_framework/modules/process_module/tests/test_run_watcher.py multiprocess_framework/modules/process_module/tests/test_run_watcher_hazards.py multiprocess_framework/modules/command_module/tests/test_preempt_stop.py`
Исполнитель после реализации добавляет в ту же команду два своих хазард-файла (FILES п.12). У тестера их нет.

## OUT OF SCOPE

Хаб (`Plugins/hub/device_hub`) — F1a-доводка; PM и путь аварии; `_PAUSE_BUDGET_S` хаба; порядок кнопки «Стоп» — F1o.

## Решения лида по открытым вопросам (2026-12-06)

1. Команды на потоке приёма вне стоп-класса (`robot_jog_hold`, v1 `robot_set_servo` и т.п.) — F1a-доводка, п.7. Здесь
   не трогать.
2. `held` — свойство исполнителя и ключ в `ExecutorManager.describe()` (внесено в контракт).
3. Длительности, число `pause()`, сроки PAUSED, число рабочих в H2 — внесены в LITERALS.
4. Провод соседа p2 в R1–R7 и R9–R19 не проверяется.
5. Дыра псевдокода при сбое перечня закрыта: список закрытых приёмов при сбое не затирается (псевдокод, R14,
   инъекция 8). По чтению, до реализации не прогонялась.
6. Копия протокола добавлена в FILES (п. 11); двойник исполнителя (п. 10) снят проверкой задания.
7. **При `_stopping` приём не открывается** (отступление от псевдокода `cto` §2, где `_stopping` — точка открытия).
   Причина: открывать приём останавливающемуся процессу незачем, а защита от команды на проводе не должна держаться на
   порядке регистрации записей в `ProcessModule`. В настоящем процессе этот порядок сегодня безопасен: проба
   `claude-review/f1pr_stop_order_probe.py.txt` на `84f248c10` — в момент записи `plugins-stop` исполнитель уже закрыт,
   подача получает `system_stopping`. Литерал — R19, инъекция 13.
8. Добавлены лидом после круга 1: R18 (повтор упавшего `pause()` в окне ожидания), R19, H6, инъекции 9–14. Измерены
   проверкой задания, круг 2: R1–R19 и H1–H6 на прототипе зелёные.
