# 1.5a — предсказания красного под инъекциями (фаза 1, до прогона)

Дерево `.claude/worktrees/journal-t15a`, ветка `feat/journal-protection`, код на HEAD `a3d318e0a`. Автор — исполнитель
фазы 1 (developer). Файл пишется ДО любого прогона; лид фиксирует его коммитом, затем фаза 2 (изолированный
detached-worktree, разрешение владельца 12-02).

Источник: `docs/reports/2026-12-02_journal-15a-implementation.md`, раздел «Инъекции» (15 строк) и пункт 2 раздела
«Доработка по замечаниям лида» (16-я инъекция, `copy.deepcopy(want)`). Ожидаемые красные скопированы из таблицы
исполнителя 1.5a; имена тестов не менялись и не добавлялись. Старый и новый текст правок снят с кода на HEAD
`a3d318e0a` (в отчёте-источнике указан HEAD `6bff71b7c`: код с тех пор закоммичен лидом, правка 16 уже в коде).

Ничего не прогнано: ни тесты, ни патчи. Каждое «красный» ниже — предсказание, не наблюдение.

## Baseline

| Что | Предсказание | Статус |
|---|---|---|
| Файлы предсказанного красного | `Services/journal/tests/test_protected_policy.py` (10 тестов: `grep -c "^def test_"` = 10) и `Services/journal/tests/test_protected_policy_hazards.py` (10 тестов, `grep -c` = 10); `parametrize` / `params=` в обоих файлах — 0 вхождений | |
| Собрано в сумме | 20 тестов (по `grep`, не по `pytest --collect-only`) | не прогнано, фаза 2 |
| Состояние на HEAD `a3d318e0a` | все 20 зелёные (источник: 19 passed до 10-го теста автора; `Services/journal/tests` целиком — 722 passed) | не прогнано, фаза 2 |
| Побочное | число 20 — по `grep`; фаза 2 обязана сверить его с `pytest --collect-only -q` до первой инъекции | не прогнано, фаза 2 |

## Общее правило чтения таблицы

- «Ожидаемый красный» — только то, что назвал исполнитель 1.5a. Другие тесты, красные под той же правкой, источник не
  называет: их список — **не выведено из источника**; фаза 2 фиксирует их как наблюдение, не как промах предсказания.
- Тест вне списка, оказавшийся красным, — не отмена предсказания; тест из списка, оставшийся зелёным, — «инъекция
  выжила»: тест не держит гарантию (отчёт лиду, не правка теста исполнителем).
- Пути тестов — от корня дерева: `Services/journal/tests/<файл>::<тест>`. `P` = `Services/journal/tests/test_protected_policy.py`,
  `H` = `Services/journal/tests/test_protected_policy_hazards.py`.
- Номера строк — по HEAD `a3d318e0a`.

## Инъекции исполнителя 1.5a (A1-A16)

| # | Гарантия | Файл и якорь | Ожидаемый красный (литерально) | Примечание |
|---|---|---|---|---|
| A1 | «Ниже»: `None` = +∞ | `Services/journal/policy.py`, `_keep`, стр. 181 | `Services/journal/tests/test_protected_policy.py::test_recipe_cannot_weaken_protected_passport` (плечо 2a) | Есть вторая `_keep` в `journal.py:1847` (`return math.inf if value is None else value`): она НЕ правится, правка только в `policy.py`. Побочные красные — не выведено из источника |
| A2 | Сверка паспорта с полом при сборке журнала | `Services/journal/journal.py`, `_resolve`, стр. 510-511 | `Services/journal/tests/test_protected_policy.py::test_journal_clamps_protected_passport_without_resolve` | |
| A3 | Срок: сверка только «ниже», не «≠» | `Services/journal/journal.py`, `_clamp_to_floor`, стр. 564 | `Services/journal/tests/test_protected_policy.py::test_raise_allowed_and_survives_journal_build` | Правится ветка `retention_sec` / `cap_rows` (одна строка обслуживает оба поля) |
| A4 | Сверка рецепта после перевода старой формы | `Services/journal/policy.py`, `resolve_journal_config`, стр. 98 | `Services/journal/tests/test_protected_policy.py::test_recipe_cannot_replace_structure_or_move_storage` (плечо 5) | |
| A5 | Цель отказа без маршрута — не только `tag` (но и `default`) | `Services/journal/command_events.py`, `_protected_target`, стр. 178-179 | `Services/journal/tests/test_protected_policy.py::test_recipe_route_cannot_leave_protected_default` | Исполнитель записал правку как `unrouted = tag`; я выбрал минимальный вариант: только ветка `else`. Выбор варианта — мой, не из источника. Плечо 12в теста: отказ `z` без тега при `default: device_command`; ожидание `["z"]` в `device_command` (вывод из текста теста, не из отчёта) |
| A6 | Новая защищённая цель (решение Б) | `Services/journal/policy.py`, `_guard_commands.check`, стр. 272-273 | `Services/journal/tests/test_protected_policy.py::test_recipe_cannot_move_unknown_or_replace_commands` (плечи е, ж, з) | |
| A7 | Верхняя граница `queue` | `Services/journal/interfaces.py`, `JournalPassport.queue`, стр. 400 | `Services/journal/tests/test_protected_policy.py::test_recipe_build_failure_falls_back_to_l1` (плечо 13д) | |
| A8 | Закрытие хранилищ первой попытки, когда `Journal(...)` бросил | `Services/journal/wiring.py`, `_build_sink`, `except` после `Journal(...)`, стр. 173 | `Services/journal/tests/test_protected_policy.py::test_recipe_build_failure_falls_back_to_l1` (плечо 13в); `Services/journal/tests/test_protected_policy_hazards.py::test_rollback_closes_first_attempt_and_names_only_class`; `Services/journal/tests/test_protected_policy_hazards.py::test_rollback_of_rollback_raises_and_closes_both_attempts` | В `_build_sink` два вызова `_close_all`: стр. 158 (отказ открытия хранилища) и стр. 173 (отказ `Journal(...)`). Источник говорит «в `except`»; выбрана стр. 173 по отчёту («отказ `Journal(...)` закрывает открытые хранилища»). Стр. 158 не трогается: плечо 13б (close 1) красным не ожидается |
| A9 | Набор `ignored` пополняется | `Services/journal/journal.py`, `_note_ignored_route`, тело, стр. 748-752 | `Services/journal/tests/test_protected_policy.py::test_recipe_route_cannot_leave_protected_tag` | |
| A10 | Набор `ignored` под замком | `Services/journal/journal.py`, `_note_ignored_route`, стр. 748-750 | `Services/journal/tests/test_protected_policy_hazards.py::test_ignored_route_warns_once_under_concurrent_refusals` | **вероятностная**: красный под этой инъекцией источник не гарантирует на каждом прогоне (отчёт, раздел «What I left open»). Фаза 2 гонит тест несколько раз; одно зелёное не значит «выжила» |
| A11 | `str` проверяется до `in` | `Services/journal/command_events.py`, `_protected_target`, стр. 180 | `Services/journal/tests/test_protected_policy_hazards.py::test_unhashable_tag_with_protected_floor_counts_bad_target` | Ожидается `TypeError` на нехешируемом `tag` — вывод из докстринга функции, не из отчёта |
| A12 | `commands_floor: false` = «не писать» | `Services/journal/command_events.py`, `_protected_target`, стр. 185-186 | `Services/journal/tests/test_protected_policy_hazards.py::test_commands_floor_false_means_do_not_write` | |
| A13 | `unknown` проверяется после `default` | `Services/journal/policy.py`, `_guard_commands`, стр. 281-292 (два вызова `check`) | `Services/journal/tests/test_protected_policy_hazards.py::test_unknown_checked_after_default_gives_one_row` | Механизм (вывод мой, не из отчёта): `unknown` без своего значения берёт `commands.default` рецепта, пока `default` ещё не возвращён из L1, — вторая строка отказа, тест ждёт ровно одну |
| A14 | Негодный элемент пола — имя всё равно защищено | `Services/journal/journal.py`, `Journal.__init__`, `self._floor`, стр. 438-441 | `Services/journal/tests/test_protected_policy_hazards.py::test_junk_floor_does_not_break_factory` | |
| A15 | Строки отказа — только от разрешения, не из входа | `Services/journal/policy.py`, `resolve_journal_config`, стр. 103 | `Services/journal/tests/test_protected_policy_hazards.py::test_recipe_rows_and_same_factory_are_not_refusals` | |
| A16 | Паспорт не держит список пола вызывающего (`copy.deepcopy(want)`) | `Services/journal/journal.py`, `_clamp_to_floor`, стр. 571 | `Services/journal/tests/test_protected_policy_hazards.py::test_journal_passport_does_not_hold_caller_floor_list` | Источник: «Доработка», п. 2 (замер: `model_copy` не копирует, паспорт держит тот же список). Единственная защита; тест `test_resolve_is_pure_with_refusals` защиту списков не заявляет |

Строк: 16 (15 из таблицы «Инъекции» + A16 из «Доработки»).

## Точные правки (старый текст → новый текст)

Правки применяет фаза 2 по одной, в чистом detached-worktree, с откатом `git checkout -- <файл>` между инъекциями.
Старый текст ниже снят с HEAD `a3d318e0a` дословно (отступы сохранены).

### A1 — `Services/journal/policy.py:181`

Старый:
```
    return math.inf if value is None or not math.isfinite(value) else value
```
Новый:
```
    return 0 if value is None else (math.inf if not math.isfinite(value) else value)
```

### A2 — `Services/journal/journal.py:510-511`

Старый:
```
        if name in self._floor:
            passport = self._clamp_to_floor(name, passport, self._floor[name])
```
Новый: обе строки удалены.

### A3 — `Services/journal/journal.py:564`

Старый:
```
                if self._allow_lowering or not _keep(have) < _keep(want):
```
Новый:
```
                if self._allow_lowering or have == want:
```

### A4 — `Services/journal/policy.py:98`

Старый:
```
        over["config"] = layer = _recipe_layer(recipe, app if isinstance(app, dict) else {})
```
Новый:
```
        over["config"] = layer = recipe
```

### A5 — `Services/journal/command_events.py:178-179`

Старый:
```
    else:
        unrouted = routes.default
```
Новый:
```
    else:
        unrouted = tag
```

### A6 — `Services/journal/policy.py:272-273`

Старый:
```
        elif isinstance(after, str) and after in protected:
            rows.append(_row(after, field, "invalid"))  # новая защищённая цель (решение Б)
```
Новый: обе строки удалены (следом остаётся `else: return`).

### A7 — `Services/journal/interfaces.py:400`

Старый:
```
        int, Field(ge=1, le=2**63 - 1, strict=True), FieldMeta("Ёмкость очереди queued-журнала", apply="restart")
```
Новый:
```
        int, Field(ge=1, strict=True), FieldMeta("Ёмкость очереди queued-журнала", apply="restart")
```

### A8 — `Services/journal/wiring.py:173`

Старый (в `except Exception:` после `return Journal(...)`):
```
        _close_all(storages)  # журнала не будет: открытые хранилища закрываются (1.5a, проба r98 C)
```
Новый: строка удалена (в `except` остаётся `raise`). Вызов на стр. 158 не трогается.

### A9 — `Services/journal/journal.py:748-752`

Старый:
```
        with self._stats_lock:
            first = command not in self._ignored_routes
            self._ignored_routes[command] = target
        if first:
            _log.warning("маршрут отказов команды %r не читается: цель защищённая, пишется в %r", command, target)
```
Новый (докстринг остаётся):
```
        return
```

### A10 — `Services/journal/journal.py:748-750`

Старый:
```
        with self._stats_lock:
            first = command not in self._ignored_routes
            self._ignored_routes[command] = target
```
Новый:
```
        first = command not in self._ignored_routes
        with self._stats_lock:
            self._ignored_routes[command] = target
```

### A11 — `Services/journal/command_events.py:180`

Старый:
```
    if not (isinstance(unrouted, str) and unrouted in protected):
```
Новый:
```
    if unrouted not in protected:
```

### A12 — `Services/journal/command_events.py:185-186`

Старый:
```
    elif floor is False:
        effective = ""
```
Новый: обе строки удалены (`False` попадает в `else`: `effective = str.__str__(unrouted)`).

### A13 — `Services/journal/policy.py:281-292`

Старый (порядок: `default`, затем `unknown`):
```
    check(
        "commands.default",
        _command_target(app_commands.get("default")),
        _command_target(commands.get("default")),
        lambda: _restore(commands, app_commands, "default"),
    )
    check(  # unknown — после default: его цель без своего значения — default
        "commands.unknown",
        _command_target(app_commands.get("unknown")) or _command_target(app_commands.get("default")),
        _command_target(commands.get("unknown")) or _command_target(commands.get("default")),
        lambda: _restore(commands, app_commands, "unknown"),
    )
```
Новый: два вызова `check(...)` меняются местами — сначала блок `commands.unknown`, затем блок `commands.default`; тексты блоков прежние.

### A14 — `Services/journal/journal.py:438-441`

Старый:
```
        self._floor: dict[str, dict] = {
            str(name): dict(entry) if isinstance(entry, dict) else {}
            for name, entry in (floor.items() if isinstance(floor, dict) else ())
        }
```
Новый:
```
        self._floor: dict[str, dict] = {
            str(name): dict(entry)
            for name, entry in (floor.items() if isinstance(floor, dict) else ())
            if isinstance(entry, dict)
        }
```

### A15 — `Services/journal/policy.py:103`

Старый:
```
    config.pop("rejected_overrides", None)  # строки отказа кладёт только разрешение
```
Новый: строка удалена.

### A16 — `Services/journal/journal.py:571`

Старый:
```
            updates[key] = copy.deepcopy(want)  # model_copy не разбирает: без копии паспорт держал бы список пола
```
Новый:
```
            updates[key] = want
```

## Предложено лидом? НЕТ — предложено исполнителем фазы 1, лид подтвердит

Сверка: 10 тестов `Services/journal/tests/test_protected_policy.py` против таблицы исполнителя 1.5a. Закрыты инъекцией:
`test_recipe_cannot_weaken_protected_passport` (A1), `test_recipe_cannot_replace_structure_or_move_storage` (A4),
`test_raise_allowed_and_survives_journal_build` (A3), `test_recipe_route_cannot_leave_protected_tag` (A9),
`test_recipe_cannot_move_unknown_or_replace_commands` (A6), `test_recipe_route_cannot_leave_protected_default` (A5),
`test_journal_clamps_protected_passport_without_resolve` (A2), `test_recipe_build_failure_falls_back_to_l1` (A7, A8).
**Без инъекции остались два:** `test_rejected_value_never_printed` и `test_l1_only_keys_recipe_cannot_set`.
Решает лид; ожидания ниже — **не выведено из источника** (отчёт 1.5a этих инъекций не содержит), выведены из текста
теста.

| # | Гарантия | Файл и правка | Ожидаемый красный | Примечание |
|---|---|---|---|---|
| P1 | Значение отвергнутого поля не попадает в лог (литерал 8) | `Services/journal/policy.py`, `_guard_protected`, после стр. `kind = _refusal(key, given[name][key], floor[name], allow, app, config.get("storages"))` (стр. 203 при HEAD) добавить в тело `if kind is not None:` строку `_log.warning("отказ %s", given[name][key])` | `Services/journal/tests/test_protected_policy.py::test_rejected_value_never_printed` (плечо «8 значение не в логах resolve, publish_policy и сборки»: `assert secret not in caplog.text`; секрет лежит в `exclude_ops`) | не выведено из источника. Допущение: `FallbackLogger` пишет в стандартный `logging`, `caplog` его видит (тест рассчитывает на это сам) |
| P2 | Ключи «только L1» из рецепта не доходят до результата | `Services/journal/policy.py`, `_guard_l1_only`, стр. 176: удалить строку `            _restore(config, app, key)  # производные ключи в app уже сняты: кладёт их само разрешение` (строка отказа остаётся) | `Services/journal/tests/test_protected_policy.py::test_l1_only_keys_recipe_cannot_set` (плечо «9 девять ключей»: `assert key not in config` для 7 ключей, которых нет в L1; плечи «9 recipe allow_protected_lowering…» и «9 плечо В») | не выведено из источника. Ключи из `_DERIVED` (`protected_floor`, `l1_fallback`) разрешение кладёт потом само: они ожидаемо зелёные; красный даёт часть ключей, не все |
| P3 (необязательная) | Чистота разрешения: входы не меняются | `Services/journal/policy.py`, `_section`, стр. 359: `return copy.deepcopy(raw)` → `return dict(raw)` | `Services/journal/tests/test_protected_policy_hazards.py::test_resolve_is_pure_with_refusals` | не выведено из источника, и это не слепой тест (его писал автор). Уверенность низкая: отказы возвращают значения L1 на место (`_restore`), мутация входа может быть возвращена обратно; красный не гарантирован. Если зелёный — это «тест чистоты слаб при мелкой копии», не дефект кода |

Что ещё не закрыто инъекцией (для сведения лида, не предложение): у тестов `test_recipe_cannot_weaken_protected_passport`,
`test_recipe_cannot_replace_structure_or_move_storage`, `test_recipe_build_failure_falls_back_to_l1` и
`test_rejected_value_never_printed` несколько плеч, а инъекции A1, A4, A7, A8 бьют по одному плечу каждая: остальные
плечи остаются без собственной инъекции. Разбор плеч не делался.

## What I left open / unreliable

- Ничего не прогнано (фаза 1, запрет): число 20 в baseline — счёт `grep`, не `pytest --collect-only`; «все зелёные на
  HEAD» — перенос из отчёта 1.5a (722 passed по `Services/journal/tests`, 19 + 1 по файлам защиты), не мой замер.
- Ожидаемые красные A1-A16 — копия таблицы исполнителя 1.5a. Я их не перепроверял прогоном и сам вывел механизм
  только там, где это написано в примечании (A5, A11, A13). Побочные красные под каждой правкой — не выведено из
  источника.
- A8: источник не уточняет, какой из двух `_close_all` в `_build_sink` имеется в виду; выбран тот, что после
  `Journal(...)` (стр. 173). Если лид имел в виду стр. 158, ожидание «13в» не сходится с ним.
- A5: вариант правки выбран мной (меняется только `else`), источник давал лишь `unrouted = tag`. Другой вариант
  (заменить всю цепочку `if/elif/else`) убирает и ветку `unknown` и может дать больше красных тестов.
- A10: вероятностная; красный не гарантирован на каждом прогоне.
- A1: в `journal.py:1847` своя `_keep` с другой семантикой (нет проверки `isfinite`); инъекция её не трогает, значит
  сверка в журнале (A3) остаётся прежней — зависимость между A1 и тестами сверки журнала не выведена.
- P1-P3 — предложения без источника; P3 низкой уверенности. Номер строки в P1 (203) снят grep-ом: перед
  патчем сверить по `grep -n "kind = _refusal"`.
- Строки в правках A9, A10, A13 многострочные: при применении по тексту, а не по номеру, убедиться, что якорь
  уникален (`grep -n -F`) — `first = command not in` встречается и в других методах `journal.py`.

## Решения лида до прогона (2026-12-02)

- P1, P2, P3 подтверждены как инъекции матрицы. Ожидания — как в разделе предложений; для P3 «красный не обещан»: если
  зелёный, это находка «тест чистоты слаб при мелкой копии», а не ошибка кода.
- A17 (добавлена лидом): `Services/journal/wiring.py`, `_build_sink`, первый `_close_all(storages)` (стр. 158, отказ открытия
  хранилища) убрать. Ожидаем красным плечо 13б в `test_recipe_build_failure_falls_back_to_l1` (закрытий до второй сборки 0
  вместо 1). Других красных не ожидаем.
- A8 бьёт стр. 173 (отказ `Journal(...)`), A17 — стр. 158; два закрытия проверяются порознь.
- A5: берём минимальный вариант (одна ветка `else`), как предложено; замена всей цепочки — не берём.
- Фаза 2 сверяет число собранных тестов `pytest --collect-only` до первой инъекции; расхождение с 20 — остановка и отчёт.
- Побочные красные под любой инъекцией записываются как есть и не считаются ошибкой предсказания, если названные красные
  есть; не названный красный — находка.
