# Окно: панель, языки и тексты экрана

Панель журнала, разделы, колонки, выбор группы, тексты и языки, карточка сервиса, правки `system.yaml` под окно и группы.

## Колонки паспортов

Источник: поправки 70, 94.

- Колонки паспортов задаёт `system.yaml`: `device_command` — `columns: [ts, event, subject, op, origin, author, outcome,
  reason_code, reason, repeats]`; `command_refusal` — `columns: [ts, process, op, reason_code, origin, author, subject, repeats, group]`.
- Элемент `"group"` в конце `columns` у `device_command` и `command_refusal` добавляет задача 1.5k (`system.yaml`).
- `author` у `command_refusal` — решение владельца «Добавить колонку» (`decisions.md`).
- `columns` у `command_unknown` — `[ts, process, op, origin, author, repeats, group]`.
- У остальных паспортов `columns` в 1.0 нет.

## Модель и панель

Источник: поправки 70, 76.

- `JournalModel(columns: list[str], titles: dict[str, str], parent=None)`, `set_records(records)` заменяет содержимое. Заголовок —
  `titles.get(поле, поле)`; для `ts` — «Время». Ячейка: `ts` → `datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")`;
  прочее — `str(значение)`; поля нет или `None` → `""`; `repeats` всегда числом.
- `JournalPanel(journal: IJournal, name: str, default_columns=("ts", "event", "subject", "summary"), parent=None)`. Члены: `model`,
  `refresh()`, `next_page()`, `status_text() -> str`, `action_buttons() -> [btn_refresh, btn_next]`. `objectName`:
  `journal_panel_<name>`, `journal_table_<name>`, `journal_status_<name>`.
- `refresh()`: `columns = journal.passport(name).get("columns") or default_columns`; `titles = {e["field"]: e["title"] for e in
  journal.journals().get("envelope", [])}`; `journal.read({"journal": name, "order": [["pos", "desc"]], "limit": 100})`.
  `next_page()` — тот же запрос плюс `after = next` прошлой страницы; страница заменяет таблицу; `btn_next` активна только при
  `has_more`. «Обновить» возвращает первую страницу.
- Таблица панели — `QTableView` с `objectName` `journal_table_<name>`; строка состояния — `QLabel` `journal_status_<name>` с
  тем же текстом, что `status_text()`; при `""` метка пуста или скрыта.
- Тексты кнопок: `btn_refresh` — «Обновить», `btn_next` — «Дальше».
- Конструктор панели и `ObservabilityTabs` не зовёт у журнала ничего: ни `read`, ни `passport`, ни `journals`.
- Ячейка `ts` без числового значения → `""`; `repeats` у записи без этого поля или с `None` → `"1"`.

## Строка состояния и разделы

Источник: поправки 70, 83.

- Строка состояния, первое подходящее: `not_wired` → «журнал не настроен в процессе GUI»; `denied` → «нет доступа»;
  `unsupported` → «хранилище не умеет: <detail>»; другой `error.code` → «ошибка чтения журнала: <code>»; `lost` → «часть записей
  потеряна»; записей нет → «записей нет»; иначе `""`. При `error` таблица пуста, `btn_next` выключена.
- Разделы: ключ — имя журнала (`device_command` «Команды приборов», `command_refusal` «Отказы команд»); открывается
  `ObservabilityTabs.select_tree_key(<имя>)`.
- Окно 1.0: разделы «Команды приборов» и «Отказы команд», колонки из конфига; сортировка, фильтры, выгрузка — 2.2, 2.4
  после 1.0.
- Выгрузка (2.4) на `denied` останавливается с тем же текстом, что строка состояния.

## Языки и тексты экрана

Источник: поправка 89.

- Всё, что окно показывает о записях (заголовки колонок, журналов, групп), приходит из `journals()` и паспорта. В записи
  — только идентификаторы и коды. `reason` и `summary` — пояснение на одном языке; смысл несёт `reason_code`.
- Надписи самого окна (кнопки, строки состояния, «Все группы») — код окна; другие языки — после 1.0.
- Известное исключение 1.0: заголовок `Время` колонки `ts` задан в коде окна (`journal_model.py:15`); его держит тест 2.1.
- Текст `reason` и `summary` уже записанных строк при смене языка не переводится.

## Выбор группы в разделе (2.1a)

Источник: поправки 89, 95.

- В разделе журнала — выпадающий список: первым «Все группы», дальше группы каталога `journals()["groups"]` по
  идентификатору, заголовок с отступом в два пробела на каждый уровень ниже первого.
- Список заполняется на «Обновить» и активации раздела из того же вызова `journals()`, что даёт заголовки колонок
  (`journal_presenter.py:47`). Конструктор журнал не трогает: до первого чтения в списке одно «Все группы».
- Выбор группы `g` — новое чтение с первой страницы, `where {"group": {"prefix": g}}`; «Все группы» — без `where`.
  Выбранная группа пропала из каталога — выбор «Все группы».
- Ячейка колонки `group` — `title` из каталога; идентификатора нет в каталоге — идентификатор как есть; `""` — пусто.
- `journals().get("groups", {})`: `NullJournal.journals()` отдаёт `{}`. Элемент не dict или без `str` `title` — пропуск.
- Отступ подписи — `"  " * id.count(".")`, даже если предок не объявлен. `group_titles` — заголовки без отступа.
- `refresh()`: после разбора каталога и ДО `_read` выбор вне каталога становится `None`. Вернулась группа в каталог —
  выбор остаётся `None`.
- `next_page` `journals()` не зовёт и шлёт тот же `where`, что первая страница.
- Список: сигнал `currentIndexChanged`. `set_group` и `refresh()` — внутри ОДНОГО вызываемого под `_load`. Смена во время
  чтения не меняет выбор presenter; `_show` внешнего чтения возвращает список к `view.group`.
- `_show` ставит пункт по `view.group` (`None` → индекс 0), перезаполнение под `blockSignals(True)`.
- Список стоит в layout панели над строкой состояния; `action_buttons()` не меняется.
- `set_columns(..., None)` равно `{}`.
- Выбор свой у каждого раздела; переход между разделами его не меняет.

## Тесты 2.1

Источник: поправка 70.

- Рецепт теста. Настоящий журнал — `make_journal_sink(cfg)`, `cfg` = `observability.documents.config` из `system.yaml`, где
  **каждое** хранилище заменено на `{"factory": "Services.journal.memory_storage:make", "config": {}}` (иначе откроются и
  мигрируют настоящие `data/*.db`). Писать `j.record(<журнал>, <событие>, …)`, затем `j.flush()`, в конце `j.close()`.
  `ObservabilityTabs(source=<фейк RecordSource>, journal=j)`. Тест `NullJournal` сначала зовёт `reset_current_journal()`.
- Ожидания (литералами): порядок заголовков равен `columns`; без `columns` — ровно `ts, event, subject, summary`; `reason_code` →
  «Код причины»; 150 записей `r0…r149`: первая страница 100 строк, сверху `r149`, после `next_page` 50 строк, сверху `r49`,
  кнопка выключена; все строки состояния — на фейковых страницах; после конструктора вызовов `read` 0, после активации раздела
  один с `limit=100`.

## Тесты 2.1a: красные, тесты автора, инъекции, живой пункт

Источник: поправка 95.

Этот список главнее DESIGN, REDS и инъекций карточки `tasks/2.1a.md`.
- Tester выбирает пункт через `combo.setCurrentIndex(combo.findData(id))`; список находит
  `findChild(QComboBox, "journal_group_<name>")`.
- Фейк журнала: RED 5, 6, 7 — фейк с колонкой `group` в паспорте (настоящий журнал пишет подсказку вне каталога как
  `""`). RED 8 — фейк отдаёт `unsupported` только на запрос с `where`.
- RED 4: 150 записей `system` и записи `devices`, выбрана «Система»: «Дальше» → `where` `prefix system` и `after`, 50
  строк; затем «Приборы» → `where` `prefix devices`, без `after`.
- RED 6: перед «Обновить» каталог получил `cameras` «Камеры» (по идентификатору раньше `devices`) →
  `currentData() == "system"`, в запросе `prefix system`.
- RED 7: ещё `currentIndex() == 0` и текст «Все группы»; группа вернулась в каталог, ещё «Обновить» — выбор тот же «Все
  группы», `read` без `where`.
- RED 10: и пункт списка, и ячейка — «Приборы».
- RED 11 (`tests/test_journal_panel.py`, `test_device_command_section_columns_from_yaml`): в ячейке группы `"devices"` →
  `"Приборы"`. Этот файл добавляется в FILES, меняет только tester и только этот литерал.
  `test_refusal_section_columns_from_yaml` (`""`) не меняется.
- Смена группы из `read`: выбор прежний, «Дальше» шлёт прежний `where`.

| Поломка | Ожидаемые красные |
|---|---|
| чтение каталога в конструкторе | 2 |
| курсор не сброшен при смене группы | 4 |
| `where` только на первой странице | 4 |
| `_read` без `where` при выбранной группе | 3, 4, 6, 8 |
| ячейка — идентификатор | 5, 10, 11 |
| выбор сохраняется по индексу | 6 |
| выбор не сброшен в presenter на пропавшей группе | 7 |
| `set_group` вне `_load` | тест автора |

Перед «Обновить»: `backend_ctl send_command devices robot_point_list {}` (как в `tasks/2.6.md`).

## Задача 1.5k: `system.yaml`, снимки, тесты окна, живой запуск

Источник: поправка 94.

- В diff снимков, в каждом блоке `documents` (13 и 9): новые ключи (`undeclared`, `ts_past_max_sec`,
  `ts_future_max_sec`, `groups`, `classify`, `commands.unknown`), журнал `command_unknown`, элемент `"group"` в конце
  `columns` у `device_command` и `command_refusal`, запятые перед добавленным. Иное — стоп, лиду.
- Файл `frontend/widgets/tabs/journals/tests/test_journal_panel.py`: в `make_journal` после копии секции —
  `cfg.pop("ts_past_max_sec", None)` и `cfg.pop("ts_future_max_sec", None)` (тесты пишут постоянное `_TS`; окно `ts`
  держат тесты 1.5g). `test_device_command_section_columns_from_yaml`: заголовки += `"Группа"`, строка += `"devices"`.
  `test_refusal_section_columns_from_yaml`: заголовки += `"Группа"`, строка += `""`.
  `test_journal_sections_follow_stats`: названия += `"Неизвестные команды"` последним. Другие проверки не менять.
  Без этого после правок карточки 6 красных из 23.
- RED `test_journal_panel_hazards.py::test_unknown_commands_section_present`: названия дерева —
  `["Логи","Ошибки","Статистика","Команды приборов","Отказы команд","Неизвестные команды"]` (литерал).
- RED (новый) `test_journal_launch_config.py::test_system_yaml_journal_parses_clean` — журнал из секции `system.yaml`
  на хранилищах в памяти; `stats()`: `group_rule_bad`, `group_unknown_keys`, `passport_unknown_keys`,
  `passport_bad_values`, `command_route_bad` равны 0; `journals()["commands"]["unknown"] == "command_unknown"`; записи с
  `op` `config.reload`, `routing.refresh`, `journal.read`, `robot_point_list` читаются с группами `system.config`,
  `system.routing`, `system.journal`, `devices`.
- ACCEPTANCE живого запуска: у каждого процесса `documents.declared == true`,
  `documents.journal.undeclared_rejected == 0`, `documents.journal.group_rule_bad == 0` (без `declared` ноль ничего не
  значит). В отчёт — число строк `command_unknown` через 60 с по `op` и `process`; строки `introspect.capabilities` от
  пробы готовности ProcessManager известны и не дефект. Там же S1–S3 стенда 1.3g
  (`docs/reports/2026-11-30_journal-13g-stand.md`: вход и отправитель из окна — своему процессу, чужому через реле,
  ProcessManager) и сверка C-139; обязательный пункт перед слиянием ступени 2.
- `get_all_devices` — имя без обработчика из логов стенда: группу получает его строка в `command_unknown`.

## Карточка сервиса

Источник: поправки 46, 47, 55.

Лейбл `service_status_<имя>`: `<b>Статус:</b> <summary>`. Сбой пробы: `<b>Статус:</b> статус недоступен (<Класс>)`.
Без `status_probe` в `meta` — `<b>Статус:</b> <lifecycle>`, как сегодня.
- Карточка: `resolve()` вернул `None` — как сегодня (lifecycle).
- `test_card_writing_after_stop_click`: журнал сшивается ПОСЛЕ построения карточки и ДО клика — проверяется повторная проба.
- Ветка «статус недоступен (<Класс>)» проверяется внутри `test_card_shows_summary_not_lifecycle` (второй случай).
- Карточка: сбой `resolve()` — как `None` (lifecycle), WARNING с именем класса; текст пробы экранируется (`html.escape`).

## Карточка и статус: среда тестов

Источник: поправки 46, 47.

- До и после теста — `Services.journal.wiring.reset_current_journal()`.
- Конфиг: `{"default_storage": "m", "storages": {"m": {"factory": "Services.journal.memory_storage:make"}},
  "journals": {"a": {"delivery": "sync"}, "b": {"enabled": False}}}`; `make_journal_sink(config)`, затем `bind_process("p1")`.
- `test_status_writing`: `record("a", "e")`, `record("b", "e")`, `record("zzz", "e")` → `journals == 2`, `written == 2`,
  `lost == 0`; `boot` и `config_rev` равны значениям `journal.stats()`.
- `test_status_closed`: те же записи, `journal.close()` → строка «закрыт», `written == 2`.
- Класс сервиса берётся только сканером, прямого `import Services.journal.service` нет. Помощник зовётся из тела теста
  (не фикстура: до реализации нужен FAIL, а не ERROR): `old = ServiceRegistry().get("journal")`; `unregister("journal")`;
  `result = discover(Path(__file__).resolve().parents[1])`; ждать `result.failed == []` и
  `result.loaded == ["service.py"]`; взять `entry.cls`; в `finally` — `unregister("journal")` и вернуть `old`.
  `clear()` не звать.
- `test_registered_by_scanner`: ещё `entry.cls.__name__ == "JournalService"` (`is` нельзя: модуль динамический),
  `entry.meta == {"status_probe": "Services.journal.wiring:status_report"}`.
- Тест карточки запись `journal` в реестре не трогает: регистрирует свою под именем `journal_card_probe` с тем же `meta`
  (после — снимает), берёт настоящие `ServiceManagerFromRegistry`, `ServicesPresenter`, `_ServiceSection`, `qtbot`.
  - `test_card_shows_summary_not_lifecycle`: журнал не сшит, lifecycle `READY` → в лейбле «не пишет: журнал процесса не
    сшит», слова `ready` нет.
  - `test_card_writing_after_stop_click`: журнал сшит, `widget()`, `_on_start_click()`, `_on_stop_click()` → lifecycle
    `stopped`, в лейбле «пишет: процесс «p1»».
  - `test_card_refreshes_on_activated`: `widget()` до сшивки, затем сшить, `on_activated()` → «пишет: процесс «p1»».
