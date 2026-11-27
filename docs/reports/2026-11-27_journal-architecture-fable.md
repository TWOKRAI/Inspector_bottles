---
title: "Журнал: целевая архитектура, свежий CTO (Fable)"
type: report
date: 2026-11-27
---

# CTO (Fable): архитектура сервиса журнала — пересмотр целиком

**Вердикт: ACCEPT WITH CONDITIONS.** Фундамент оставить, не перестраивать. Достроить три шва, упростить два механизма, срезать лишнее из 1.0.
База: дерево `.claude/worktrees/journal`, ветка `feat/journal-unified-service`, HEAD `03d9f2538`, дерево чистое до и после работы.
Допущение: `1.1a` под ревью — я её не ревьюировал, код читал как есть.
memory hits: `search.py journal document sink storage command` -> 8 уроков, по журналу напрямую нет; применимы `feedback_observability_knobs_switchable_at_any_boundary_zero_cost_off` и `feedback_dedup_by_name_loses_content`.

Пометки: **[З]** — проверил запуском, **[Ч]** — прочитал код, **[К]** — по карте (атлас, граф, grep), сам файл не открывал.

---

## 1. Вердикт и причины

**Оставить без изменений (форма верная):**
- Библиотека в каждом процессе, без отдельного процесса журнала. `Services/journal/journal.py:217` [Ч].
- Один конверт записи, один порт хранилища `IJournalStorage` (`interfaces.py:201`), паспорт журнала на `SchemaBase` (`interfaces.py:154`) [Ч].
- Журнал стоит в готовом шве фреймворка `observability.documents.factory`: `wire_document_sink` `observability_wiring.py:1256`, `bind_process` `:1329`, уборка `:1369`, снятие `:1407` [Ч по grep]. Второго шва нет — это правильно.
- Команда `journal.read`: `builtin_commands.py:725, 748` [К].
- Слои не нарушены: `sentrux check .` — «43 rules checked, All rules pass», exit 0 [З].

**Сквозной путь работает [З]** (зонд на настоящих объектах, хранилище в памяти):
- вход: `record("dev0","admit", subject="robot1", op="move_to", origin="gui", job_id="J1", x=1.5)`;
- выход: `seq 1`, запись `{'journal':'dev0','process':'hub','seq':1,'event':'admit',...,'data':{'x':1.5},'pos':1}`;
- чтение хвоста по курсору после `refuse`: `[('refuse', 2, 'mode_manual')]`.

**Изменить (не перестройка, а три достройки и два упрощения):**
1. Журнал команд пишет не ручной код в хабе, а наблюдатель в `CommandManager`. Сейчас наблюдателя нет [Ч, К].
2. Выключатель журнала команд — в готовой дороге `observability.commands`, а не новая.
3. Срок и потолок — операция порта хранилища, а не запись служебного журнала `_policy`.
4. Запрет для защищённых журналов — одно правило вместо механизма с полом и четырьмя видами отказа.
5. Поле `node` в конверт сейчас, до создания колонок SQL.

---

## 2. Целевая архитектура

### 2.1 Блоки

| Блок | Готов? | Где |
|---|---|---|
| Ядро журнала: конверт, `seq`, доставка `sync`/`queued`, счётчики | готов | `Services/journal/journal.py:217-909` [Ч] |
| Очередь на журнал | готов (фреймворк) | `BatchDrainWorker`, `channel_routing_module/observability/batch_drain.py:109`; подключён `journal.py:296-303` [Ч] |
| Порт хранилища, паспорт, порт проверки автора | готов | `interfaces.py:201, 154, 264` [Ч] |
| Хранилище в памяти | готово | `Services/journal/memory_storage.py` [З через зонд] |
| Шов фреймворка, `journal.read`, счётчики в отчёте | готов | `observability_wiring.py:1151, 1256`; `builtin_commands.py:725` [К] |
| SQL-хранилище | писать (1.4) | поверх `DocumentStore`, `Services/documents/store.py:27`, на `Services/sql` |
| **Наблюдатель команд** | **писать, в плане нет** | `command_module/core/command_manager.py:376-506` |
| **Выключатель журнала команд** | дорога готова, ключ писать | `ObservabilityCommandsConfig`, `observability_config.py:584-599`; довоз на ходу `observability_reload.py:1442, 1571`; образец `set_log_success_enabled`, `command_manager.py:508` [Ч, К] |
| Каталог `journals()`, схема конверта, `config_rev` | писать (1.1b, 1.1d) | `interfaces.py` |
| Одно разрешение срока, политика в хранилище | писать (1.5), с правкой | см. 3.2 |
| Команды `journal.*` и MCP | писать (1.3a, 1.3b) | `backend_ctl/events.py:85` — плоскостей семь, журнала нет [К] |
| Таблица окна | виджет готов, сортировки и скрытия колонок в нём нет | `frontend_module/widgets/tables/structured_table.py:32`, `table_with_toolbar.py:21`; grep `setSortingEnabled\|setColumnHidden\|sortByColumn` в `widgets/tables` — 0 совпадений [К] |
| Выгрузка CSV/XLSX | готова | `Services/sql/export/table_exporter.py:36` [К] |
| Учёт сервиса | готов, обёртку писать | `ServiceHost`, `service_module/host.py:59` [К] |
| Проверка личности | порт готов, наполнение после 1.0 | `Services/auth`; `interfaces.py:264` |
| Действия GUI и откат | после 1.0, блоки есть | `actions_module` (`IActionLogWriter`), `CommandSenderTap` `frontend_module/debug/intent_taps.py:43`, `UiEventTap` `ui_event_tap.py:48` [К] |

Сегодня в дереве около десяти своих «журналов» [К, grep классов]: `AuditWriter` (`Services/auth/audit_writer.py:46`), `SqliteAuditStorage` (`auth/storage/audit_storage.py:76`), `ActionLogWriter` (`Services/sql/action_log/log_writer.py:31`), `DocumentStore`, `ObservabilityStore` (`observability_store.py:192`), `ObservabilityAudit` (`observability_audit.py:131`), `ExchangeLog` (`Services/device_hub/drivers/exchange_log.py:205`), `backend_ctl` `AuditLog` (`audit.py:82`) и `Recorder` (`recorder.py:222`), `SimJournal`. Это и есть очередь переноса после 1.0. `ExchangeLog` (сырой обмен) и `Recorder` не переносятся.

### 2.2 Интерфейсы между блоками

- **Писатель → журнал:** `journal_of(ctx.services).record(journal, event, **поля) -> seq` или шов `append(dict) -> bool`. Сервис без `services` берёт `current_journal()`.
- **Фреймворк → журнал:** только структурно, по имени метода, без импорта `Services`: `append`, `purge_expired`, `close`, `bind_process`, `stats`, `read`, новое `command_observer`.
- **CommandManager → наблюдатель:** `add_observer(name, callback)`, `callback(phase, ctx)`, фазы `received`, `finished`. Команда объявляет себя сама: `metadata={"observe": {...}}`.
- **Журнал → хранилище:** `write_batch`, `read`, `capabilities`, `purge`, `close`; добавить `policy()` и `set_policy(dict)` (см. 3.2).
- **Читатель → журнал:** `read(q) -> страница` с непрозрачным курсором; через границу процесса — команда `journal.read`.
- **backend_ctl → журнал:** только команды роутера. Файл базы напрямую не читать.

### 2.3 Путь записи

```mermaid
flowchart LR
  subgraph P["Любой процесс фреймворка"]
    W["Писатель: плагин, сервис, аудит"] -->|"record / append"| J["Журнал процесса"]
    CM["CommandManager"] -->|"наблюдатель: только объявленные команды"| CC["Отображение команды в запись"]
    CC --> J
    J -->|"sync: поток писателя"| ST["Порт хранилища"]
    J -->|"queued: своя очередь журнала"| Q["BatchDrainWorker"]
    Q --> ST
  end
  ST --> MEM["Память: видна своему процессу"]
  ST --> SQL["SQL: documents.db, journal_hot.db"]
  ST -.->|"одна строка фабрики"| EXT["PostgreSQL, Redis, чужая база"]
  GUI["Окно Журналы: процесс GUI"] -->|"read по курсору"| SQL
  MCP["backend_ctl: journal, journal_admin"] -->|"команды journal.*"| J
  CFG["system.yaml и рецепт: паспорта"] -->|"одно разрешение в запускателе"| J
```

```mermaid
sequenceDiagram
  participant G as GUI или robot_io
  participant C as CommandManager хаба
  participant O as Наблюдатель журнала
  participant J as Журнал хаба
  participant S as Хранилище
  G->>C: команда move_to
  C->>C: обработчик: допуск или отказ
  C->>O: finished, сырой ответ
  O->>J: record admit или refuse с причиной
  J-->>O: seq
  C-->>G: ответ плюс refs: seq, boot
  J->>S: пачка из очереди, поток слива
  Note over C,J: поздний исход прибора пишет хаб: outcome с ref_seq
```

### 2.4 Как масштабируется

- **Больше процессов.** Библиотека в каждом, общее хранилище — файл или база. Потолок SQLite — один писатель на файл; для этого горячие журналы в отдельном файле. Следующий шаг — PostgreSQL строкой фабрики (не проверено: сервера нет).
- **Больше журналов.** Одна запись паспорта. Поток слива создаётся лениво [З]: 20 объявленных `queued`-журналов без записей — потоков 1 (только главный); после первой записи — 2. Моя гипотеза «поток на каждый объявленный журнал в каждом процессе» запуском опровергнута.
- **Больше хранилищ.** Одна строка `storages.<имя>.factory`.
- **Больше машин.** Тождество записи `(process, boot, journal, seq)`; `boot` — `uuid4` (`journal.py:241`) [Ч], между машинами не совпадёт. Не хватает поля `node` (какая линия) — добавить сейчас.
- **Другие базы.** Адаптер порта; чего база не умеет — честный ответ `unsupported` через `capabilities()`.
- **Супер-журнал.** Фундамент даёт: каталог `journals()`, способности, запрос и страницу v1, порт. Ключевой будущий блок: **один настраиваемый адаптер «таблица SQL как журнал только для чтения»** (таблица и соответствие колонок — в паспорте, доступ через `Services/sql`). Тогда любая база появляется в окне без кода. Операции над чужими базами и права — не спроектированы, в 1.0 не нужны.

---

## 3. Где план или код ошибаются, избыточны или недостроены

### 3.1 HIGH — первый потребитель привязан к одному плагину

Задача 4.1 пишет `admit`/`refuse` руками в `Plugins/hub/device_hub/plugin.py` (`tasks/4.1.md:14`). Это журнал одного хаба, а не «один механизм для всех устройств».
- Все команды идут через `CommandManager.handle_command` (`command_manager.py:376`); пользователи модуля по карточке атласа: `router_manager.py:1377`, `process_manager_process.py:22`, `process_managers.py:213` [К].
- Наблюдателя нет: в списке методов класса по графу и в коде `:376-506` его нет [Ч, К].
- Два края, которые наблюдатель обязан закрыть [Ч]: отказ `key_missing` выходит мимо `_finish_command` (`:434`); ответ `success: False` считается успехом — ошибкой считается только `status == "error"` (`:485`).
Вердикт предыдущего CTO по крючку подтверждаю. В план он не внесён.

### 3.2 HIGH — политика срока как запись журнала `_policy` не масштабируется

Д7 п. 3: «битая или обрезанная запись = записи нет», тогда общее хранилище не убирается.
- Вход: запись `_policy` с N журналами через сегодняшний `to_document_row` (`Services/documents/schema.py:52-76`, `PAYLOAD_CAP = 8192` `:25`).
- Наблюдал [З]: 125 журналов — 7909 символов, не обрезано; **150 журналов — обрезано**; 300 — обрезано.
- Следствие по тексту Д7: от ~130 журналов в одном хранилище уборка молча останавливается (счётчик и одна строка лога).
- Оговорка: 1.4 и 1.5 не написаны; путь записи `_policy` в 1.4 может обойти этот потолок. Риск конструкции, не дефект кода.

Решение: политика — метаданные хранилища, не запись. Порт получает `policy() -> dict` и `set_policy(dict)`; SQL кладёт её в таблицу `journal_meta`, которую 1.4 и так создаёт под счётчик `pos`. Redis сможет отобразить её в свой TTL. Уходят: особый случай `read("_policy")`, правило «обрезанная запись», зависимость от потолка `data`. Проверка имён на `_` (`journal.py:462`) остаётся — она безвредна.

### 3.3 MEDIUM — «ноль, когда выключено» выполняется только при проверке до вызова

Замер [З], 20000 вызовов, типичные поля команды:

| Вызов | мкс |
|---|---|
| проверка одного флага | 0.03 |
| `NullJournal.record` | 0.61 |
| `record` в выключенный журнал (`enabled: false`) | 1.91 |
| `record` в `queued`-журнал | 14.97 |
| `record` в `sync`-журнал (память) | 12.81 |

Команда целиком стоит 12.53 мкс (замер предыдущего CTO, я не повторял). Значит:
- запись в журнал примерно удваивает цену команды на её потоке → включать **только объявленные** команды, никогда «все»;
- выключатель обязан стоять в наблюдателе до сборки полей (0.03 мкс), а не внутри `record` (1.91 мкс).
Заметка на потом: `_normalized` сериализует `data` в JSON на каждой записи только ради размера (`journal.py:1100-1101`) [Ч]; хранилище сериализует второй раз.

### 3.4 MEDIUM — запрет укорачивать защищённые перестроен (1.5a)

Сейчас: «выше L1 повышать можно, понижать нельзя», `keep(v) = +∞`, `protected_floor`, `allow_protected_lowering`, `rejected_overrides` с четырьмя видами. Слово владельца — «пока запрещаем». Достаточно одного правила: у защищённого журнала `retention_sec`, `cap_rows`, `protected`, `enabled` берутся только из L1; значение из слоя выше — отказ по имени поля и счётчик. Это сужает слова «срок хранения тоже в рецепте» для защищённых журналов — вопрос владельцу (п. 5).

### 3.5 MEDIUM — мелкие расхождения в сданном коде

- Голый `logging`: `journal.py:59`, `wiring.py:19` [З grep]. Правило R4 проекта — логи через менеджеры; взять `FallbackLogger`, как в `Services/documents/wiring.py`.
- Два разных правила обрезки [Ч]: `documents/schema.py:62-68` (`_original_len`, счёт в символах) и `journal.py:1102-1103` (`_bytes`, счёт в байтах). В 1.4 оставить одно, иначе обрезанная запись обернётся дважды.
- Три приведения к JSON в трёх местах (уже в `OPEN_QUESTIONS.md:2697`). Нормализатор `journal.py:921-1104` написан и принят — не трогать, свести во фреймворк после 1.0.

### 3.6 Оправданы ли 23 задачи и ~12M

По таблице Д12 (`design.md:290-312`): столбец «Старт» в сумме 5.04M из 11.88M — **42 % бюджета это стартовый контекст участников**, не работа. Поправка 8 одна дала +2.36M (стадия 0 у 20 задач, слепой тестер у 15).
- Конструкция в целом не раздута: каждая из достроек отвечает прямому слову владельца (`backend_ctl`, data_schema, конструктор).
- Раздут процесс и четыре механизма: `_policy` записью, пол защищённых, отдельная 1.5b, отдельная 1.6.
- Правило проекта — слепой тестер «один раз на механизм», не на задачу. Задачи без нового механизма (1.3b — проводка инструментов, выгрузка через готовый `TableExporter`, документы 1.2) идут цепочкой «developer с красными → reviewer». Это решение лида; оценка экономии 0.5–0.8M — грубая.
- Слить задачи механически нельзя: предел 10 красных и 6 файлов на задачу. Экономия — срезом объёма, не склейкой.

**Наименьшая 1.0, которая держит фундамент (16–17 задач):**
- фундамент: 1.1, 1.1a, 1.3 (есть код) + 1.1b, 1.1d, 1.2, 1.4, 1.5, 1.5a (тонкая), 1.3a, 1.3b;
- журнал команд: Ф1, 1.3c, 4.1 (тонкая), 4.2, 4.4;
- окно: 2.1, 2.2, 2.4 (с выгрузкой), 2.6.
За 1.0 без риска для фундамента: 1.1c (механизм; поле `repeats` — сейчас), 4.3, 1.6 как задача.

---

## 4. Дельта плана

**Добавить**
- **Ф1 (фреймворк, `command_module`, teamlead, ревью IPC):** `add_observer`/`remove_observer`; фазы `received`, `finished`; видны `key_missing` и отказ исполнителя; `refs` в dict-ответе; исключение наблюдателя не меняет ответ; без подписчика — одна проверка. Ключ `observability.commands.journal` в `ObservabilityCommandsConfig`, довоз готовой дорогой. Тем же ADR — долг `:485` (ответ `success: False` считается успехом): чинить вперёд или записать.
- **1.3c (после Ф1 и 1.3a):** шов подписывает `sink.command_observer` в `wire_document_sink` и снимает в `unwire_document_sink`; в `Services/journal` — отображение `ctx` в конверт; проверка `enabled` до сборки полей.

**Изменить**
- **1.1b:** зарезервировать член `IJournal.command_observer(phase, ctx)`; `FallbackLogger`.
- **1.1d:** в конверт сразу `repeats` и **`node`** (умолчание `""`, ставит библиотека из конфига стока). Решаю сам, уровень ADR: колонка сейчас стоит одну строку, позже — миграция каждого хранилища.
- **1.2:** общий набор хранилища проверяет `policy()`/`set_policy()`; туда же тонкий `Services/journal/service.py` (`IService`, без владения запуском).
- **1.4:** политика и `purged:<журнал>` в `journal_meta`; одно правило обрезки.
- **1.5:** `publish_policy` зовёт `set_policy` порта, а не пишет запись `_policy`.
- **1.5a:** правило «защищённый — только L1» + `reconfigure` горячих полей. **1.5b влить сюда**; возврат после истечения L3 — одним красным тестом.
- **1.3b:** инструменты `journal`, `journal_admin` на `send_command_many`; аномалии журнала в `overview.py`; плоскость `journal` в `events.py` питателем-опросом. Не уложится в 6 файлов — питатель отдельной 1.3d.
- **4.1:** объявить `observe` у команд хаба, `reason_code` в отказах, поздний `outcome`. Ручные `admit`/`refuse` убрать.
- **2.2:** сортировку и скрытие колонок писать в виджет фреймворка, не новым классом в прототипе. **2.3 влить в 2.4** (выгрузка — вызов `TableExporter`).

**Снять из 1.0**
- 1.6 как задача: замер — в приёмке фазы, скрипт до 50 строк, прогон помощником.
- 4.3 — после 1.0; до того окно показывает «допуск без исхода, `boot` сменился».
- 1.1c — оставить в 1.0 только по слову владельца (п. 5), и тогда последней, после 1.3c.

**Порядок и цепочки**
- A (`Services/journal`, `Services/documents`): 1.1a (закрыть ревью) → 1.1b → 1.1d → 1.2 → 1.4 → 1.5 → 1.5a.
- B (`process_module`, `backend_ctl`): 1.3a → 1.3c → 1.3b.
- C (`command_module`): Ф1 — сразу, параллельно. Перед запуском сверить FILES: ключ конфига лежит в `process_module/configs/observability_config.py` и `managers/observability_reload.py`, это модуль цепочки B.
- Затем: окно 2.1 → 2.2 → 2.4 → 2.6 и, когда Р2 откроет, 4.1 → 4.2 → 4.4.

**Что менять в сданном коде сейчас, пока на него не легло остальное**
1. `interfaces.py:31-57` — `node` и `repeats` в конверт (до 1.4).
2. `IJournal` — члены `command_observer`, `journals`, `reconfigure` одним открытием протокола (1.1b).
3. `IJournalStorage` — `policy`/`set_policy` (1.2), пока хранилище одно.
4. `journal.py:59`, `wiring.py:19` — `FallbackLogger`.
Остальной сданный код не переделывается.

---

## 5. Риски и вопросы владельцу

**Риски**
- Фаза 4 ждёт полосу Р2 (`device_hub`, `robot_io` — чужие до слияния). Ф1 и 1.3c от Р2 не зависят: журнал команд можно показать раньше на `system.run.*` и на симе.
- Ф1 правит ядро фреймворка на горячем пути команд: нужен замер «без подписчика» до и после.
- Довоз `config.reload` до секции `documents` во все процессы не доказан никем. На нём стоят 1.5a и выключатель.
- PostgreSQL и Redis не запускал никто; «подключается строкой фабрики» — утверждение конструкции.
- Команды, снятые до `CommandManager` (фильтр роутера), журнал не увидит.

**Вопросы владельцу (моя рекомендация — в скобках)**
1. Защищённые журналы (`verdict`, `audit`, `device_command`): срок и потолок задаются только в `system.yaml`, рецепт их не меняет, пока нет защищённого рецепта? (Да.)
2. Склейка одинаковых отказов: в 1.0 или первой задачей после? (В 1.0, но последней; поле `repeats` — сразу.)
3. Какие команды журналируются по умолчанию? (Команды приборов через хаб и `system.run.*`; остальное — объявлением в конфиге.)
4. Исход `unknown` при перезапуске хаба (4.3) — после 1.0? (Да.)

---

## Что оставил открытым

- **Живой бэкенд и стенд не поднимал**, `backend_ctl` MCP не вызывал, окно не запускал. Наборы тестов не запускал (по заданию).
- **Наблюдателя команд нет** — запускать нечего; путь `command_manager.py:376-506` прочитан, не исполнен. Цену команды 12.53 мкс не перемерял.
- **1.4, 1.5, `reconfigure` не написаны.** Зонд обрезки исполнял сегодняшний `to_document_row`; будущий путь может отличаться.
- **Ленивость потока слива** проверена только на хранилище в памяти.
- **Не читал:** `docs/reports/2026-11-26_journal-design.md` — в этом дереве его нет (коммиты `87b691c48`, `58661ea0a`, ветка `docs/robot-device-architecture`); ревью `docs/reviews/2026-11-27_task-*.md`; тексты задач кроме 4.1; `Services/documents/store.py` и `wiring.py`; `memory_storage.py`.
- **Только по grep, файлы не открывал:** `StructuredTableWidget`, `TableExporter`, `ServiceHost`, `actions_module`, тапы GUI, `backend_ctl/overview.py`, `observability_reload.py`.
- **Инструменты:** атлас — индекс и две карточки (`command_module`, `services/documents`); `atlas ref command_module --symbol handle_command` ответил «symbol not found». graphify — два запроса; граф без кода журнала. sentrux — только CLI `check`; MCP `health` и `dsm` не запускал. qex не использовал (устарел). Context7 недоступен и не понадобился.
- **Числа бюджета моей дельты — оценки**, не замер. Точная только доля старта: 5.04M из 11.88M по таблице Д12.
- Порог обрезки `_policy` лежит между 125 и 150 журналами; точное число не искал.
- В `OPEN_QUESTIONS.md` ничего не писал (нет права записи). Лиду внести: вопросы 1–4 выше; «довоз `config.reload` до `documents`»; «`success: False` считается успехом в метрике команд».

Зонд: `C:/Users/INNOTECH/AppData/Local/Temp/claude/65f734dde6ea3dc7/91b3f63b-982f-47c2-950e-1e333ec5a52f/scratchpad/p9_arch_probe.py`
Ключевые файлы:
- `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/Services/journal/journal.py`
- `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/Services/journal/interfaces.py`
- `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/Services/documents/schema.py`
- `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/multiprocess_framework/modules/command_module/core/command_manager.py`
- `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/multiprocess_framework/modules/process_module/configs/observability_config.py`
- `d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal/plans/2026-11-27_journal-unified-service/design.md`
