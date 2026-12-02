# Отказы команд, наблюдатель, неизвестная команда

Наблюдатель `CommandManager`, запись отказа в журнал, маршрут отказов, неизвестная команда. Смысл `origin`/`author` - `envelope.md`; маршрут защищённого - `protection.md`.

## Наблюдатель `CommandManager`: регистрация и фазы

Источник: поправки 13, 15, 17, 85, 86.

- `ICommandManager.add_observer(name: str, callback, /) -> None` (то же имя заменяет); `remove_observer(name: str, /) -> bool`;
  `set_observers_enabled(enabled: bool, /) -> None`, умолчание `True`. `callback(phase: str, ctx: dict) -> None`.
- Фазы: `refused` — обработчик не запускался: `key_missing`, отказ исполнителя и `unknown_command` (раздел «Неизвестная команда»); у любой команды, кроме `observe == "off"`.
  `received` (до `dispatch`) и `finished` (после учёта исхода) — только у команды с `metadata["observe"] == "full"`.

## `ctx` наблюдателя

Источник: поправки 15, 17, 92, 93.

- `ctx["sender"]` = `message["author"]`, если `str`; иначе `message["sender"]`, если `str`; иначе `""`. Имя ключа `ctx`
  прежнее. `ctx` — 10 ключей: девять названных ниже и `origin`. Списки ключей — `command_module/interfaces.py:210`,
  `command_module/README.md:150`.
- `ctx` — всегда все ключи: `{"command": str, "phase": str, "refused_by": str, "tag": metadata["observe_tag"] или "",
  "sender": str, "data": data сообщения по ссылке, "result": dict | None, "ok": bool, "dur_ms": float, "origin": str}`. Смысл и источник `ctx["origin"]` — `envelope.md`.
Вне `finished`: `result=None`, `ok=False`, `dur_ms=0.0`. `finished`: `result` — ответ, если
`dict`, иначе `None`; `ok` — не (`status == "error"` или `success is False`); `dur_ms` — только `dispatch`, в мс.
`data = message.get("data")`. `command` — имя команды. `tag` —
`metadata["observe_tag"]` как есть (тип не проверяется, объявляющий кладёт `str`) или `""`. `observe` вне `"full"`/`"off"` —
умолчание.
- `refused_by` вне `refused` — `""`; при `refused` — `"key_missing"`, `"unknown_command"` или ответ исполнителя:
- `refused_by` при отказе исполнителя — `result["error"]`, если ответ `dict` и значение — непустая `str`; иначе `"unknown"`
  (произвольный объект ответа в `ctx` строкой не переводится).
  Значения исполнителя, например, `system_stopping`, `executor_busy`.

## Потоки, порядок, режим

Источник: поправки 13, 15, 17, 24.

**Потоки и порядок.** Callback зовётся синхронно, без замка, в порядке подписки, на потоке события. `received` — перед
`dispatch` на потоке исполнения; `finished` — после `_finish_command`; отказ исполнителя даёт только `refused`, на потоке
`submit` или `request_stop`. `refused` и `finished` — до `reply`. Снимок и выключатель берутся на каждую фазу.
`remove_observer` не ждёт идущих вызовов: callback может прийти после возврата. `add`/`remove` из callback разрешены. От
рекурсии (`handle_command` из callback) защиты нет. Callback обязан быть потокобезопасным, не блокировать, не менять `data` и
`result`; каждому подписчику — своя копия `ctx`. Время фазы `received` не входит в метрику длительности исполнения.
`dispatch` бросил (путь без исполнителя) → `finished` (`result=None`, `ok=False`), исключение идёт дальше как сегодня.
- `observe` и `observe_tag` читаются один раз на вызов `handle_command`: у всех фаз команды один режим.
- Замена наблюдателя по имени сохраняет его место в порядке подписки.
- Без наблюдателей или при выключателе — одна проверка, `ctx` не собирается.
- Путь без исполнителя: `finished` приходит и когда `dispatch` бросил `BaseException`. Путь с исполнителем — не обещает.
- Режим берётся у обработчика по имени команды; при `strategy` в сообщении или командном сценарии `dispatch` может
  выбрать другой обработчик.

## Сбои наблюдателя и `success: False`

Источник: поправки 13, 15, 17, 24.

**Сбой наблюдателя.** WARNING `Command observer '<имя>' failed: <type(exc).__name__>` — без `str(exc)`, `ctx`, `data`; раз на
имя за жизнь менеджера. Метрика `command_manager.observer.errors`, `tags={"observer": имя}`, на каждый сбой.
- Из наблюдателя ловится только `Exception`. Текст исключения не идёт ни в один слот лога или ошибок.
- Сбой поиска режима команды (после `shutdown`, имя команды не строка и т. п.) → фаз этой команды нет, ответ и `reply`
  не меняются; учёт как сбой наблюдателя с именем `_plan` (метрика на каждый, WARNING раз).
- `CommandManager` копируется через pickle: набор наблюдателей и замок не переносятся, копия — без подписчиков.
- Ответ `{"success": False}` считается ошибкой, как `status == "error"` (метрика `errors`, лог).
**`{"success": False}`.** Признак — `result.get("success") is False`. Текст пишет владелец команды; фреймворк значений `data`
не добавляет.
- Текст WARNING отказа команды — одно правило для `status == "error"` и `success is False`: первое непустое из `reason`,
  `error`, `message`, иначе `no reason` (сегодня у `status == "error"` без `reason` и `error` печатается `None`).

## Замер без подписчика (делает лид)

Источник: поправка 15.

`CommandManager` без managers, команда `lambda d: d`; прогрев 2000, прогон 20000
`handle_command`; база `808fcfb1d` в отдельном дереве; 5 чередующихся пар в отдельных процессах; сравниваются медианы времени
прогона; в окне `quiet`. Порог 2 %; разброс база—база больше 2 % → критерий не решён, порог задаёт лид. Скрипт и числа —
`docs/reports/`.

## Подписка журнала на отказы

Источник: поправки 13, 27.

- Шов: `add_observer("documents", sink.command_observer)` в `wire_document_sink` после `bind_process`; `remove_observer("documents")`
  в `unwire_document_sink` до `close()`. Ключ `observability.commands.observe: bool = True`, довоз — дорогой `log_success`.
**Выключатель.** Действует с запуска: `wire_document_sink` зовёт `command_manager.set_observers_enabled(...)` по слоям
(`commands.observe`) ДО выхода по пустой фабрике; отсутствие метода у `command_manager` — не сбой. Дальше — `config.reload`
и истечение срока (`sweep_session_ttl` передаёт `command=`; тем же исправляется возврат `log_success`). Readback —
`command.observe`.

**Подписка.** Зовётся, только если `sink.command_observer` вызываем и у `command_manager` есть `add_observer`; сбой
`add_observer` → WARNING, плоскость поднята.
- `IJournal.command_observer(phase: str, ctx: dict, /) -> None` не бросает; зовёт `Services/journal/command_events.py::observe`.
- Карта: `command_observer` → `JOURNAL_COMMAND_EXCLUSIONS` (зовёт только фреймворк).

## Что пишется по отказу

Источник: поправки 13, 27, 34, 92, 93.

- `observe` пишет только по фазе `refused`; цель выбирает «Маршрут отказов команд»; выключенный журнал цели → записи нет, поля не
  собираются; иначе `record(цель, "refuse", op=command, reason_code=refused_by, data={"refused_by"})` с `origin`, `author`, `subject` ниже.
- Запись отказа: `origin = (ctx.get("origin") or "system")[:128]`, `author = (ctx.get("sender") or "")[:128]` — у
  `key_missing`, у отказа исполнителя и у неизвестной команды одинаково.
**Поля записи.** `subject` берётся, только если `data` — `dict` и `data["subject"]` — `str`; берутся первые 256 символов.
Иначе `subject` пуст. Счётчик `command_untagged` (в `stats()` и `STATS_KEYS`) растёт на каждую фазу `refused` с пустым
`tag`.
- Callback, пришедший после `remove_observer` или `close`, допустим и не бросает.
- Ключ серии не меняется: `origin` и `author` в нём уже есть. Отказы делятся так же, но по паре «вход, отправитель».
- `origin` и `author` уже в `filter` памяти и SQL; `CLASSIFY_FIELDS` (1.8) — без `author`.
- Строки до слияния 1.3g есть только на стендах; значения пересекаются, отличать по `ts`. `v` не меняется.
- Журнал, объявленный командой в `observe_tag`, обязан быть объявленным и `delivery: "queued"`: `sync` держит
  отказывающий поток на время записи. Первый объявитель — 4.1; проверка цели — в «Маршруте отказов команд».

## Маршрут отказов команд: настройка

Источник: поправки 49, 62, 86.

**Настройка.** Секция `observability.documents.config.commands`. Ключи: `default: str = ""`, `routes: dict = {}`, `unknown: str`.
- `routes`: ключ — непустая `str`, точное имя команды; значение — непустая `str` (журнал) или `""` / `False` (не писать;
  YAML 1.1 `off`, `no` дают `False`). Иная строка (ключ не `str` или пуст; значение `True`, число, список, `None`, `dict`) и иной
  ключ верхнего уровня `commands` выбрасываются по одному: `command_route_bad` +1, строка лога без значения. `default` не `str`
  → `""`, `command_route_bad` +1. `routes` не `dict` → `{}`, +1.
- Значения `commands` входят в `config_rev` (уже сегодня: ревизия — по всем ключам верхнего уровня, `config.md`).
- **Тип поля.** `JournalSinkConfig.commands: dict[Any, Any]` (`default_factory=dict`); `make_journal_sink` передаёт dict
   как есть, без `_str_keys`. Читается после `_from_old_form`, рядом с `node` (старая форма переносит ключ). Ключа нет → `{}`
   молча. Есть и не `dict` (в том числе `None`) → `{}`, один WARNING с именем типа, `command_route_bad` не растёт.
**Когда действует.** С запуска (смена на ходу - `after-1.0.md`, `reconfigure`). Таблица заменяется целиком, наблюдатель читает ссылку без замка.

## Маршрут отказов команд: разбор

Источник: поправка 62.

- **`build_routes(raw: dict) -> Routes`.** `Routes` заморожен: `default: str`, `routes: MappingProxyType`, `bad: int`. На
   каждый выброшенный элемент `build_routes` сам пишет один WARNING только с `type(...).__name__` ключа и значения.
   `command_route_bad` журнала начинается с `routes.bad`. `False` хранится как `""`. Значение маршрута годно, только если это
   `str` или `value is False` (`0`, `0.0` — брак). Ключа `default` или `routes` нет — не брак; `default: None`,
   `routes: None` — брак, +1. `command_events.__all__` не меняется, `journal.py` берёт `build_routes` по имени. `observe`
   читает ссылку на `Routes` один раз за вызов в локальную переменную.

## Маршрут отказов команд: выбор журнала

Источник: поправки 49, 62, 64, 86.

**Выбор журнала** (только фаза `refused`): `routes[command]` → `ctx["tag"]`, если это непустая `str` →
`default` → нет.
- **Выбор.** `tag` равен `None` или `""` → пропуск к `default`. Любое другое значение `tag` — выбранная цель; не `str` →
   негодна, к `default` перехода нет. `routes[command]` смотрится, только если `command` — `str`. `""` в `routes` → «не
   писать», `tag` и `default` не смотрятся. Негодная или выключенная цель к следующему источнику не переходит.
- **«Объявлен»** — смысл `journals()[имя]["declared"]`, не вызов. Приватный метод `Journal` читает состояние журнала
   (`_states.get(имя)`: `known`, `delivery`, `passport.enabled`). `journals()` и `passport()` на проверке цели не зовутся.
   Порядок: не `str` → имя на `_` → не объявлен → `delivery != "queued"` (всё это негодна); только затем `enabled`
   (выключенный `sync` — негодна). `isinstance(str)` стоит до обращения к dict. У негодной цели `record` не зовётся;
   `bad_records`, `unknown_journal_writes`, `reserved_rejected` не растут. После `close` правила те же; годная цель →
   `rejected_closed` +1.
- нет → записи нет, `command_untagged` +1 («писать некуда»);
- «не писать» → записи нет, `command_route_off` +1;
- цель — имя на `_`, не `str`, не объявлена паспортом (`journals()[имя]["declared"]` ложно или имени нет) или
  `delivery != "queued"` → записи нет, `command_route_bad` +1, WARNING раз на имя цели (без `ctx`, `data`).
- цель выключена (`enabled: false`) → записи нет, счётчики не растут;
- иначе запись по разделу «Что пишется по отказу».
- **WARNING о негодной цели** — раз на ключ: имя цели (`str`) или `type(цель).__name__`. Проверка и добавление в множество —
   под тем же `_stats_lock`, что и счётчик; строка лога — после выхода из замка; команды, `data`, `sender` в ней нет. Замок
   вокруг выбора маршрута не берётся.
- Негодная цель маршрута отказов: имя в строке лога — не длиннее 128 символов.
- **Старая форма** конфига: все построенные по родам журналы `sync`, годной цели среди них нет; явный `queued`-журнал в
   `journals` годен.

## Маршрут отказов команд: каталог, счётчики, цена

Источник: поправки 49, 62, 86.

**Каталог.** `journals()["commands"] = {"default": str, "routes": {команда: журнал | ""}, "unknown": str}` — таблица после разбора, `""` —
«не писать». `NullJournal.journals()` → `{}` (без изменений).
-  `journals()["commands"]` есть всегда, и в ответе при сбое сборки каталога; без секции —
   `{"default": "", "routes": {}}`. `routes` — свежий обычный `dict` (`MappingProxyType` не переходит границу процесса).
   Таблица показывает цели как разобраны, в том числе те, что окажутся негодными при отказе. Ключ `ignored` (1.5a,
   поправка 100) — только при непрочитанных маршрутах: `protection.md`, «Маршрут отказов защищённого прибора».
**Счётчики.** `STATS_KEYS` += `command_route_off`, `command_route_bad`. `command_untagged` остаётся.
**Цена.** Фреймворк не меняется. Успешная команда — 0 (журнал на её фазы не зовётся, `command_manager.py:697`). Отказ — одно
обращение к `dict` и `passport()` (было и в 1.3c) плюс `record` в `queued`.
Отбор в журнале — поля конверта (`op` = команда, `reason_code` = причина, `origin`, `subject`, `process`, `ts`); `data` не
отбирается.

## Неизвестная команда: фаза

Источник: поправки 85, 86.

- Команда, для которой нет обработчика, — тоже отказ: `CommandManager` сообщает наблюдателям фазу `refused` с
  `refused_by = "unknown_command"`.
- Отправитель сохраняется; внутренние рассылки записываются наравне с чужими вызовами и различаются по отправителю.
- Повторы схлопываются, как у прочих отказов. Решение владельца: записывать и помечать, а не отбрасывать.
- Фаза `refused` с `refused_by = "unknown_command"` — только на пути без исполнителя, когда все три условия: имя —
  непустая `str`; `result["reason"] == f"No handler for key '{name}'"`; `dispatcher.get_handler_info(name) is None`.
  Порядок: текст, потом поиск; поиск под `try/except Exception` — сбой даёт «не знаем», ответ команды не меняется.
- У неизвестной команды только `refused`: `tag ""`, `result None`, `ok False`, `dur_ms 0.0`. Выключатель
  наблюдателей действует.
- Не неизвестна: известная команда со `strategy` в сообщении (ответ «No handler», обработчик есть), обработчик сам
  вернул тот же текст, `strategy: chain`, пустое имя.

## Неизвестная команда: журнал и запись

Источник: поправки 86, 92.

- Ключ `commands.unknown: str` — журнал неизвестных команд. Порядок выбора цели для `unknown_command`: `routes[имя]`
  (`""`/`false` — не писать, `command_route_off` +1) → `unknown` (не пустая) → прежний путь (`tag` → `default`). Пусто или
  нет ключа — как `default`. Не `str` — брак `command_route_bad` +1. `publish_policy` проверяет и эту цель (`bad_routes`).
- Запись: `op = имя[:128]`, `subject = ""` (в ключ серии не идёт), `data =
  {"refused_by": "unknown_command"}` плюс `"subject": subject[:128]` при непустой `str` и `"name_len": len(имя)` при длине
  больше 128. `origin` и `author` — как у любого отказа.
- Журнал приложения (1.5k): `command_unknown` — `queued`, `queue: 1024`, `retention_sec: 2592000`, `cap_rows: 20000`,
  `collapse_events: [refuse]`, не защищён; раздел окна «Неизвестные команды».
- Приёмка 2.1 — на отказе `key_missing` известной команды; неизвестную команду проверяют 1.5k и 2.6.

## Литералы тестов маршрута

Источник: поправка 62.

 `test_bad_route_entry_drops_only_itself`: `{"default": "q", "routes": {"ok.cmd": "q",
   True: "СЕКРЕТ-A", "b.five": 5, "b.zero": 0, "b.true": True, "b.none": None, "b.list": ["СЕКРЕТ-B"], "": "СЕКРЕТ-C"}}` →
   `command_route_bad == 7`, в каталоге `routes == {"ok.cmd": "q"}`, `СЕКРЕТ` в `caplog.text` (логгер `Services.journal`)
   нет. `test_bad_section_shapes`: `{"default": 5, "routes": [], "defualt": "q"}` → 3, каталог
   `{"default": "", "routes": {}}`; `{True: 1}` → 1, журнал построен; `commands="СЕКРЕТ"` → 0, один WARNING без значения,
   журнал построен. `test_bad_target_not_written_counted`: цели `"nobody"`, `"s"` (`sync`), `"_policy"`, каждая через маршрут
   и через `tag` (6 отказов) → `command_route_bad == 6`; `command_untagged`, `command_route_off`, `bad_records`,
   `unknown_journal_writes`, `reserved_rejected` равны 0; ровно 3 WARNING о негодной цели; контрольная запись есть.
   `test_catalog_shows_effective_routes`: `{"default": "command_refusal", "routes": {"a.b": "verdict", "c.d": False}}` →
   `{"default": "command_refusal", "routes": {"a.b": "verdict", "c.d": ""}}`, `type(...["routes"]) is dict`.

**Отвергнуто:** таблица в `observability.commands` фреймворка (фреймворк узнал бы журналы; правка горячего пути 1.7); тормоз
частоты в наблюдателе (второй механизм рядом с 1.1c); приставки и узоры имён (аддитивно позже).

## Заметка задаче 4.1

Источник: поправка 49.

- Проверка «журнал `observe_tag` объявлен и `queued`» — в маршруте (выше); отказы хаба между `admit` схлопываются (серия на ключ).
