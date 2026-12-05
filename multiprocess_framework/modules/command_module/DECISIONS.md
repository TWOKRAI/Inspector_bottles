# command_module — Архитектурные решения

> Ссылки: [`../../DECISIONS.md`](../../DECISIONS.md) (ADR-008 Dict at Boundary)

## ADR-CMD-001 (was ADR-168): CommandManager реализует ICommandManager

**Статус:** принято  
**Дата:** 2026-04-09  
**Контекст:** `ICommandManager(IBaseManager, ABC)` определён в `interfaces.py`, но `CommandManager` не объявлял наследование от него. Все методы интерфейса уже были реализованы.  
**Решение:** Добавить `ICommandManager` в сигнатуру `CommandManager`. `BaseCommandManager` намеренно НЕ реализует `ICommandManager` — это lightweight-класс для тестов с подмножеством API (нет `get_commands_by_tag`, `update_command_metadata`, `update_command_tags`).  
**Последствия:** Формальный контракт. Потребители (ProcessModule) могут типизировать через ICommandManager.

## ADR-CMD-002 (was ADR-169): Удаление legacy backward-compat kwargs

**Статус:** принято  
**Дата:** 2026-04-09  
**Контекст:** `CommandManager.__init__()` принимал `logger_manager`, `error_manager`, `statistics_manager`, `enable_logging`, `enable_error_tracking`, `enable_statistics` для совместимости с предыдущим API. Grep подтвердил: единственный вызывающий код (`ProcessManagers._create_command_manager()`) использует новый API через `managers={}` и `config={}`. 0 внешних вызовов через legacy kwargs.  
**Решение:** Удалить legacy kwargs и блок маппинга (~30 LOC).  
**Последствия:** Упрощение __init__. Если пользовательский код вне фреймворка использовал старый API — потребуется миграция на `managers={}`.

## ADR-CMD-003 (was ADR-170): Удаление dead except+raise в handle_command

**Статус:** принято  
**Дата:** 2026-04-09  
**Контекст:** `handle_command()` оборачивал `dispatcher.dispatch()` в try/except с `raise` на конце. Но `Dispatcher.dispatch()` внутри себя ловит ВСЕ исключения и возвращает `{"status": "error", "reason": "Dispatch failed: ..."}`. Except-блок в CommandManager никогда не выполнялся. Подтверждено в STATUS.md.  
**Решение:** Удалить try/except. Вызывать `dispatcher.dispatch()` напрямую и проверять результат.  
**Последствия:** Упрощение кода. Все 34 теста продолжают работать без изменений.

## ADR-CMD-004 (was ADR-171): Сохранение self.process_name как backward-compat alias

**Статус:** принято  
**Дата:** 2026-04-09  
**Контекст:** `self.process_name = manager_name` — alias для обратной совместимости. Используется в `get_stats()` и тесте `test_initialization`.  
**Решение:** Сохранить alias. Аналогично ADR-161 (worker_module: self.name alias). Причины:
- Минимальная стоимость (1 строка)
- Используется в тесте и get_stats()
- Прототип может использовать в пользовательском коде  
**Последствия:** Alias остаётся. При унификации именования менеджеров — ревизия.

## ADR-CMD-005 (was ADR-172): CommandManager vs ChannelRoutingManager — разные паттерны, синхронный by design

**Статус:** принято  
**Дата:** 2026-04-09  
**Контекст:** Оба класса используют `Dispatcher` (композиция) и наследуют `BaseManager + ObservableMixin`. Возникают два вопроса: (1) не должен ли CommandManager быть наследником CRM? (2) не нужна ли CommandManager собственная async-буферизация?  

**Решение по наследованию:** НЕТ. Это разные паттерны:
- **CRM** = ChannelRegistry + Dispatcher + Buffer → маршрутизация данных **в каналы** (файлы, очереди, сокеты, Prometheus). Наследники: LoggerManager, RouterManager, ErrorManager.
- **CommandManager** = Dispatcher → маршрутизация команд **к обработчикам** (функции). Нет каналов, нет буферов, нет ChannelRegistry.

CRM добавляет channel lifecycle (register/unregister/close), буферизацию (batch/async), normalize_config(). CommandManager ничего из этого не использует.

**Решение по async:** НЕТ. CommandManager — синхронный by design. Обоснование:
1. **Async уже обеспечен выше:** RouterManager (AsyncSender для исходящих, message_processor thread для входящих) буферизует на уровне IPC. CommandManager работает ВНУТРИ потока message_processor.
2. **Команды — быстрые сигналы:** set_fps, start_capture, get_parameters — O(μs). Добавление async для таких операций — overhead без выигрыша.
3. **Тяжёлые handlers — ответственность прикладного кода:** если handler долгий (db.query), он должен поставить задачу в worker thread через WorkerManager, а не блокировать message_processor.
4. **Тройной dispatch (message_dispatcher → CommandManager → Dispatcher) — O(1) × 3:** три dict lookup, суммарно ~1μs. Не bottleneck.

**RouterManager.message_dispatcher — встроенный аналог CommandManager.** В него `ProcessLifecycle._register_commands_with_router()` мостит все зарегистрированные команды. Но message_dispatcher — generic (роутит по command/type), а CommandManager добавляет семантику (register_command, handle_command, get_commands, tags, metadata, timing stats).

**Последствия:** CommandManager остаётся отдельным синхронным модулем без собственного буфера. Интеграция с RouterManager через мост `_register_commands_with_router()` — осознанная. Async-расширение CommandManager не планируется.

## ADR-CMD-006: развилка «исполнить на месте / отдать исполнителю» по регистрации команды (Task 1.9a)

**Статус:** accepted (2026-10-21, Task 1.9a плана `lifecycle-stop-ownership`; решение владельца 2026-10-20 — D1a).
Уточняет ADR-CMD-005: своих потоков у `CommandManager` по-прежнему нет — исполнитель передаётся снаружи.

**Контекст.** Только `CommandManager` знает регистрацию команды, поэтому развилку делает он, а не роутер (CTO р.2).
Граница «сам / отдать» — свойство обработчика (ждёт другой процесс или нет), не вид почты.

**Решение.**
- `register_command(..., executor=None, key_from=None, targets=None)` — только новые необязательные kwarg, прежние
  аргументы и умолчания не меняются. Отказ (`False` + WARNING, команда не зарегистрирована): `executor` не ровно с
  одним из `key_from` / `targets="all"`; `targets` вне `{None, "all"}`; `key_from` / `targets` без `executor`;
  `executor` при `metadata.manages_own_reply` (no-op `reply` проглотил бы отказы `system_stopping` / `executor_busy`).
- Реестр исполнителей `_executors` — вне `metadata` (`get_handler_info` отдаёт `metadata` по ссылке). В `metadata`
  (копия словаря вызывающего) — только строки `executor` (имя), `key_from`, `targets`.
- Ключ извлекает приёмник: `targets="all"` → `None`; `key_from` → `frozenset({data[key_from]})`. Значение не непустая
  `str` → возврат `{"success": False, "error": "key_missing", "command": <имя>}` + WARNING без значения поля;
  обработчик и `reply` не вызываются, и с `reply`, и без (решение лида); роутер отвечает на это как на любой
  синхронный результат.
- `handle_command(message, *, reply=None)` (и `ICommandManager`): команда с исполнителем и `reply` → `action` =
  `dispatcher.dispatch` в обёртке (исключение → `{"status": "error", "reason": ...}`, как у роутера); весь блок после
  диспетчеризации (лог, метрики, длительность) — после исполнения, на потоке исполнителя; `execution.attempts` — при
  подаче; возврат — сентинел `DEFERRED` (экспорт `command_module`). Без `reply` (консоль, тесты, вложенные вызовы) →
  исполнение на месте + один WARNING на имя «исполнено вне очереди ключа»; без `reply` `DEFERRED` не возвращается
  никогда.
- `overwrite_command` снимает исполнителя — команда снова синхронная. `update_command_metadata`, стёршая строку
  `executor`, ведёт к исполнению на месте + WARNING: роутер не передаёт `reply` (ADR-RTR-015), `DEFERRED` не утекает.

- Отказ исполнителя (`system_stopping` / `executor_busy`, `action` не стартовала) — тоже исход команды: CM оборачивает
  `reply` и проводит отказ через блок после диспетчеризации как ошибку (WARNING + метрика `errors`), без метрики
  длительности — исполнения не было (ревью р.1).

**Отвергнуто.** Развилка в роутере (решение владельца 2026-10-20). Объект исполнителя в `metadata` (утёк бы в карточки
и по ссылке). `DEFERRED` без `reply` (инициатор не получил бы ответа). Молчаливый `key=None` при пропавшем поле
(команда встала бы за всеми операциями).

**Следствия.** Строка сигнатуры `handle_command` в `command_manager.py` и `interfaces.py` изменилась (добавлен
keyword-only `reply`) — подделки CM и `BaseCommandManager` не тронуты: роутер зовёт их по-старому. Вывод `executor` /
`key_from` / `targets` в `introspect.capabilities` — не в 1.9a.

**Reversible:** yes (убрать kwarg и реестр; ни одна команда в 1.9a не помечена).
**Refs:** `plans/lifecycle-stop-ownership/tasks/T1.9a.md` (D3), ADR-WRK-005, ADR-RTR-015,
`tests/test_command_executor_fork_acceptance.py`, `tests/test_command_executor_fork_hazards.py`.

## ADR-CMD-007: `executor=` принимает имя — разрешение при регистрации через реестр исполнителей (Task 1.9m)

**Статус:** accepted (2026-10-21, Task 1.9m плана `lifecycle-stop-ownership`; стадия 0 — reviewer Opus, 2 раунда).
Расширяет ADR-CMD-006 (форма `executor=`); парный ADR-WRK-006 (`ExecutorManager`).

**Контекст.** После ADR-CMD-006 `executor=` принимает только объект. Но исполнители процесса теперь создаёт и держит
`ExecutorManager` (из конфига или кода), и вызывающему (плагин, `orchestrator.py`, команды PM в 1.9b) пришлось бы тащить
ссылку на объект к каждой регистрации, в том числе через границы слоёв.

**Решение.**
- `register_command(..., executor: OrderedExecutor | str | None = None, ...)` — сигнатура и умолчания прежние, расширен
  только тип. `CommandManager.__init__` получает keyword `executors: IExecutorRegistry | None = None` (хранится как
  `_executor_source`); через `managers=` не передаётся — тот словарь уходит в реестр наблюдателей миксина.
- Строка разрешается **в момент регистрации** (fail fast), до `_executor_refusal`. Отказ = `False` + WARNING с именем,
  команда не зарегистрирована, метрика `registration.failed` — как прочие отказы: `""` → «пустое имя исполнителя»;
  `executors is None` → «исполнитель по имени '<имя>' без менеджера исполнителей»; `get(имя) is None` → «исполнитель
  '<имя>' не найден». Найден — дальше прежний путь с объектом.
- Объект остаётся в `self._executors` вне `metadata` (ADR-CMD-006). В `metadata["executor"]` для строковой формы — строка,
  переданная вызывающим (имя в реестре менеджера), а не `obj.name`: у адаптеров PM своё `.name`. Объектная форма — без
  изменений.
- `command_module` знает только `worker_module.interfaces.IExecutorRegistry` и только под `TYPE_CHECKING`; обратного
  импорта нет.

**Отвергнуто.**
- *Позднее разрешение имени при `handle_command`* — ошибка конфигурации всплыла бы на первой команде в бою, а не при
  регистрации; подмены имени под тем же именем нет (`ExecutorManager` запрещает занятое имя), позднее связывание ничего не даёт.
- *Менеджер исполнителей через `managers=`* — словарь становится реестром наблюдателей миксина.

**Следствия.** Команда, зарегистрированная до создания исполнителя, отклоняется (как отказ `key_from` без исполнителя):
порядок «исполнитель, затем команды» — обязанность вызывающего (для PM — Task 1.9b). Строка с опечаткой в имени ловится
сразу, а не на первой команде. Сигнатуры `register_command`, `handle_command`, `__init__` только расширены:
`git diff main -- command_module/core/command_manager.py | grep -E '^-\s+def (register_command|handle_command|__init__)'` пусто.

**Reversible:** yes (убрать kwarg `executors` и строковую ветку; объектная форма ADR-CMD-006 не затрагивается).
**Refs:** `plans/lifecycle-stop-ownership/tasks/T1.9m.md` (D4), ADR-CMD-006, ADR-WRK-006,
`tests/test_command_executor_by_name_acceptance.py`.

## ADR-CMD-008: наблюдатель команд — до обработчика пишет фреймворк, внутри — владелец команды (задача 1.7)

**Статус:** accepted (2026-11-28, задача 1.7 плана `2026-11-27_journal-unified-service`; стадия 0 — поправки 15 и 17).

**Контекст.** Отказ команды до её обработчика (`key_missing`, отказ исполнителя `system_stopping` / `executor_busy`)
видит только `CommandManager`: плагин о нём не узнаёт, его обработчик не запускался. Подписчику (журнал, счётчики,
отладка) нужен один механизм для всех плагинов, без правки каждого. Писать каждую команду дорого: на горячем пути
тысячи команд в секунду (`design.md` Д17).

**Решение.**
- `ICommandManager.add_observer(name, callback, /)` (то же имя заменяет и сохраняет место), `remove_observer(name, /) -> bool`,
  `set_observers_enabled(enabled, /)` (умолчание `True`). (С задачи 1.5m-fix, 2026-12-05: положение выключателя
  читается свойством `observers_enabled` под тем же замком; своего маркера снаружи не заводят.)
  `callback(phase, ctx)` — синхронно, без замка, в порядке
  подписки, на потоке события; каждому подписчику своя копия `ctx` из 9 ключей, `data` — по ссылке.
  (С задачи 1.3g, 2026-11-30: ключей 10, добавлен `origin` — вход команды; `sender` берётся из `message["author"]`,
  иначе из `message["sender"]`.)
- Фазы: `refused` (обработчик не запускался) — у любой команды, кроме `metadata["observe"] == "off"`; `received` (до
  `dispatch`) и `finished` (после учёта исхода, до `reply`) — только при `metadata["observe"] == "full"`. Режим и
  `observe_tag` читаются один раз на вызов, в первой фазе, заставшей подписчиков.
- Неизвестная команда (изменено задачей 1.3f, 2026-11-29; до неё — ни одной фазы): только `refused` с
  `refused_by="unknown_command"`, `tag ""`, `result None`, `ok False`, `dur_ms 0.0`; выключатель действует. Только путь
  без исполнителя и три условия: имя — непустая `str`; `reason` ответа равен `No handler for key '<имя>'`;
  `dispatcher.get_handler_info(имя) is None`. Сначала текст, потом поиск: успех и обычная ошибка лишнего поиска не
  делают. Поиск под `try/except Exception` — сбой даёт «не знаем», ответ не меняется. Связка с `dispatch_module` —
  по тексту ответа (сам модуль не меняется), её держит `tests/test_command_observer_unknown.py`. Команда с чужой
  `strategy` («No handler», а обработчик есть) пометки не получает: она была бы неправдой.
  Предел: известная команда, попавшая в окно `overwrite_command` или `shutdown` (обработчик уже снят и при `dispatch`,
  и при поиске), получает `refused`/`unknown_command` даже при `observe="off"`. Такое же окно есть при старте: опрос
  `introspect.capabilities` в ProcessManager до регистрации встроенных команд записывается как `unknown_command`
  (4–5 строк на старт, замер 2026-11-30).
- Набор — неизменяемый кортеж, заменяется целиком под замком (копия при записи); путь команды замок не берёт и обходит
  снимок, взятый на фазу. Выключатель хранится в том же снимке (`()` при выключенном): без подписчиков или при
  выключателе — одна проверка на фазу, `ctx` не собирается.
- Исключение наблюдателя (только `Exception`) ловится: ответ и `reply` не меняются; метрика
  `command_manager.observer.errors` с `tags={"observer": имя}` на каждый сбой; WARNING
  `Command observer '<имя>' failed: <тип>` раз на имя за жизнь менеджера, без текста исключения.
- Ответ `{"success": False}` — ошибка, как `status == "error"`: метрика `errors` и WARNING. Текст одним правилом для обоих:
  первое непустое из `reason`, `error`, `message`, иначе `no reason`.
- Путь без исполнителя: отсчёт длительности перенесён сразу перед `dispatch` (как у пути с исполнителем): время фазы
  `received` в метрику исполнения не входит, `dur_ms` — только `dispatch`. `dispatch` бросил → `finished`
  (`result=None`, `ok=False`), исключение идёт дальше.
- Фреймворк универсален: ни одного имени подписчика, `Services` не импортируется. Подписка журнала — задача 1.3c.

**Отвергнуто.**
- *Писать каждую команду* (`design.md` Д17) — цена на горячем пути без пользы: отказ редок и важен, приход и исход нужны
  только объявленным командам (`observe: "full"`).
- *Обход набора под замком* — `remove_observer` / `add_observer` из callback зависли бы, путь команды ждал бы подписку.
- *Словарь, меняемый на месте* — `RuntimeError` посреди обхода в соседнем потоке; список на месте молча пропускает соседа.
- *Писать отказ в каждом плагине* — плагин отказа не видит: его обработчик не запускался.

**Следствия.** Команда, чей обработчик отвечает `{"success": False}`, теперь даёт WARNING и метрику `errors` (раньше —
`success`): учёт совпал с роутером. Прежний текст `failed: None` у `status == "error"` без `reason`/`error` стал
`failed: no reason`. Метрика длительности пути без исполнителя больше не включает подачу (лог отладки, метрику попыток,
поиск исполнителя). Callback, пришедший после `remove_observer`, — норма: снятие не ждёт идущих вызовов. От рекурсии
(`handle_command` из callback) защиты нет. Сбой поиска режима (после `shutdown`, нестроковое имя у PATTERN) не меняет
ответ: фаз нет, учёт как сбой наблюдателя `_plan` (поправка 24, ревью). `pickle` менеджера: замок и подписчики не
уезжают, копия получает новый замок и пустой набор.

**Reversible:** yes (убрать три члена и вызовы `_notify`; правка учёта `success is False` откатывается отдельно).
**Refs:** `plans/2026-11-27_journal-unified-service/tasks/1.7.md`, `contract-v1.md` «Наблюдатель команд», поправки 15 и 17,
`tests/test_command_observer.py`, `tests/test_command_observer_hazards.py`, `tasks/1.3f.md`, `contract-v1.md`
«Дополнения поправки 86», `tests/test_command_observer_unknown.py`.

## ADR-CMD-009: команды класса «стоп» — `preempts`, правило П-СТОП (задача F1c)

**Статус:** accepted (2026-12-01, задача F1c плана `2026-11-30_device-signal-foundation`; стадия 0 — два круга ревью;
вопрос 10 владельца — 2026-12-01).

**Контекст.** СТОП прибора, поданный в очередь его исполнителя, ждал бы всех ранее принятых команд прибора; ждущий
«пуск» исполнился бы после СТОП. Принцип «стоп важнее связанного пуска» (IEC 60204-1, по памяти — номер пункта не
цитируем). Механизм снятия (`KeyedExecutor.cancel_pending`, служебная запись `sticky`) дал F1k; F1c — правило поверх него.

**Решение** (правило П-СТОП, `design.md` §8 плана).
- `register_command(..., preempts="<имя исполнителя>")`: имя разрешается при регистрации через реестр `executors`.
  Ровно два сочетания: `preempts` + `key_from` без своего `executor` («вне очереди», поток приёма) или `preempts` +
  `targets="all"`, свой `executor` по желанию. Отказ (`False` + один WARNING без значений аргументов): `preempts` не
  непустая `str`; нет реестра или имени; у найденного нет вызываемого `cancel_pending` (адаптеры PM); нет ни `key_from`,
  ни `targets` или заданы оба; `key_from` вместе с `executor`; `executor` — тот же объект, что и `preempts`;
  `key_from` вместе с `metadata.manages_own_reply` (ревью стадии 5: обработчик, отвечающий сам, на повторе ответил бы
  на тот же запрос второй раз).
- Порядок в `handle_command` (п.6): (1) на потоке `handle_command`, до любой подачи, с `reply` и без —
  `cancel_pending(key)` (ключ `frozenset({data[key_from]})`, при `targets="all"` — `None`); (2) обработчик тем же путём и с
  тем же ответом, что без `preempts`; (3) только при `key_from` и «ключ занят» — повтор `submit(..., sticky="stop:" +
  <имя команды>)` в `finally`, независимо от исхода обработчика. Имя повтора — по команде (владелец, вопрос 10): после
  исполнявшейся команды прибор получает каждую РАЗНУЮ стоп-команду один раз, в порядке последнего приёма.
- Повтор получает снимок сообщения (поверхностные копии `message` и `data`), снятый до первого обработчика. Действие
  повтора ловит `BaseException` (одна ERROR, исход — неуспешный ответ): иначе `SystemExit` обработчика на рабочем
  общего исполнителя закрыл бы очередь всех приборов. Ответ повтора отправителю не идёт никогда.
- Стоп, вызванный из самого повтора на том же объекте исполнителя с пересекающимся ключом (поток уже исполняет такой
  повтор; метка `(исполнитель, ключ)` — `threading.local` уровня модуля, ставится в действии повтора), нового повтора
  не ставит: ключ держит сам повтор. Иначе обработчик,
  зовущий свой же стоп, ставил бы повторы бесконечно и снимал все следующие команды прибора (ревью стадии 5).
  Первый прогон на потоке приёма, другие потоки и другой исполнитель с тем же ключом ставят повтор как прежде.
- Нет годного ключа — ни снятия, ни повтора, обработчик как без `preempts`, один WARNING (отказа `key_missing` нет).
  `cancel_pending` бросил — `busy = True` (лишний стоп безопаснее пропущенного); `Exception` — одна ERROR и обычный ответ,
  `BaseException` — наружу после обработчика и повтора. Свой исполнитель (`targets="all"`) может отказать
  `executor_busy` / `system_stopping` уже после снятия — снятые остаются снятыми.
- Наблюдение (Д3): `ctx` — 11 ключей (снимает «9 ключей» ADR-CMD-008 и «10» задачи 1.3g), `preempt_repeat: bool` есть всегда, `True` только у фаз повтора (аргумент
  `_notify` из замыкания повтора, не поле `message`). Снятые — `refused` с `refused_by="preempted"`. Повтор заменён более
  поздним (`preempted`) — молча; прочий отказ (`system_stopping`) — один WARNING, метрика `errors`, `refused` с
  `preempt_repeat=True`.
- `metadata["preempts"] = <имя>` при успехе (по нему хаб проверяет защиту); `preempts` из `metadata` вызывающего
  убирается в `register_command` и `overwrite_command`; `update_command_metadata` чужое значение не принимает и
  настоящее не стирает. `metadata["executor"]` команде без своего исполнителя не ставится. `overwrite_command` снимает
  привязку.
- Служебная запись `KeyedExecutor` никогда не исполняется на месте (F1c Д7, `worker_module` ADR-WRK-005).

**Остатки.** Медленный `reply` снятой команды задерживает СТОП (ответы снятым — на потоке `handle_command`). Правило
рассчитано на один поток приёма команд (опровергатель — `design.md` §9). Повтор идёт на рабочем исполнителя и может
пересечься с новым СТОП того же прибора на потоке приёма — обработчик стоп-класса обязан быть потокобезопасным.
Не вернувшаяся операция повтора не получает. Стоп другого ключа или другого исполнителя из повтора свой повтор ставит:
обработчик, зовущий через `handle_command` стоп другого прибора или другого исполнителя `preempts`, гоняет повторы
туда-обратно (ревью: ~340 вызовов за 0,5 с, следующие команды снимаются) — запрет такой петли на стороне F1a.

**Отвергнуто.**
- *Снятие после обработчика* — ждущая команда успевает уйти на провод (приёмка 3: `['stop','status','run']`).
- *Повтор только последней стоп-команды* (`sticky="stop"`) — владелец выбрал «повторять каждую разную» (вопрос 10).
- *Повтор обычной записью* — его снял бы следующий СТОП или `targets="all"`, он упирался бы в потолки очереди.
- *Повтор на месте при подаче из операции того же исполнителя* — исполнялся раньше конца прерываемой операции.

**Reversible:** yes (параметр `preempts` и ветка `_handle_preempting`; без `preempts` путь команды прежний).
**Refs:** `plans/2026-11-30_device-signal-foundation/tasks/F1c.md`, `design.md` §8, `tests/test_preempt_stop.py`,
`tests/test_preempt_stop_hazards.py`.
