# Конверт записи

Поля конверта, разбор входа, копия `data`, схема, смысл `origin` и `author`. Поле `group` и всё о группах - `groups.md`.

## Поля конверта и умолчания

Источник: основа; поправки 6, 13, 19, 86.

- `ENVELOPE_V1_FIELDS: dict[str, object]` — поле → умолчание (изменяемые копируются на запись): `v`=0, `journal`="", `ts`=0.0,
  `process`="", `source`="", `boot`="", `seq`=0, `event`="", `level`="", `level_no`=0, `summary`="", `origin`="", `author`="",
  `author_check`="", `author_verified`=False, `subject`="", `subject_kind`="", `op`="", `job_id`="", `ref_seq`=0, `outcome`="",
  `reason_code`="", `reason`="", `dur_ms`=0.0, `data`={}. Без `pos` и `cursor`. Библиотека пишет `v`=1.
- Кроме перечисленных выше в конверте есть `repeats` = 1, `node` = `""` и `group` = `""` (поле `group` - `groups.md`).
- Всего полей 28. Порядок схемы и `order`: `v, journal, ts, process, source, boot, seq, event, level, level_no, repeats,
  node, summary, origin, author, author_check, author_verified, subject, subject_kind, op, job_id, ref_seq, outcome,
  reason_code, reason, dur_ms, data`, затем `group` (объявляется после `data`).
- `v` остаётся 1: новые поля идут с умолчанием.

## Разбор входа

Источник: основа; поправки 7, 19, 78, 86.

- `append(record)`: непустой `kind` сильнее `journal`; ключ `kind` не хранится. `record(journal, event, /, **fields)`:
  позиционные `journal` и `event` сильнее одноимённых ключей и `kind` из `fields`; эти ключи не хранятся и в `data` не идут.
- Нет ни `kind`, ни `journal` (или не непустая строка), `record` не dict → `False`/0, `bad_records` +1.
- `v`, `process`, `boot`, `repeats`, `node` писателя перекрываются молча: не идут ни в поле, ни в `data`. Свой `seq` писателя (аудит: `observability_audit.py:260,344`) →
  `data["seq"]`.
- `ts`: нет или `None` → время библиотеки; не `int`/`float`, `bool`, не конечное → время библиотеки, `bad_field_values` +1.
  Правило `level_no` - раздел «Важность». `source`: `None` или `""` → `process`.
- Остальные строковые поля конверта: `None` → `""`; не `str` → `str(value)`. `ref_seq`, `dur_ms`: `None` → 0; не число
  или `bool` → 0, `bad_field_values` +1.
- `data` не dict → `{"value": data}`. Лишний ключ верхнего уровня → `data[ключ]`; занят → `data["extra.<ключ>"]`.
- `_truncated`: если `len(json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")) > 8192`, то `data` =
  `{"_truncated": True, "_bytes": <этот размер>, "_head": <первые 1024 символа той строки>}`.
- Окно допустимого `ts` писателя (ключи `ts_past_max_sec`, `ts_future_max_sec`) - `write.md`.
- Ключ `group` писателя - только подсказка (`groups.md`).

## Копия `data` и предел

Источник: поправки 5, 6.

**Копия `data` (1.1).** Писатель и читатель объектов с хранилищем не делят. Два слоя.
- **Библиотека** (`Journal`, одна функция до любого хранилища, numpy не импортирует): ключ → `str(key)`; ключи,
  совпавшие после приведения, — побеждает позднее значение, в тот же dict добавляется `_collisions: [ключи]`; `bool`,
  `int`, `float`, `str`, `None`, `list`, `tuple`, `dict` — как в JSON; `numbers.Integral` → `int`, `numbers.Real` →
  `float`; объект с `.item()` без длины (скаляр numpy, и `bool_`) → `.item()`; объект с `.tolist()` → `.tolist()`;
  не-конечное число → `None`; прочее → `str(v)` (бросил — `None`); суррогаты → `?`.
- `stats()["data_normalized"]` (в `STATS_KEYS`): +1 за каждый совпавший ключ, не-конечное число и уход в `str(v)` или
  `None`. Приведения чисел без потери не считаются.
- Значение с целым атрибутом `size` больше `DATA_CAP_BYTES`
  (массив) не разворачивается никогда: весь `data` → `{"_truncated": True, "_bytes": 0, "_head": ""}` (массив 480×640×3 стоил
  0.62 с на потоке писателя до той же обрезки). Преобразование бросило → `str(v)`, бросил и он → `None` (`data_normalized` +1);
  запись не теряется никогда. Контейнеры читаются со снимка (`list(items)`): писатель может менять их параллельно.
- **Предел.** Больше `DATA_CAP_BYTES` → `_truncated` (форма — раздел «Разбор входа»). Вложенность глубже 32 уровней (`data` —
  уровень 1) → `{"_truncated": True, "_bytes": 0, "_head": ""}`. Предел — константа, не предел рекурсии.

## Схема конверта

Источник: поправки 6, 19, 25, 86.

- `EnvelopeV1(SchemaBase)` в `interfaces.py` — одно описание конверта: у каждого поля тип, заголовок
  (`FieldMeta(описание)`) и порядок (`FieldMeta(ui_order=n)`). `ENVELOPE_V1_FIELDS` выводится из схемы (поле → умолчание),
  второго списка нет. Поле `repeats: int` = 1 (схлопывание повторов, `write.md`).
- Проверки Pydantic на каждой записи нет: негодное значение записи не роняет, правила «Разбор входа» прежние.
- `journals()["envelope"]` — по элементу на каждое из 28 полей (без `pos`, `cursor`), ровно ключи `field, title, type,
  order`; `type` ∈ `"int","float","str","bool","dict"`; `title` — непустое описание `FieldMeta`; `order` — уникальные целые,
  список по возрастанию.
- `title` и `order` в `journals()["envelope"]` — `FieldMeta.description` и `FieldMeta.ui_order` схемы.

## Важность: `level_no`

Источник: поправки 6, 7, 19, 25.

- `level_no` — шкала фреймворка (OTel SeverityNumber, `channel_routing_module/levels.py:61-67`: DEBUG 5, INFO 9, WARNING 13,
  ERROR 17, CRITICAL 21). Нет `level_no` (или `None`), есть `level` → `severity_of(level)` (`levels.py:116`); незнакомое имя
  → 0. Порог «предупреждение и выше» — `{"level_no": {"gte": 13}}`.
- `level_no`: нет или `None` → `severity_of(level)`, без счётчика; `int` (не `bool`) в 0…24 —
  как есть; прочее → `severity_of(level)` и `bad_field_values` +1. Незнакомое имя уровня (в том числе `WARN`, `FATAL`) → 0.
- `level_no` из `level` считается по **исходному объекту** писателя: `severity_of(level)`; -1 или исключение → 0. Поэтому
  `level=LogLevel.ERROR` даёт 17, а текст поля остаётся `str(value)` по разделу «Разбор входа».

## Бросающие `str()` и границы обещания «запись не теряется»

Источник: поправки 7, 19, 30.

- `str()` поля конверта бросил → умолчание поля, `data_normalized` +1.
- `str()` поля бросил: поле берёт умолчание, у `source` умолчание — `process`; то же для позиционного `event` у `record`.
- Ключ с бросающим `str()` : `{k: 1}` → `data == {"None": 1}`,
  `data_normalized` +1 (как сегодня); тот же `k` и на верхнем уровне, и в `data` (`{k: 1, "data": {k: 2}}`) → запись есть,
  `data == {"None": 2, "extra.None": 1}`, `data_normalized` +2.
- «Запись не теряется» относится к бросающему `str()` значений и ключей и к `level`, `level_no`
  настоящих типов. Объект с бросающими `__eq__`, `__float__`, `__int__`, `__class__` может стоить записи
  (`bad_records` +1): это край, не обещание.

## `node`

Источник: поправки 13, 19, 25, 30.

- `node: str = ""` — линия или узел; ставит библиотека из `JournalSinkConfig.node: str = ""`; писатель не перекрывает (как
  `process`). Колонка SQL `node TEXT NOT NULL DEFAULT ''` (1.4). Тождество записи прежнее: `(process, boot, journal, seq)`.
- `JournalSinkConfig.node` не `str`
  (в том числе `None` из пустого `node:` в YAML) → `""` и строка лога без значения; сборка не бросает.
- Строка лога о негодном `JournalSinkConfig.node` называет поле `node`, значения не несёт.
- `node` из конфига проходит ту же чистку суррогатов, что и строки записи.

## Значения писателя, которые чистит журнал

Источник: поправка 64.

- Каждая строковая колонка конверта (`_STRING_FIELDS`, `event`, `source`, `journal`, `process`; `node` — раздел «`node`»):
  суррогаты → `?`, без счётчика. Так же, как в `data`. Два разных значения с суррогатами могут стать одинаковыми (это касается
  и ключа схлопывания). Свойство курсора «ключ восстанавливает значение, в том числе суррогаты» остаётся свойством хранилища.
- `ref_seq` вне `[-2**63, 2**63-1]` → умолчание поля и `bad_field_values` +1.
- Хранилище своей защиты не имеет: прямой `write_batch` мимо журнала по-прежнему отвергает пачку целиком (правило SQL-хранилища в силе).

## Смысл полей `origin` и `author`

Источник: поправка 92.

- `origin` — каким входом пришла команда (или смена, о которой запись). `author` — кто отправил: человек из пропуска
  (3.3, после 1.0), иначе `sender` сообщения, иначе `""`. `author` не бывает `"system"`: пусто — «отправитель неизвестен».
- Оба поля — заявление отправителя. В 1.0 не проверяются: `author_check = ""`, `author_verified = False`.

## Словарь входов 1.0

Источник: поправка 92.

| `origin` | Кто ставит | Когда |
|---|---|---|
| `gui` | `CommandSender` (`frontend_module`), аргумент `origin` (умолч. `"gui"`) | встроенный GUI и Пульт |
| `backend_ctl` | `SocketBridgeAdapter.on_inbound`: `setdefault("origin", имя канала)`; `journal.record` — литералом | сообщение из сокета без своей метки |
| `system` | `command_events.observe`, когда метки нет | процессы системы; сообщение без метки (консоль, `MessageAdapter`) |
| `line` | `robot_io` (4.2), ключ `origin` в сообщении команды хаба | задание с линии |
| `""` | — | запись не о команде (вердикт, строки старого файла); документ аудита с механизмом `command:*` |

- Значение вне словаря журнал пишет как есть (обрезка до 128 знаков): словарь — договор ставящих, не фильтр журнала.
  Новый вход (шлюз 2.0) ставит своё имя канала без правки журнала.

## Где поля едут в сообщении (Dict at Boundary)

Источник: поправки 92, 93.

- Было: `sender` (верх сообщения, `str`). Добавлено: `origin` (верх сообщения, `str`). В `data` поля не кладутся.
- `build_command_message(..., origin: str | None = None)`, `build_system_command_message(..., origin=None)`: задан —
  ключ `origin` сразу после `data`; не задан — форма прежняя байт в байт.
- `ctx` наблюдателя команд (раздел «Наблюдатель команд») += `"origin": str`: `message["origin"]`, не `str` → `""`.
- Пересылка `process.command` (`ProcessManager._handle_process_command`): внутреннее сообщение получает `sender` и
  `origin` внешнего конверта (только `str`); одноимённые ключи `data` остаются в `data`. `system.shutdown` — прежний
  `_sender` в `data` (ADR-PMM-041).
- Контракт команды сверяет `data` (`params_in_data`), поэтому `origin` верха не «лишний».
- Подделать может любой процесс системы (собирает dict сам) и любой клиент сокета с токеном (хост метку не перетирает; до 2.0 принято владельцем). Обработчик команды видит только `data`: ни `sender`, ни `origin` ему не приходят.

**Отправитель через реле PM.**
- Команда окна в чужой процесс идёт так: `CommandSender._route_command` → `process.relay` (системная команда в PM,
  `command_sender.py:107-110`) → `_cmd_process_relay` (`process_manager_process.py:5058`) → `send_message` →
  `ProcessCommunication.send_to_process`, который ставит `sender = ProcessManager` (`process_communication.py:211`).
  `origin` внутреннего сообщения доезжает, отправитель — нет.
- `_cmd_process_relay` до `send_message` ставит ключ верха `author` = `inner["sender"]`, если это `str`; иначе снимает
  ключ `author`: чужое значение дальше не едет. `send_to_process`, адрес ответа и fence не меняются.
- Ключ верха `author` (`str`) — отправитель, когда `sender` переписал пересыльщик. Ставит его в 1.0 только реле PM.
  До 1.3g ключ верха `author` в сообщениях команд не используется (`git grep`, `e9a8a28c6`).
- Метку `gui` несут все четыре вызова билдера в `CommandSender` (`send_command`, `send_system_command`,
  `request_command`, `request_system_command`); у команды через реле — и конверт `process.relay`, и `inner_message`.
