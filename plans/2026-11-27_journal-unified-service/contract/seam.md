# Шов фреймворка

Привязка журнала к процессу, `NullJournal`, отчёт плоскости, публикация политики при запуске и смене топологии. Подписка на отказы команд - `commands.md`, отчёт о несобранной плоскости - `diagnostics.md`.

## Текущий журнал процесса

Источник: основа.

- `current_journal()` до `bind_process` → `NullJournal`; второй `bind_process` (другого журнала) побеждает;
  `wiring.reset_current_journal()` — для тестов. `journal_of(services)`: атрибут `document_sink`; нет его или у объекта нет
  `record` и `read` → `NullJournal`.
> Спорное место: см. `questions.md`, В1.

## `NullJournal`

Источник: основа; поправки 14, 49.

- `NullJournal`: `append` → `False`, `record` → 0, `append_records` → 0 (`dropped`: +1 на `append` и `record`, +`len` на `append_records`); `read` → пустая страница с
  `error.code="not_wired"`; `capabilities`, `passport`, `stats` → `{}`; `purge_expired` → 0; `flush`, `close` → нули.
**`NullJournal`.** `journals()` → `{}`; `reconfigure(section)` → `{"applied": [], "needs_restart": [], "rejected": {},
"config_rev": ""}`; `command_observer(phase, ctx)` → `None`.
- `NullJournal.journals()` → `{}` и после добавления ключей каталога. Пробный разбор `NullJournal.classify` - `after-1.0.md`.

## Сшивка: `bind_process` и отчёт плоскости

Источник: поправка 8; поправка 13.

- `document_plane_report`: `stats` вызываем → в `try`; `dict` → `documents.journal = _boundary_safe(st)`; бросил →
  `{"error": repr(exc)}`; не dict → `{"error": "stats вернул <тип>"}`; нет `stats` → ключа `journal` нет.
- `bind_process` зовётся до `layers.audit.sink = append`; исключение → WARNING с `observability.documents.factory`,
  плоскость поднята, сток возвращён.
- Логи пакета — `FallbackLogger`, не голый `logging`.

## Публикация политики: библиотека

Источник: поправки 65, 72, 83.

- `publish_policy`: `published` — имена хранилищ, получивших политику, по алфавиту. Хранилище в памяти и с `retention=False`
  не входит ни в `published`, ни в `failed`. `bad_routes` — отсортированный список имён целей без повторов; `""` и `false` в
  маршруте («не писать») целью не считаются; объявленный `queued`-журнал с `enabled: false` — не плохая цель.
- `publish_policy`: не конечный `retention_sec` (`.inf`, `nan`) уходит в политику как `null` («без срока»). Иначе `set_policy`
  отвергает всю политику, остаётся прежняя, и уборка удаляет по ней то, что велено хранить.
- `publish_policy`: одна WARNING на строку `config.rejected_overrides` (имя журнала и поле, без значений).

## Приложение: сборка секции

Источник: поправка 65.

- `resolved == {}` → ключ `documents` в `obs_section` не добавляется (слой обязан уметь молчать).
- В рецепте при короткой форме и `defaults` вместе сильнее `defaults`.
- Смена топологии (`_build_proc_dicts`): на каждый вызов `resolved = resolve_journal_config(obs_section.get("documents"),
  <documents из topology["observability"] тем же правилом, что при старте>)`; `documents` вынимается из копии
  `topology["observability"]` (короткая форма, `defaults`, каждый `processes[*]`) до `BlueprintAssembler`; ассемблер получает
  новый dict `{**obs_section, "documents": resolved}`.
- Хук публикации берёт L1 из `orchestrator.get_config("sys_config")["observability"]["documents"]`, рецепт — из
  `unwrap_recipe(blueprint)["observability"]`; нет `sys_config` → без публикации. «Прежняя политика» — последний успешно
  применённый `resolved` (атрибут оркестратора); до первого switch — `get_config("observability_app")["documents"]`, нет →
  восстановления нет. Восстановление — и когда `success` не истинен, и когда `super_apply` бросил (исключение идёт дальше).
- Когда «прежняя политика» обновляется — раздел «Порядок публикации».

## Порядок публикации при смене топологии

Источник: поправка 80.

Причина: отвергнутый рецепт с коротким сроком успевал удалить записи до восстановления политики. Удаление необратимо.
1. До `super_apply` публикуется переходный конфиг `T` — копия нового `resolved`, где у каждого журнала поля `retention_sec` и
   `cap_rows` решены по отдельности (после разбора паспорта, как в `publish_policy`): новое `None` — остаётся; «прежнее»
   `None` или журнала в «прежней» нет → `None`; прежнее больше нового → прежнее; иначе значение рецепта не переписывается.
   `None` — самое широкое, `0` — самое узкое. Чистая функция `widen_policy(previous, new)` в `Services/journal/policy.py`;
   ревизию `T` считает сам `publish_policy`.
2. `success` истинен → публикуется точный новый `resolved`.
3. `success` не истинен или исключение → публикуется точная «прежняя».
4. «Прежняя» обновляется только после успеха и только если точная публикация вернула непустой `published` (после успешной смены на рецепт без фабрики журнала откат был пуст).
5. Вход без раздела рецепта (не v3 и без `observability`: так шлют «Перезапустить» редактора и старая форма v2) журнал не
   меняет: и хук, и `_build_proc_dicts` берут последний применённый `resolved`. Рецепт v3 без `observability` —
   по-прежнему слой приложения.
6. Процесс новой топологии, стартовавший внутри `super_apply`, видит `T` и не удаляет ничего, что хранит хоть одна из двух
   политик. Укорочение применяет следующий такт после точной публикации (в приложении — до 3600 с).

## Точки подмены и наблюдения для тестов

Источник: поправка 65.

- `main.py` и `orchestrator_hooks.py` импортируют внутри функции `from Services.journal import policy` и зовут
  `policy.publish_policy(...)`; подмена — `monkeypatch.setattr("Services.journal.policy.publish_policy", ...)`.
- Старт: `SystemBuilder(sys_config=…, blueprint=…, topology_path=…, system_path=…).build()`; процессы —
  `dict(launcher._processes)[имя]["config"]["observability_app"]["documents"]`, в `config["observability_override"]` ключа
  `documents` нет; PM — `launcher._orchestrator_config["observability_app"]["documents"]`.
- `launcher.journal_documents` равен тому же dict; без секции — `{}`.
- Строки об отказах — в stderr: для `failed` имя и класс, для `bad_routes` имя цели, для отброшенного
  `processes[x].documents` имя процесса.
- Базы только в `tmp_path`; ни один тест не открывает `data/`.

## Тесты порядка публикации

Источник: поправка 80.

- Меняются литералы (изменение контракта, разрешено исполнителю): `test_switch_failure_restores_previous_policy
  [no-previous-nothing-to-restore]` — внутри и после `{"audit": {"retention_sec": None, "cap_rows": None}, "device_command":
  {"retention_sec": None, "cap_rows": None}}`; `test_failed_switch_does_not_become_previous` —
  `[5000, 5000, 6000, 5000, 7000, 5000]` при непустом `published` подмены; `test_switch_publish_refusals_are_logged_and_
  apply_proceeds` — `[5000, 5000]`. Литералы — предсказание `cto` по чтению: расхождение назвать, а не подгонять.
- Новые: `test_rolled_back_switch_deletes_nothing` (L1 `verdict.retention_sec: 315360000`, запись `ts = now-100`, рецепт 1;
  плечи `rolled_back` и исключение → `purge_expired() == 0`, строк `verdict` 1, политика внутри и после
  `{"retention_sec": 315360000.0, "cap_rows": None}`); `test_rolled_back_switch_keeps_rows_over_new_cap` (`audit.cap_rows`
  10 → 1, три записи → 0 удалено, 3 строки, внутри `{"retention_sec": 1000.0, "cap_rows": 10}`);
  `test_successful_switch_shortens_on_next_sweep` (оба укорочения: внутри 0; после — `verdict {"retention_sec": 1.0,
  "cap_rows": None}`, `audit {"retention_sec": 1000.0, "cap_rows": 1}`, `rev == config_revision(resolved["config"])`,
  следующий такт 3, остаётся `{"audit": 1, "verdict": 0}`); `test_transitional_none_new_journal_and_lengthening` (L1
  `verdict` без срока; рецепт `verdict.retention_sec: 1` и новый `extra {retention_sec: 22, cap_rows: 2}` → внутри у обоих
  `None, None`, после успеха `extra {22.0, 2}`; рецепт `audit {retention_sec: 5000, cap_rows: 50}` → внутри `5000.0, 50`).
- Смена без раздела рецепта и непустая публикация: смена на вход без раздела рецепта после рецепта с `audit` 5 лет → политика `audit` не меняется и у нового
  процесса те же `documents`; A успех → B успех (чужая фабрика) → C отказ → в файле политика A, а не C.
- Инъекция «точная новая публикуется до `super_apply`» → красные первые два новых теста.
