# 1.5m-fix, часть A — отчёт исполнителя (teamlead)

Дерево `.claude/worktrees/kimi-journal`, ветка `feat/kimi-journal`, база `11d64bb68`. Коммит — см. раздел «Коммит».
Задача: `plans/2026-11-27_journal-unified-service/tasks/1.5m-fix.md`, DESIGN п.1–9, приёмка A1–A21.

## Что сделано

| п. DESIGN | Где | Что |
|---|---|---|
| 1 | `observability_wiring.py` | Константа `RESOLVE_LAYERS_ATTR = "resolve_layers"`; атрибут спрашивается только у фабрики L1. |
| 2 | `observability_wiring.effective_documents(layers, overlay_name="recipe")` | Снимок `app`/`recipe`/`session` под `layers.lock`; нет `documents` в L2 и L3, L1 без секции/фабрики, фабрика без атрибута → `layers.resolve().get("documents")`; иначе `resolve_layers(копия L1, L2 ⊕ L3 через layer_merge, имя)`; импорт фабрики L1, исключение политики, не-dict → `(секция L1, "<Класс>")`. Не бросает, не пишет в лог. |
| 3 | `documents_overlay_name(svc, layers)` | `runtime` (в L3 есть ключ `documents`) → `companion` (`layers.recipe["documents"] != базе OVERRIDE_CONFIG_KEY`) → `recipe`. Одна функция для сборки и для `config.reload`. |
| 3, 4 | `documents_layer_refusals(svc, layers)`, `wire_document_sink` | Сборка приёмника берёт секцию отсюда; WARNING на каждую строку `rejected_overrides` с `layer == имя` (формат и обрезка 128 — прежние); при отказе политики — один WARNING с именем класса, без текста исключения и значений. `_remember_overlay_dropped` пишет класс или `None` на каждой сборке. Выключатель наблюдателей получает ту же секцию. |
| 4 | `document_plane_report` | `documents.overlay_dropped` — класс последней сборки; отказа не было — ключа нет. |
| 5 | `document_plane_report` (ключ `commands`), `observability_reload._rebuild_and_apply` | Имена защищённых журналов — из `effective_documents`. В `_rebuild_and_apply` нет `svc`, поэтому имя слоя по умолчанию `recipe`: на имена журналов оно не влияет. |
| 6 | `builtin_commands.py` (`config.reload`) | После веток switch и перечитки спутника и после сброса сессии — `documents_layer_refusals`; непустые строки → `documents_rejected`, отказ → `documents_overlay_dropped`. Приёмник не пересобирается. |
| 6а | `observability_companion.py` | Удалены `_JOURNAL_FACTORY`, `_JOURNAL_RESOLVER`, `_resolve_journal_companion`; `compose_recipe_layer` отдаёт слой как есть. |
| 7 | `Services/journal/wiring.py` | `_resolve_layers` = `resolve_journal_config(app, overlay)`; строки L1 первыми (копии), новые — с `layer = overlay_name`, полные дубли не повторяются; нет строк — нет ключа. `make_journal_sink.resolve_layers = _resolve_layers`; импорт `policy` внутри функции. |
| 8 | `Services/journal/policy.py` | `is_journal_factory(path)`: не строка → `False`; `== SINK_FACTORY` → `True`; иначе `resolve_factory(path).resolve_layers is _resolve_layers`, любое `Exception` → `False`. Заменены все шесть сравнений с `SINK_FACTORY` (`l1_sink`, фабрика результата, `l1_fallback`, `widen_policy` ×2, `publish_policy`). Сравнение `over["factory"] != base.get("factory")` осталось строковым. |
| 9 | ADR-PM-071, README, контракт | ADR в `process_module/DECISIONS.md`; `python -m scripts.sync` — exit 0, `multiprocess_framework/DECISIONS.md` не изменился (в нём нет и ADR-PM-066…070: глобальный файл не индекс этих ADR). README журнала — где защита, значения `layer`, обёртка без атрибута не защищена. Контракт — см. «Отклонения». |

## Отклонения от DESIGN и брифа

1. **Путь контракта.** FILES п.6 называет `Services/journal/contract/protection.md`; такого файла нет
   (`git ls-files | grep -F protection.md` → `plans/2026-11-27_journal-unified-service/contract/protection.md`). README
   журнала ссылается на файл плана. Правка внесена в него: новый подраздел «Где применяется защита (задача 1.5m-fix)».
   Если контракт правится только через amend лида — откатить этот файл из коммита, текст есть в ADR-PM-071 и README.
2. **Место вызова п.6.** «После `replace_layer`» — вызов стоит после обеих веток L2 и после сброса/снятия ключей сессии
   (тот же блок команды), один на команду. Причина: `config.reload` с перечиткой и очисткой сессии иначе назвал бы
   строки `runtime`, а следующая сборка — `companion`; и при switch + перечитке строки звучали бы дважды.
3. **`Co-Authored-By`.** Бриф велит `Claude Sonnet 5.5`; коммит пишет модель Opus 5.5, в трейлере — `Claude Opus 5.5`
   (по атрибуции среды). Если нужен литерал брифа — `git commit --amend` лида.

## Изменённые прежние утверждения (TRAPS)

Файл `multiprocess_framework/modules/process_module/tests/test_journal_companion_protection.py` переписан на фальшивой
фабрике; сценарии с настоящим журналом перенесены в `Services/journal/tests/test_companion_protection.py`. Изменены
ровно эти утверждения:

| Тест (прежняя строка) | Было | Стало |
|---|---|---|
| `test_boot_companion_cannot_disable_protected_journal` (`:148`) | `resolve()["documents"]["factory"] == JOURNAL_FACTORY` | `== ""` (сырая доля спутника) |
| он же (`:149`), `test_companion_cannot_replace_protected_storage` (`:162`), `…_default_storage` (`:175`), `…_protected_floor` (`:190`) | строка `layer: "recipe"` | `layer: "companion"` |
| `test_companion_reload_uses_the_same_protection` (`:212-215`) | L2 `documents.factory == JOURNAL_FACTORY`, в L2 `config.rejected_overrides == [строка]`, `resolve()` — `JOURNAL_FACTORY` | L2 `documents == {"factory": ""}`; `answer["documents_rejected"] == [строка companion]`; `resolve()["documents"]["factory"] == ""` |
| `test_companion_cannot_replace_protected_floor` | `secret not in caplog.text` | то же плюс `secret` нет в `svc.warnings` (добавлено, не ослаблено) |

Прочие утверждения перенесены дословно (`test_new_storage…`, четыре теста `observe`).

## Тесты автора (hazard — то, что приёмка не ловит)

Фреймворк, `test_journal_companion_protection.py` (фальшивая фабрика, без `Services`):
- `test_rewire_on_same_svc_resets_overlay_dropped` — повторная сборка на том же `svc` снимает `overlay_dropped`.
- `test_effective_documents_itself_says_nothing` — ни голоса процесса, ни записей `logging` ≥ WARNING при отказе политики.
- `test_resolver_gets_copies_and_l1_layer_survives_its_mutation` — политика портит свой вход и бросает; приёмник и `layers.app` чистые.
- `test_failure_warning_has_class_name_and_no_exception_text`.
- `test_overlay_name_rule` (5 случаев), `test_compose_recipe_layer_returns_documents_as_written` (6а).
- `test_companion_reload_reports_rejected_rows_and_keeps_sink` (приёмник тот же, фабрика не звана повторно),
  `test_reload_reports_overlay_dropped_class`, `test_reload_without_refusals_has_no_documents_keys`,
  `test_switch_reports_rejected_rows_of_new_recipe` (ветка switch, имя `recipe`).
- `test_observe_false_names_protected_journals_from_effective_section`, `test_reload_observe_line_reads_effective_section` —
  L2 обнуляет `protected_floor` в сыром `resolve()`, а имена журналов всё равно из секции политики (п.5).

Журнал, `test_companion_protection.py`:
- `test_resolve_layers_does_not_change_inputs` (и результат не делит строк с входом),
  `test_resolve_layers_keeps_l1_rows_first_and_does_not_repeat_full_duplicates`,
  `test_resolve_layers_without_refusals_has_no_rows_key`, `test_factory_attribute_is_the_policy_function`,
  `test_is_journal_factory_never_raises` (6 входов), `test_wrapper_that_drops_attribute_is_not_protected`.

## Прогоны

Все — `PYTHONUTF8=1`, `PYTHONPATH=<корень дерева>`, python `D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe`,
через `bash D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh <класс> claude-journal <python> -m pytest -q --tb=short -p no:cacheprovider <путь>`.

Путь импорта (cwd = корень дерева):
```
python -c "import multiprocess_framework as m, Services.journal as s; print(m.__file__); print(s.__file__)"
D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\kimi-journal\multiprocess_framework\__init__.py
D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\kimi-journal\Services\journal\__init__.py
```

| Набор | Класс | Итог |
|---|---|---|
| слепые: `Services/journal/tests/test_companion_protection_blind.py` + `process_module/tests/test_layer_policy_blind.py` | light | 37 passed |
| свои: `Services/journal/tests/test_companion_protection.py` + `process_module/tests/test_journal_companion_protection.py` | light | 22 + 17 = 39 passed (первый прогон: 1 failed — мой hazard-тест писал спутник `documents: {}`, вход исправлен) |
| `process_module/tests` (cwd `multiprocess_framework/modules`) | medium | 3 failed, 4149 passed, 1 xfailed за 383,97 с. Два красных — `test_command_report_blind.py::test_b1…`, `::test_b2…` (часть B, по брифу не мои). Третий — `test_pacing_hazards.py::test_idle_cycle_duration_measured_with_fine_clock`: выборка `[…, 0.0, 0.0, 0.0, 0.01, 13.21, …]` вне 10±4 мс под нагрузкой; файл отдельно (light) — 5 passed. Темп цикла дифф не трогает. |
| `Services/journal/tests` | medium | 803 passed за 105,20 с (в том числе слепой файл A) |
| `process_manager_module/tests/test_pm_observability_routing.py` (cwd `multiprocess_framework/modules`) | light | 26 passed |
| `command_module/tests` (cwd `multiprocess_framework/modules`) | medium | 2 failed, 164 passed — оба `test_observers_enabled_blind.py::test_b3_…` (часть B) |
| `Plugins/io/robot_io/tests` | medium | 1 failed, 54 passed — `test_publish_order_blind.py::test_b4_…` (часть B) |
| `multiprocess_prototype/backend/tests` | medium | 472 passed за 60,37 с |

Красных вне части B и вне таймингового `test_pacing_hazards` нет.

`ruff check -q` и `ruff format --check` по 8 изменённым `.py` — exit 0, «8 files already formatted».

`sentrux check .` — exit 1, одно правило: `no_god_files`, 4 файла (`Services/device_hub/tests/test_r2s1d_hazards.py`,
`Services/device_hub/drivers/robot_driver_v2/ops.py`, `Services/journal/tests/test_command_origin.py`,
`Services/device_hub/drivers/robot_driver_v2/driver.py`). Ни один не в диффе; новых нарушений против диффа нет.

`python scripts/validate.py` (cwd корень дерева) — exit 0, «Ошибок нет! Предупреждений нет!».

Набор тяжелее medium не запускался: весь `multiprocess_prototype/backend/tests` и `Services/journal/tests` идут как
medium по одному каталогу; два каталога в одной команде гейт переводит в heavy (`reclassified medium -> heavy
(pytest_multi_dir)`, exit 75 «NO WINDOW») — поэтому каждый каталог отдельной командой.

## Кандидаты инъекций (прогон не делался — предсказания пишет лид)

| Свойство | Сломать | Ждём красным |
|---|---|---|
| Другое имя и обёртка защищены (A1, A3, A16) | `policy.is_journal_factory`: вернуть `path == SINK_FACTORY` | A1 short, A3 wraps, A16 short/wraps, A15 short, A21 short |
| Политика только у фабрики L1 (A12, A13) | `effective_documents`: брать `factory_path` из `plain` вместо `app_section` | A12, A13 |
| Fail closed при исключении (A10) | `except` вызова политики: `return plain, None` | A10 ×2, мои `test_reload_reports_overlay_dropped_class`, `test_rewire…` |
| Не-dict → `TypeError` (A11) | убрать `if not isinstance(result, dict)` | A11 ×2 |
| Импорт фабрики L1 → fail closed (A12) | `except` вокруг `resolve_factory`: `return plain, None` | A12 |
| Текст исключения не утекает (A10) | `failure = repr(exc)` | A10 (SECRET-EXC), мой `test_failure_warning…` |
| Имя слоя (A1, A19, A20, протокол) | в `documents_overlay_name` поменять порядок runtime/companion или `!=` на `==` | A19, A20, протокол `runtime`; A1/A2/A4/A5 |
| Голос один на строку (A4, A5, A18) | второй `_process_warn` в цикле строк | A4, A5, A18 |
| Строки L1 первыми (A4, A5) | `_resolve_layers`: `rows = []` вместо копий `kept` | A4, A5, мой `…keeps_l1_rows_first…` |
| Без полных дублей | убрать `if named not in rows` | мой `…does_not_repeat_full_duplicates` |
| Вход не меняется | `_resolve_layers`: дописывать в список `kept` | мой `test_resolve_layers_does_not_change_inputs` |
| Перечитка называет отказ (A18) | удалить блок `documents_layer_refusals` в `builtin_commands` | A18, мои 4 теста перечитки/switch |
| `overlay_dropped` по последней сборке | `_remember_overlay_dropped`: не писать `None` | мой `test_rewire_on_same_svc_resets_overlay_dropped` |
| `effective_documents` молчит | добавить `_unwired_log.warning` в `except` политики | мой `test_effective_documents_itself_says_nothing` |
| Политика получает копии | передать `app_section` без `deepcopy` | мой `test_resolver_gets_copies…` |
| п.5 отчёт плоскости | `document_plane_report`: `layers.resolve().get("documents")` | мой `test_observe_false_names_protected_journals_from_effective_section` |
| п.5 пересборка | `_rebuild_and_apply`: `resolved.get("documents")` | мой `test_reload_observe_line_reads_effective_section` |
| A17 | вернуть строку `"Services.journal…"` в код фреймворка | A17 |

## Что осталось открытым / ненадёжно

1. **Повторный голос строк L1** — закрыто вторым коммитом (раздел «Правка по решению лида»). Сравнение «новая строка» —
   по полному равенству `dict`; строка L1, отличная от новой хоть одним полем, звучит как новая. На стенде не проверено.
2. **Путь контракта** — лид оставил правку в `plans/…/contract/protection.md`; путь в FILES файла задачи поправлен.
3. **Цена `is_journal_factory`.** Для строки, не равной `SINK_FACTORY`, каждый вызов делает `importlib.import_module`
   (кэш `sys.modules`); `resolve_journal_config` зовёт её до трёх раз. Не измерено; на горячем пути её нет.
4. **`document_plane_report` с `observe=false`** теперь зовёт политику фабрики L1 на каждом `introspect`. Политика журнала
   чистая и без файлов (`resolve_journal_config`), но пишет `_log.warning` на браке секции — такой отчёт может дать
   строку лога Services. Часть B переписывает условие этого ключа (п.11); вызов `effective_documents` там остаётся.
5. **Счётчик проверки «обёртка без атрибута не защищена»** — мой тест проверяет только, что у такой обёртки нет атрибута,
   а не всю сборку приёмника с ней (это делает A16 `bare_wrapper` для `is_journal_factory`).
6. **qex / serena / codegraph не использовались:** правка — по прочитанным файлам и `Grep` в дереве; вызывающие
   `compose_recipe_layer` и `_resolve_journal_companion` найдены `Grep` (`builtin_commands.py:2468,2507`; других нет).
   Индексы qex/graphify описывают main, не эту ветку.
7. Память проекта запрошена ПОСЛЕ правок кода, не до первой (нарушение §8): `memory hits: python scripts/memory/search.py
   companion layer policy documents sink -> feedback_commit_trailers_single_line.md (трейлеры в одну строку — учтено),
   feedback_base_outlives_the_layer.md (к этим тестам не относится), feedback_framework_tests_cannot_import_prototype.md
   (тест фреймворка не импортирует ни прототип, ни Services — учтено)`.

## Коммит

Один коммит `fix(journal): политика слоёв documents — в точке сборки приёмника, у фабрики L1` поверх `11d64bb68`;
отчёт входит в него. SHA — `git log -1 --format=%h -- docs/reports/kimi-2026-12-04/journal/claude_1.5m-fix_A.md`.
Пути — 12 явных (`git show --stat HEAD`); `git add -A` не использовался; push нет.

## Правка по решению лида (2026-12-05, второй коммит)

Решения лида: (1) голос сборки и `documents_rejected` перечитки/switch — только НОВЫЕ строки этого `overlay_name`, то есть
без полного двойника в `app["config"]["rejected_overrides"]` секции L1; `stats()["rejected_overrides"]` несёт все строки;
(2) правка контракта в `plans/…/contract/protection.md` остаётся, путь в FILES исправлен; (3) трейлер с фактической
моделью остаётся.

Что изменено:
- `observability_wiring.py`: `_overlay_rows` заменён на `_rejected_rows`; новый `_l1_rejected_rows(layers)` (строки секции
  `documents` слоя L1 под `layers.lock`, не бросает); `documents_layer_refusals` отбрасывает строки, равные строке L1.
- `Services/journal/tests/test_companion_protection.py`: hazard `test_l1_rows_are_not_voiced_again_only_new_row_is` — L1
  несёт строку `recipe/default_storage`, база рецепта — `documents.factory: ""` → ровно один WARNING `отказ слоя recipe`
  (про `factory`), в `stats()` обе строки; `test_reload_returns_only_rows_new_against_l1` — строка, равная строке L1, при
  сборке не звучит, а `documents_rejected` перечитки несёт только две строки `companion`.
- Файл задачи: п.4 и п.6 — «новую строку», путь контракта в FILES и в п.9. ADR-PM-071: п.4 решения и абзац «Открыто»
  заменён абзацем «Строки L1 не звучат повторно».

Кандидат инъекции: в `documents_layer_refusals` убрать `and row not in known` → красный
`test_l1_rows_are_not_voiced_again_only_new_row_is` (два WARNING) и `test_reload_returns_only_rows_new_against_l1`
(голос при сборке).

Прогоны второго коммита (гейт `light`, сессия `claude-journal`, cwd = корень дерева):
- два слепых файла части A + два своих файла: `78 passed` (37 слепых + 41 своих).
- `ruff check -q` и `ruff format --check` по `observability_wiring.py`, `test_companion_protection.py` — exit 0, «2 files already formatted».
- `python scripts/validate.py` — exit 0, «Ошибок нет! Предупреждений нет!»; `python -m scripts.sync` — exit 0, без изменений.
