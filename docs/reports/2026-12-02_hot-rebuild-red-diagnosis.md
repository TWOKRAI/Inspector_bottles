# Красный К5 «горячая пересборка совпадает с IPC-швом»: диагноз и правка

Дата: 2026-12-02. Роль: debugger. Ветка: `feat/journal-unified-service`, HEAD до правки `988ef1dc7`.
Задача плана: 1.5a (`plans/2026-11-27_journal-unified-service/plan.md`).

## Вердикт

Продукт прав, тест устарел. Правка — только в тесте, 14 строк добавлено, 1 изменена, один файл.

## Воспроизведение

Команда (из дерева ветки, `PYTHONPATH` = корень дерева, python из `.venv` main):

    pytest multiprocess_prototype/backend/tests/test_hot_rebuild_provenance_acceptance.py -q --tb=short -p no:cacheprovider

Импорт: `multiprocess_framework.__file__` = `...\.claude\worktrees\journal\multiprocess_framework\__init__.py`.

| Дерево / коммит | Результат |
|---|---|
| ветка, `988ef1dc7` | `1 failed, 4 passed` (К5) |
| main, `b675b67a0` (замер лида) | `5 passed` |
| отдельное временное дерево, `6bff71b7c` (родитель 1.5a) | `5 passed` |
| то же дерево, `a3d318e0a` (1.5a) | `1 failed, 4 passed` (К5) |

Временное дерево снято (`git worktree remove`, `git worktree list` без него).

## Чем отличаются две стороны

Поэлементный обход обоих словарей (`hot_config["observability"]` и `sys_config_for_orchestrator(sys_config)["observability"]`):
верхних ключей по 12 с обеих сторон. Различие одно:

    ONLY-HOT  documents.config.protected_floor =
      audit          {retention_sec: 31536000.0,  cap_rows: None,   storage: "main", delivery: "sync",   queue: 1024, ...}
      auth_audit     {retention_sec: 31536000.0,  cap_rows: None,   storage: "main", delivery: "sync",   queue: 1024, ...}
      device_command {retention_sec: 7776000.0,   cap_rows: 500000, storage: "hot",  delivery: "queued", queue: 4096,
                      collapse_events: ["refuse"], exclude_ops: ["get_telemetry", "jog_hold"], ...}
      verdict        {retention_sec: 315360000.0, cap_rows: None,   storage: "main", delivery: "sync",   queue: 1024, ...}

Ключей `commands_floor`, `l1_fallback`, `rejected_overrides` на горячей стороне нет (L1 без `commands.routes`, рецепт без
секции `documents`, отказов нет).

## Причина

Коммит `a3d318e0a` («feat(journal): 1.5a — защищённые журналы нельзя ослабить рецептом»,
`git log -S protected_floor main..HEAD -- Services/journal/policy.py` называет только его).
`resolve_journal_config` теперь кладёт в `documents.config` производный `protected_floor`: пол каждого журнала с
`protected: true` в L1. Горячая дорога зовёт эту функцию в `orchestrator_hooks._build_proc_dicts` через
`resolve_recipe_journal`; дамп шва `sys_config_for_orchestrator` — сырой L1, производного ключа в нём нет.
`orchestrator_hooks.py`, `launch.py`, `system.yaml` и сам тест на ветке и на main побайтно равны (`git diff main..HEAD`
по ним пуст): регрессию внесла только логика журнала.

## Почему продукт прав (доказательства)

1. Контракт. `Services/journal/README.md` («Защищённые журналы (1.5a)») и `DECISIONS.md`, решение 2: пол кладёт само
   разрешение, литерал из L1 не берётся. Сток читает его в `wiring.py:137`, журнал сверяет паспорт с полом (`journal.py:477`).
2. Единая функция. `hot.documents == resolve_recipe_journal(L1.documents, None)[0]` → `True` (та же функция, что зовёт
   `launch.py:738` на старте). Горячая и загрузочная дороги дают один `documents`.
3. Загрузочная дорога тоже несёт ключ. Снимки `hikvision_letter_robot.build.json` (+660/-0) и `phone_sketch.build.json`
   (+440/-0) в `a3d318e0a` — только добавления, все с `protected_floor`. Автор 1.5a обновил их и два файла тестов
   `test_journal_launch_config*.py` (снимал `l1_fallback`); К5 пропустил: прогнал «Services/journal 722, Services/documents 267,
   сборка/launch-config 54», каталог `multiprocess_prototype/backend/tests` целиком не гонял.
4. Значения пола — литералы L1. Имена защищённых из сырого `system.yaml` (чтение файла): `audit, auth_audit, device_command,
   verdict` — совпали с именами в `protected_floor`. Срок/потолок/хранилище/доставка/очередь совпали построчно
   (`device_command`: 7776000 / 500000 / hot / queued / 4096). `queue: 1024` у `audit`, `auth_audit`, `verdict` — умолчание стока,
   в yaml не задано.
5. Остаток секции равен дампу шва: `hot минус protected_floor == seam` → `True`, ключей верхнего уровня 12.

## Правка

Файл: `multiprocess_prototype/backend/tests/test_hot_rebuild_provenance_acceptance.py`, К5.
`protected_floor` снимается с копии горячей секции; остаток сверяется с дампом шва как прежде; имена пола сверяются с
литералом `["audit", "auth_audit", "device_command", "verdict"]`. Проверка «ровно 12 ключей» осталась без изменений
(число верхних ключей не менялось: 12). Докстринг К5 дополнен одним абзацем.

Правка не ослабляет К5: прежнее равенство работает на всём, кроме одного ключа, а этот ключ теперь проверяется отдельно.

Break-injection (временная подмена `Services.journal.policy.resolve_journal_config` плагином pytest, в дерево не записана):

| Подмена | Результат К5 |
|---|---|
| нет | 5 passed |
| `protected_floor` убран из результата | красный: `protected_floor горячей дороги назвал []` |
| в `documents.config` добавлен лишний ключ | красный: секция не совпала с дампом шва |
| из `protected_floor` убран `verdict` | красный: назвал `['audit', 'auth_audit', 'device_command']` |

## Числа после правки

- файл К5: `5 passed`;
- `multiprocess_prototype/backend/tests` целиком (medium, через гейт): до правки `1 failed, 462 passed`, после `463 passed`;
- `ruff check` и `ruff format --check` по файлу: чисто.

## Что осталось открытым / ненадёжным

- Загрузочная сторона К4/К5 в этом файле — реконструкция куска `SystemBuilder.build()` без `resolve_recipe_journal`
  (файл написан до 1.5c). К4 сравнивает только провенанс (слои ключей), а `documents` на загрузочной дороге этот тест не
  сверяет. Паритет `documents` старт ↔ смена держат снимки характеризации и `test_journal_launch_config*`, не этот файл.
- К5 теперь знает про один производный ключ. Следующий производный ключ в `documents.config` (например, новый ключ разрешения)
  снова покрасит К5 — это та же проверка, она работает как задумано, но правка будет такой же.
- Я не проверял живой стенд: диагноз и правка — на уровне собранных `proc_dict`.
- Целиком корневой набор тестов и `Services/journal`, `Services/documents` после правки не гонялись (правка — только тест).
- Память: класс дефекта («производный ключ в секции, уезжающей детям, красит тесты равенства с швом вне радиуса Services»)
  совпадает с `feedback_merge_radius_skips_live_and_contract_tests.md`; текст обновлённого урока — в ответе лиду.
