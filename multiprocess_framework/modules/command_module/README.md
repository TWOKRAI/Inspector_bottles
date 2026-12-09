# command_module

Тонкая обёртка над `dispatch_module`. `CommandManager` регистрирует обработчики под именами команд и вызывает `handle_command()` на каждом входящем сообщении. Полная мощь `Dispatcher` (4 стратегии, сценарии) доступна через `register_command(strategy=...)`.

---

## Структура модуля

```
command_module/
├── interfaces.py              ← ЕДИНСТВЕННЫЙ публичный контракт (ICommandManager)
├── __init__.py                ← Публичный API (CommandManager, CommandAdapter, ...)
│
├── core/
│   ├── command_manager.py     ← Фасад (BaseManager + ObservableMixin) — основной класс
│   └── base_command_manager.py← Лёгкий конкретный менеджер без ObservableMixin
│
├── adapters/
│   └── command_adapter.py     ← CommandAdapter — интеграция с ProcessModule
│
└── tests/
    ├── test_command_manager.py
    ├── test_base_command_manager.py
    └── test_command_adapter.py
```

---

## Как работает

```
handle_command(message)
    └─ dispatcher.dispatch(message, key_field="command", data_field="data")
            └─ EXACT / FALLBACK / PATTERN / CHAIN — те же стратегии что в dispatch_module
```

`CommandManager` — это `Dispatcher` с именованным API для команд. Разница только в терминологии: `register_command` вместо `register_handler`, `handle_command` вместо `dispatch`.

---

## Быстрый старт

```python
from multiprocess_framework.modules.command_module import CommandManager

manager = CommandManager("my_process")
manager.initialize()

manager.register_command("set_fps", lambda data: set_fps(data["fps"]))
manager.register_command("ping",    lambda data: {"pong": True})

result = manager.handle_command({"command": "set_fps", "data": {"fps": 30}})

manager.shutdown()
```

---

## API CommandManager

### Жизненный цикл

| Метод | Описание |
|-------|----------|
| `initialize()` | Инициализирует внутренний `Dispatcher`. Вернуть `True` при успехе. |
| `shutdown()` | Завершает `Dispatcher`, освобождает ресурсы. |

### Регистрация команд

| Метод | Описание |
|-------|----------|
| `register_command(name, handler, ...)` | Зарегистрировать команду. По умолчанию `EXACT_MATCH`. |
| `overwrite_command(name, handler, ...)` | Принудительная перезапись во всех стратегиях. |

**Параметры `register_command`:**

| Параметр | Тип | Описание |
|----------|-----|----------|
| `command_name` | `str` | Имя команды (ключ в `msg["command"]`) |
| `handler` | `Callable` | `fn(data) -> Any` или `fn(message) -> Any` |
| `expects_full_message` | `bool` | Если `True` — handler получает всё сообщение |
| `efficiency` | `int` | Приоритет для `FALLBACK_MATCH` |
| `tags` | `List[str]` | Теги для группировки |
| `strategy` | `DispatchStrategy` | Стратегия (`None` → `EXACT_MATCH`) |

### Выполнение команд

| Метод | Описание |
|-------|----------|
| `handle_command(message, *, reply=None)` | Найти и вызвать обработчик. Вернуть результат или `{"status": "error", ...}`. `reply` — только для команды с исполнителем (ниже). |

**Обработка ошибок:** исключения внутри обработчика перехватываются `Dispatcher` → возвращается `{"status": "error", "reason": "..."}`.

### Команды с исполнителем (Task 1.9a, ADR-CMD-006)

`register_command(..., executor=None, key_from=None, targets=None)` — новые необязательные аргументы; умолчания
прежние, команда без них синхронна, как всегда.

- `executor` — `OrderedExecutor` (`worker_module`, например `KeyedExecutor`); с ним задаётся ровно одно из
  `key_from="<поле data>"` (ключ `frozenset({data[поле]})`) или `targets="all"` (ключ `None` — «все ключи»).
- Регистрация отклоняется (`False` + WARNING): `executor` не ровно с одним из `key_from`/`targets`; `targets` вне
  `{None, "all"}`; `key_from`/`targets` без `executor`; `executor` при `metadata.manages_own_reply`.
- Объект исполнителя хранится вне `metadata`; в `metadata` — только строки `executor` (имя), `key_from`, `targets`.
- `handle_command(msg, reply=r)` для такой команды → `DEFERRED` (экспорт `command_module`), результат придёт в `r`
  ровно один раз с потока исполнителя (или отказ `system_stopping` / `executor_busy`).
- Без `reply` (консоль, тесты, вложенные вызовы) → исполнение на месте + один WARNING на имя «исполнено вне очереди
  ключа». `DEFERRED` без `reply` не возвращается никогда.
- Поля ключа нет / не непустая `str` → возврат `{"success": False, "error": "key_missing", "command": <имя>}` +
  WARNING без значения поля; обработчик и `reply` не вызываются.
- Роутер передаёт `reply` только командам с `metadata.executor` (ADR-RTR-015). `overwrite_command` снимает исполнителя.

### Исполнитель по имени (Task 1.9m, ADR-CMD-007)

`executor=` принимает объект `OrderedExecutor` или **имя** исполнителя из реестра процесса (`ExecutorManager`,
`worker_module`): `register_command("camera.start", h, executor="io", key_from="camera")`. Сигнатуры
`register_command` / `handle_command` не менялись, только расширен тип `executor`; объектная форма работает как раньше.

- Реестр — kwarg конструктора `CommandManager(..., executors=<IExecutorRegistry>)` (умолчание `None`). Через `managers=`
  не передаётся: тот словарь уходит наблюдателям миксина. `ProcessManagers` подставляет `ExecutorManager` процесса сам.
- Имя разрешается **при регистрации** (fail fast), до прочих проверок исполнителя. Отказ (`False` + WARNING с именем,
  метрика `registration.failed`): пустое имя; реестра нет (`executors=None`); имя не найдено. Команда, зарегистрированная
  раньше, чем создан исполнитель, отклоняется — порядок «создать исполнитель, затем команды» лежит на вызывающем.
- Объект фиксируется при регистрации (подмены под тем же именем в реестре нет); в `metadata["executor"]` кладётся строка,
  переданная вызывающим (имя в реестре), а не `obj.name`.
- Зависимость однонаправленная: `command_module` знает только протокол `worker_module.interfaces.IExecutorRegistry`
  (под `TYPE_CHECKING`).

### Команды класса «стоп» (F1c, ADR-CMD-009, правило П-СТОП)

`register_command("stop", h, preempts="io", key_from="device_id")` — СТОП прибора «вне очереди»: своего исполнителя
нет, исполняется на потоке приёма. Второе сочетание — `preempts="io", targets="all"`, свой `executor` по желанию
(«парковать всё»). Имя `preempts` разрешается через реестр `executors`; успех кладёт `metadata["preempts"] = "io"`.

- Порядок: снять ждущие операции ключа на `io` (каждой — `{"success": False, "error": "preempted"}`) → обработчик
  тем же путём и с тем же ответом, что без `preempts` → если ключ был занят (исполняется или ждёт повтор) — повтор
  служебной записью `"stop:" + <имя команды>` на `io`, после исполняемой операции и раньше команд, принятых после СТОП.
- `targets="all"` снимает ждущие всех ключей, своего повтора нет, чужие повторы не снимает.
- **F1g:** каждый keyed-стоп получает номер и записывает его для `(preempts, ключа)` ДО `cancel_pending` и обработчика.
  Общая команда получает `_preempt_accept: int` в своей копии сообщения; исходный словарь вызывающего не меняется.
  Обработчик с `expects_full_message=True` зовёт `cm.stopped_after(message, "io", device_id)`: `True` — после приёма этой
  общей команды был стоп ключа, её старую долю надо пропустить; `False` — стоп был раньше либо относился к другому ключу или
  исполнителю. Отсутствующий/булев/отрицательный/нечисловой номер — `ValueError`, не молчаливый пропуск защиты.
  Номер приёма служебный: наблюдатели команд получают только `ctx` из одиннадцати полей (`data` — это `message["data"]`),
  `_preempt_accept` в `ctx` и в `data` не попадает; это закреплено тестом `test_preempt_observer_no_accept_token_acceptance.py`.
  История `(preempts, ключ) -> номер` (`_last_keyed_stop`) живёт одно воплощение менеджера и растёт по числу разных ключей
  за его жизнь (на каждый ключ одна запись `int`); рост не измерялся, чистки нет.
- Нет годного ключа в `data` — ни снятия, ни повтора, обработчик как без `preempts`, один WARNING.
- Повтор получает снимок сообщения, снятый до обработчика; его ответ отправителю не идёт; `BaseException` обработчика на
  повторе — одна ERROR, исполнитель живёт.
- Стоп, вызванный из самого повтора на ТОМ ЖЕ исполнителе с пересекающимся ключом, нового повтора не ставит (стоп
  другого исполнителя с тем же ключом — ставит; иначе обработчик, зовущий свой
  же стоп, ставил бы повторы бесконечно); на потоке приёма и в других потоках повтор ставится как обычно.
- Отказы регистрации (`False` + WARNING без значений аргументов) — в докстринге `register_command` и ADR-CMD-009; среди
  них `key_from` вместе с `metadata.manages_own_reply` (повтор ответил бы на тот же запрос второй раз).
- Остатки: медленный `reply` снятой команды задерживает СТОП; правило рассчитано на один поток приёма; повтор идёт на
  рабочем `io` и может пересечься с новым СТОП на потоке приёма — обработчик стоп-класса обязан быть потокобезопасным.

### Наблюдатели (задача 1.7, ADR-CMD-008)

Подписчик видит отказ команды до её обработчика, а у объявленной команды — приход и исход. Один механизм для всех
плагинов; фреймворк имён подписчиков не знает.

```python
def observer(phase: str, ctx: dict) -> None:  # потокобезопасный, не блокирует, data/result не меняет
    ...

cm.add_observer("my-sink", observer)      # то же имя заменяет прежнего, место в порядке сохраняется
cm.set_observers_enabled(False)           # ни одного вызова, ctx не собирается; подписки остаются
cm.observers_enabled                      # False — положение выключателя, только чтение
cm.remove_observer("my-sink")             # True — снят; False — такого имени нет
```

| Фаза | Когда | Какие команды |
|---|---|---|
| `refused` | обработчик не запускался: `key_missing`, отказ исполнителя или обработчика нет (`unknown_command`) | любая, кроме `metadata["observe"] == "off"`; неизвестная — всегда |
| `received` | перед `dispatch` | только `metadata["observe"] == "full"` |
| `finished` | после учёта исхода, до `reply`; и когда `dispatch` бросил | только `metadata["observe"] == "full"` |

`ctx` — всегда 11 ключей: `command`, `phase`, `refused_by` (`"key_missing"`, поле `error` ответа исполнителя,
`"unknown"` — отказ исполнителя без кода, или `"unknown_command"` — обработчика нет; вне `refused` — `""`), `tag` (`metadata["observe_tag"]` как есть или `""`), `sender` (кто отправил: `message["author"]`, его ставит реле
`process.relay`, иначе `message["sender"]`; не `str` — `""`), `origin` (каким входом пришла команда:
`message["origin"]` — `gui`, `backend_ctl`; не `str` или нет — `""`),
`data` (по ссылке), `result` (ответ-`dict` в `finished`, иначе `None`), `ok`, `dur_ms` (только `dispatch`, мс; вне
`finished` — `0.0`), `preempt_repeat` (F1c: `True` только у фаз повтора СТОП, иначе `False`). Итого 11 ключей.
Каждому подписчику своя копия `ctx`.

- Зовётся синхронно, без замка, в порядке подписки, на потоке события: `received`/`finished` с исполнителем — на его
  потоке; отказ исполнителя — на потоке `submit` или `request_stop`.
- Неизвестная команда (задача 1.3f) — одна фаза `refused` с `refused_by="unknown_command"` (`tag ""`, `result None`,
  `ok False`, `dur_ms 0.0`), без `received` и `finished`; ответ прежний. Только путь без исполнителя и только когда
  имя — непустая `str`, ответ — `No handler for key '<имя>'` и обработчика по имени в момент проверки нет. Не
  неизвестна: известная команда с чужой `strategy`, обработчик, сам вернувший тот же текст (пока он зарегистрирован),
  `strategy: chain`, пустое имя. Команды, снятые до `CommandManager`, фаз не дают. Предел: известная команда в окне
  `overwrite_command` или `shutdown` получает эту фазу даже при `observe="off"` (ADR-CMD-008).
- `observers_enabled` (`ICommandManager`, 1.5m-fix) — положение выключателя: `True` по умолчанию; читается под тем же
  замком, что и переключается. Другой копии этого состояния заводить не надо: спрашивать у менеджера. О наличии
  подписчиков свойство не говорит.
- Режим (`observe`, `observe_tag`) читается один раз на вызов; снимок набора и выключатель — на каждую фазу.
  `add_observer`/`remove_observer` из callback разрешены; `remove_observer` не ждёт идущих вызовов.
- Исключение наблюдателя (`Exception`) ловится: ответ и `reply` не меняются. Метрика `command_manager.observer.errors`
  (`tags={"observer": имя}`) на каждый сбой; WARNING `Command observer '<имя>' failed: <тип>` раз на имя, без текста
  исключения.
- Сбой поиска режима (менеджер после `shutdown`, нестроковое имя у PATTERN-обработчика): у этой команды фаз нет,
  ответ и `reply` не меняются; учёт — как сбой наблюдателя с именем `_plan` (поправка 24).
- `BaseException` наблюдателя не ловится и идёт дальше. В `refused` отказа исполнителя `reply` уже ушёл (он в
  `finally`); в `refused` от `key_missing` — исключение из `handle_command`, ответа нет. В `received` обработчик не
  запускается: без исполнителя исключение выходит из `handle_command`, на исполнителе — из его задачи в исполнитель
  (`KeyedExecutor` закрывается). В `finished` обработчик уже отработал, исключение идёт тем же путём.
- `BaseException` из `dispatch` (например, `SystemExit` из обработчика) без исполнителя даёт `finished`
  (`result=None`, `ok=False`) и идёт дальше. На исполнителе путь прежний: `finished` не приходит, исключение уходит в
  исполнитель.
- Ограничение: режим берётся у обработчика, найденного по имени команды. Если в сообщении есть `strategy` или
  `scenario`, `dispatch` может выбрать другой обработчик или сценарий, и фазы пойдут по чужому режиму.
- Без подписчиков или при выключателе — одна проверка на фазу. От рекурсии (`handle_command` из callback) защиты нет.
- `pickle` менеджера (spawn): замок и подписчики не уезжают; копия получает новый замок и пустой набор, выключатель —
  как был.
- Учёт исхода: ответ `{"success": False}` — ошибка, как `status == "error"` (метрика `errors`, WARNING
  `Command '<имя>' failed: <текст>`; текст — первое непустое из `reason`, `error`, `message`, иначе `no reason`).

### Запросы

| Метод | Описание |
|-------|----------|
| `get_commands()` | Список всех зарегистрированных команд из всех стратегий. |
| `get_command_info(name)` | Информация о конкретной команде или `None`. |
| `get_commands_by_tag(tag)` | Команды по тегу. |
| `get_stats()` | Статистика: `total_commands`, `commands`, `process_name`. |

### Обновление

| Метод | Описание |
|-------|----------|
| `update_command_metadata(name, metadata)` | Заменить метаданные. |
| `update_command_tags(name, tags)` | Заменить теги. |

---

## Использование стратегий

```python
from multiprocess_framework.modules.dispatch_module import DispatchStrategy

# FALLBACK: несколько обработчиков — побеждает с высшим efficiency
manager.register_command("process", fast_handler, strategy=DispatchStrategy.FALLBACK_MATCH, efficiency=10)
manager.register_command("process", slow_handler, strategy=DispatchStrategy.FALLBACK_MATCH, efficiency=1)

result = manager.handle_command({"command": "process", "strategy": "fallback", "data": {}})
# → fast_handler

# PATTERN: regex в имени команды
manager.register_command(r"cam_\d+", cam_handler, strategy=DispatchStrategy.PATTERN_MATCH)
result = manager.handle_command({"command": "cam_3", "data": {}})
```

---

## CommandAdapter (для ProcessModule)

`CommandAdapter` — тонкая обёртка над `CommandManager` для интеграции с процессом. Добавляет `execute_via_message` — отправить команду другому процессу через роутер.

```python
from multiprocess_framework.modules.command_module import CommandAdapter

adapter = CommandAdapter(manager, process=self)
adapter.setup()

# Отправить команду другому процессу (через router + message_manager)
adapter.execute_via_message(
    command_name="set_fps",
    args={"fps": 30},
    targets=["process_2"],
    need_ack=False
)
```

`execute_via_message` требует `process.message_manager` и `process.router`.

---

## BaseCommandManager — lightweight вариант

Конкретный (не абстрактный) класс для тестов и простых случаев. Только `EXACT_MATCH`, без `ObservableMixin`.

```python
from multiprocess_framework.modules.command_module import BaseCommandManager

m = BaseCommandManager("simple")
m.register_command("ping", lambda data: {"pong": True})
result = m.handle_command({"command": "ping", "data": {}})
```

Исключения в обработчике возвращаются как `{"status": "error", "reason": "..."}` — не пробрасываются.

---

## Интеграция с LoggerManager

```python
manager = CommandManager(
    "my_process",
    managers={"logger": logger_manager, "error": error_manager},
    config={"logger": True, "error": True}
)
```

---

## Тесты

```bash
python -m pytest multiprocess_framework/modules/command_module/tests/ -v
```

Покрытие (34 теста):
- Жизненный цикл: `initialize` / `shutdown`
- Регистрация: дубликаты, `overwrite_command`
- Выполнение: точное совпадение, fallback, full_message, не найдено, exception → error
- Теги и метаданные
- `CommandAdapter`: setup, `execute_via_message` (с mock процессом и без)
- `BaseCommandManager`: все основные операции

---

## Roadmap / Что не хватает

| Задача | Приоритет | Этап |
|--------|-----------|------|
| Интеграция с `ProcessModule` в worker | Высокий | 3 |
| `correlation_id` для request-response | Средний | 5 |
| Dead code: `raise` в `handle_command.except` — Dispatcher уже ловит всё | Низкий | 6 |
