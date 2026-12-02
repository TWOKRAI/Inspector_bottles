# 1.5a — защищённые журналы: реализация (teamlead, 2026-12-02)

Дерево `.claude/worktrees/journal-t15a`, ветка `feat/journal-protection`, HEAD `6bff71b7c` (слепые тесты). Изменения не
закоммичены: коммитит лид. Карточка — `plans/2026-11-27_journal-unified-service/tasks/1.5a.md`, правила и литералы —
`contract/protection.md`.

## Что сделано по файлам

| Файл | Изменение |
|---|---|
| `Services/journal/policy.py` | `resolve_journal_config`: сверка рецепта после перевода старой формы. Ключи «только L1» (9). Не-dict `config` при dict в L1. При защищённом в L1: `documents`, `factory`, `journals`, паспорт, поля пола (`lower`/`unprotect`/`disable`/`invalid`), `storages.<s>`, `default_storage`, путь `commands` (`default`, затем `unknown`, `routes.<c>`; решение Б). `config` += `protected_floor`, `commands_floor`, `rejected_overrides`, `l1_fallback`. `publish_policy`: строка WARNING на каждую строку отказа. `_field`: умолчание поля-списка через `get_default(call_default_factory=True)` (было `PydanticUndefined` — скрытый дефект, проявился на полях пола). |
| `Services/journal/interfaces.py` | `JournalPassport.queue` `le=2**63 - 1`, `retry` `le=10`. `JournalSinkConfig` += `allow_protected_lowering`, `protected_floor`, `commands_floor`, `rejected_overrides`. `STATS_KEYS` += `policy_rejected`, `rejected_overrides`. Докстринги `reconfigure` (заглушка до 1.5d), `journals` (`ignored`), `command_observer` (порядок маршрута защищённого прибора). |
| `Services/journal/wiring.py` | `make_journal_sink`: ревизия по полному dict, снятие `l1_fallback`, откат к L1 (строка `""/build`, одна WARNING с именем класса), исключение сборки L1 — наружу. `_build_sink`: отказ `Journal(...)` закрывает открытые хранилища. Передача четырёх новых полей; не-dict пол — пусто и строка лога. |
| `Services/journal/journal.py` | Сверка паспорта имени из `protected_floor` с полом при сборке (слой `process`); имя пола без паспорта — паспорт из пола и одна строка. `stats()`: `policy_rejected`, `rejected_overrides` (копия). Набор непрочитанных маршрутов под `_stats_lock`, WARNING раз на команду, `journals()["commands"]["ignored"]`. |
| `Services/journal/command_events.py` | `_protected_target`: цель без маршрута — `str` из пола → `commands_floor[c]` (строка / `""`, `False` — «не писать» / иначе сама цель); `routes[c]` не читается. Проверка `isinstance(цель, str)` до `in`. |
| 2 снимка сборки | Пересобраны `UPDATE_BUILD_SNAPSHOTS=1`. Diff: 0 удалённых строк, добавлен только ключ `protected_floor` (20 блоков); `commands_floor`, `l1_fallback`, `rejected_overrides` — 0 вхождений. |
| 4 прежних теста | `test_retention_policy.py`, `test_policy_hazards.py`, `test_journal_launch_config.py`, `..._hazards.py`: `config` сравнивается без ключа `l1_fallback` (помощник `_no_fallback` / выражение в `assert`). |
| `test_journal_hazards.py` | Литерал `top`: +`policy_rejected`, `rejected_overrides` (2 строки). |
| `tests/test_protected_policy_hazards.py` (новый) | 9 тестов автора: гонка набора `ignored` (8 потоков × 50), нехешируемый `tag`, `commands_floor: false`, откат с закрытием первой попытки, отказ обеих сборок, чистота разрешения и несвязанные списки пола, негодный пол, `unknown` после `default`, строки отказа не из входа. |
| `README.md`, `STATUS.md` пакета | Раздел «Защищённые журналы (1.5a)», строка в «Готово». |

`test_protected_policy.py` я не трогал. Его правил лид: помощник `_closes_before_second_open` (см. ниже).

## Прогоны (из корня дерева, `PYTHONPATH=<дерево>`, через `machine_gate.sh`)

Путь импорта: `multiprocess_framework.__file__` = `...\.claude\worktrees\journal-t15a\multiprocess_framework\__init__.py`.

| Набор | До правки прежних тестов | Итог |
|---|---|---|
| `test_protected_policy.py` + `test_protected_policy_hazards.py` | 9 passed, 1 failed (плечо 13в: неверный помощник теста) | **19 passed** |
| `Services/journal/tests` (medium) | 708 passed, 4 failed (3 ожидаемых + 13в) | **712 passed** (до нового файла автора; он — 9 passed отдельно) |
| `Services/documents/tests` (medium) | — | **267 passed** |
| `test_build_characterization.py` + `test_journal_launch_config*.py` | 43 passed, 11 failed (8 `l1_fallback` + 3 снимка) | **54 passed** |
| `ruff check` + `ruff format --check` (12 изменённых .py) | — | `All checks passed!`, `12 files already formatted` |
| `python -m scripts.atlas check` | — | `0 new blocking, 0 new warning, 0 new info` |

Красное, отданное лиду: плечо 13в, `_closes_before_second_open()`. Вход — две «счётные» хранилища, `Journal` бросает раз.
Наблюдение — `[open hot, open main, close hot, close main, open hot, open main]`: оба закрыты до второй сборки. Помощник
брал второе событие `open` за начало второй сборки (а это `main` первой) → `assert 0 == 2` при любой реализации. Лид
исправил помощник; после правки плечо зелёное, его поздние проверки (паспорт, строка отката, WARNING, нет `SECRET`) тоже.

## Инъекции (не запускал: классификатор запрещает патч-и-откат; предсказания — для лида)

| Гарантия | Файл: правка | Ожидаемый красный |
|---|---|---|
| «ниже» с `None = +∞` | `policy.py` `_keep`: `None` → `0` | `test_recipe_cannot_weaken_protected_passport` (2a) |
| Сверка с полом в журнале | `journal.py` `_resolve`: убрать вызов `_clamp_to_floor` | `test_journal_clamps_protected_passport_without_resolve` |
| Срок: только «ниже», не «≠» | `journal.py` `_clamp_to_floor`: срок по `have != want` | `test_raise_allowed_and_survives_journal_build` |
| Сверка после перевода старой формы | `policy.py`: `layer = recipe` (без `_recipe_layer`) | `test_recipe_cannot_replace_structure_or_move_storage` (5) |
| Цель без маршрута — не только `tag` | `command_events.py` `_protected_target`: `unrouted = tag` | `test_recipe_route_cannot_leave_protected_default` |
| Новая защищённая цель (Б) | `policy.py` `_guard_commands.check`: убрать ветку `after in protected` | `test_recipe_cannot_move_unknown_or_replace_commands` (е, ж, з) |
| `queue le` | `interfaces.py`: убрать `le=2**63 - 1` | `test_recipe_build_failure_falls_back_to_l1` (13д) |
| Закрытие первой попытки | `wiring.py` `_build_sink`: убрать `_close_all` в `except` | `test_recipe_build_failure_falls_back_to_l1` (13в), `test_rollback_closes_first_attempt_and_names_only_class`, `test_rollback_of_rollback_raises_and_closes_both_attempts` |
| Набор `ignored` пополняется | `journal.py` `_note_ignored_route`: тело → `return` | `test_recipe_route_cannot_leave_protected_tag` |
| Набор под замком | `journal.py` `_note_ignored_route`: проверка `first` вне `_stats_lock`, запись после неё | `test_ignored_route_warns_once_under_concurrent_refusals` (вероятностно) |
| `str` до `in` | `command_events.py`: убрать `isinstance(unrouted, str)` | `test_unhashable_tag_with_protected_floor_counts_bad_target` |
| `commands_floor: false` — «не писать» | `command_events.py`: ветку `floor is False` убрать | `test_commands_floor_false_means_do_not_write` |
| `unknown` после `default` | `policy.py` `_guard_commands`: `check` `unknown` раньше `default` | `test_unknown_checked_after_default_gives_one_row` |
| Негодный элемент пола — имя защищено | `journal.py`: пропускать не-dict элемент `protected_floor` | `test_junk_floor_does_not_break_factory` |
| Строки отказа — только от разрешения | `policy.py`: убрать `config.pop("rejected_overrides")` | `test_recipe_rows_and_same_factory_are_not_refusals` |

## What I left open / unreliable

- Инъекции не запускались (запрет). Зелёный без красного под инъекцией ничего не доказывает: матрица — за лидом.
- Тест гонки набора `ignored` вероятностный: красный под инъекцией «проверка вне замка» не гарантирован на каждом прогоне.
- Тест «списки пола не общие» слаб: несвязанность даёт и разбор pydantic (новый список), и `deepcopy` в `_restore`;
  убрать одно из двух — тест останется зелёным.
- Решения там, где контракт молчит (прошу подтвердить или вынести в `DECISIONS.md`; сам файл вне FILES):
  1. `rejected_overrides` из рецепта или из L1 молча выбрасывается (строки нет): это выход разрешения, не настройка.
  2. Буквальные `protected_floor`, `commands_floor`, `l1_fallback` в L1 не берутся: их всегда вычисляет разрешение.
  3. `commands_floor` кладётся только при защищённом журнале в L1 (без пола он не читается; снимки — без него).
  4. `l1_fallback` — только если L1 один разрешается в `SINK_FACTORY` с dict `config`.
  5. Журнал при сборке не пишет в лог строки отказа слоя `recipe` (их пишет `publish_policy` у запускателя);
     строки слоя `process` пишет.
  6. Строка отката пишется после удачной сборки из L1; если и она бросила — другая строка
     «…не удалась (X), из L1 тоже (Y)», затем исключение.
  7. Хранилище паспорта рецепта разрешается по именам `storages` слияния (рецепт может добавить хранилище);
     перевод защищённого в новое хранилище — `storage/invalid`.
  8. Негодное поле пола журнал не сверяет (строка лога «пол <имя>.<поле> негоден»).
- `sentrux check .` не запускал: межслойных импортов нет, новый импорт внутрипакетный (`policy` → `.journal`
  `_FLOOR_FIELDS`, `_NEVER_COLLAPSED`). qex и serena не использовал: они видят main, не дерево.
- Предупреждения git «LF will be replaced by CRLF» на изменённых файлах: diff показывает только смысловые строки.
- Полный прогон `Services/journal/tests` вместе с новым файлом одной командой не делал: 712 (без него) + 19 (оба файла
  защиты) — два прогона.

memory hits: `search.py protected journal floor recipe resolve --module services/journal` → 7 уроков журнала, по механизму
нет.

## Доработка по замечаниям лида (тот же день)

1. Константы `NEVER_COLLAPSED` и `FLOOR_FIELDS` — публичные, в `interfaces.py` рядом с `COLLAPSE_MAX_SERIES`.
   `journal.py` и `policy.py` берут их оттуда. `git grep -n "_NEVER_COLLAPSED\|_FLOOR_FIELDS\|from .journal import"`
   по `policy.py` и `journal.py` → 0 строк (exit 1). Новой связи `policy → journal` нет (прежняя `policy → wiring →
   journal` осталась, как была до 1.5a).
2. Слабый тест «списки пола не общие» заменён. Замер без правки файлов:
   - `JournalPassport.model_validate({...}).exclude_ops is not l` → `True`; `_field(...) is not l` → `True`;
     `JournalPassport(exclude_ops=l)...is not l` → `True` (разбор pydantic всегда даёт новый список);
   - `JournalSinkConfig(protected_floor=f).protected_floor['v']['exclude_ops'] is l` → `True` (пол — по ссылке);
   - `JournalPassport().model_copy(update={'exclude_ops': l}).exclude_ops is l` → `True` (`model_copy` не копирует).

   Вывод. В `resolve` список пола делает разбор pydantic (`_field`), с паспортом результата он не общий по построению:
   `list(...)` в `_floor_of` и `deepcopy` в `_restore` лишние — сняты. В журнале имени пола без паспорта список копирует
   разбор паспорта (`JournalPassport(**accepted)`) — `deepcopy` там снят. Нужна одна защита: `copy.deepcopy(want)` в
   `Journal._clamp_to_floor` (иначе `model_copy` кладёт в паспорт список пола вызывающего). Её держит новый тест
   `test_journal_passport_does_not_hold_caller_floor_list`: правка списка пола в конфиге вызывающего после сборки не
   меняет паспорт. Инъекция: `updates[key] = want` без копии → этот тест красный (по замеру выше: паспорт держит тот же
   список). Тест чистоты оставлен отдельно (`test_resolve_is_pure_with_refusals`) и защиту списков не заявляет.
3. Прогоны (через `machine_gate.sh`, `multiprocess_framework.__file__` — в дереве):

| Набор | Итог |
|---|---|
| `Services/journal/tests` целиком (medium, с новым файлом) | **722 passed**, 1 warning, 87.98 s |
| `test_build_characterization.py` + `test_journal_launch_config*.py` (light) | **54 passed** |
| `Services/documents/tests` (medium) | **267 passed**, 1 warning, 107.38 s |
| `ruff check` / `ruff format --check` изменённых .py | чисто |
| `sentrux check .` | 43 правила, 1 нарушение `no_god_files`: 4 файла вне диффа задачи (`Services/journal/tests/test_command_origin.py` 17, `Services/device_hub/drivers/robot_driver_v2/ops.py` 17, `Services/device_hub/tests/test_r2s1d_hazards.py` 17, `Services/device_hub/drivers/robot_driver_v2/driver.py` 16). `git status` по ним пуст — нарушение было до 1.5a; в `plans/queue/defects.md` этих имён нет (там закрытые C-107, C-109 о других файлах) |

### Решения там, где контракт молчит (для `decisions.md` лида)

1. `rejected_overrides` из рецепта или из L1 молча выбрасывается (строки нет): это выход разрешения, не настройка.
2. Буквальные `protected_floor`, `commands_floor`, `l1_fallback` в L1 не берутся: их всегда вычисляет разрешение.
3. `commands_floor` кладётся только при защищённом журнале в L1 (без пола он не читается; снимки — без него).
4. `l1_fallback` — только если L1 один разрешается в `SINK_FACTORY` с dict `config`.
5. Журнал при сборке не пишет в лог строки отказа слоя `recipe` (их пишет `publish_policy` у запускателя);
   строки слоя `process` пишет.
6. Строка отката пишется после удачной сборки из L1; если и она бросила — другая строка
   «…не удалась (X), из L1 тоже (Y)», затем исключение.
7. Хранилище паспорта рецепта разрешается по именам `storages` слияния (рецепт может добавить хранилище);
   перевод защищённого в новое хранилище — `storage/invalid`.
8. Негодное поле пола журнал не сверяет (строка лога «пол <имя>.<поле> негоден»).
