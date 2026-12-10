# F8f — GREEN: ключ `contract` хука `command_options` доезжает до реестра контрактов

- **Дата:** 2026-12-10
- **Исполнитель:** developer (kimi), сессия гейта `f8f-dev-kimi`
- **Ветка/дерево:** `feat/f8f`, worktree `.claude/worktrees/f8f`
- **Основание:** `plans/2026-11-30_device-signal-foundation/tasks/F8f.md` (DESIGN ред. 2), Д1–Д3 + FILES; Д4 (ADR-PM-075) — у лида, не входило.

## Суть изменений (по Д1)

Файл `multiprocess_framework/modules/process_module/plugins/base.py`:

1. **`contract` в белом списке.** Ключ добавлен в `_COMMAND_OPTION_KEYS` (иначе ушёл бы в «неизвестные
   опции» с ERROR); комментарий списка обновлён — ключи это именованные аргументы
   `CommandManager.register_command` плюс `contract`.
2. **Изъятие из опций.** В `_auto_register_commands` ключ `contract` вынимается из опций СРАЗУ после
   `_command_registration_options` и ДО ветки `if not options:`; в `register_command` не едет ни при
   каком пути. Пустые опции после изъятия — вызов `register_command(имя, метод)` байт-в-байт как раньше
   (два позиционных, без `**{}`). `contract: None` — как «ключа нет».
3. **Проверка модели.** Не `BaseModel` (`isinstance(model, type) and issubclass(model, BaseModel)`) —
   одна строка ERROR с `type(model).__name__`, команда регистрируется без контракта.
4. **Проверка занятого имени ДО конфликта.** `get_command_info` через `getattr` (как у `set_config`):
   имя занято — одна строка ERROR «уже зарегистрирована — повторной регистрации нет», команда и
   контракт не ставятся, броска нет.
5. **Проверка конфликта ДО `register_command`.** `registry.get(cmd)` есть и `schema is not model` —
   `ValueError("Plugin '<имя>': контракт команды '<cmd>' уже занят другой моделью (<Old> != <New>)")`
   (только имена типов; бросок уходит в `boot()`, плагин остаётся в IDLE, ранее зарегистрированные
   команды целы). `override=True` не используется.
6. **Реестр после регистрации.** Команда фактически зарегистрирована (в т.ч. запасным путём «исполнитель
   не принят») → `registry.register(cmd, model, params_in_data=True)` без `override`. Повтор той же
   модели с истинным `params_in_data` — no-op, `register` НЕ зовётся (у реестра повтор без `override`
   бросает и на ту же модель). Команда не зарегистрирована / имя занято — контракт не ставится.
   `_register_command_with_options` теперь возвращает `bool` (зарегистрирована ли команда) — единственный
   вызывающий в этом же файле.
7. **Ленивое создание реестра.** Новый хелпер `_command_contract_registry(ctx)`: `ctx.services` читается
   как `getattr(ctx, "services", None)` и только при наличии `contract`; `reg = getattr(services,
   "contract_registry", None)`; если `None` и `router_manager is not None` — создаётся
   `MessageContractRegistry()` (ядро `message_module/contracts/registry.py`, не слой Services/) и
   присваивается `services.contract_registry`; присваивание бросило или транспорта нет — «нет реестра».
   Поздняя проводка `BuiltinCommands._register_message_guards` подхватывает тот же объект (встроенные
   контракты с `override=True`).
8. **Один WARNING на плагин.** Имена команд, чей контракт не поставлен из-за отсутствия реестра,
   копятся в `without_registry` и озвучиваются ОДНИМ WARNING на весь вызов `_auto_register_commands`
   (на плагин, не на команду) с именем плагина и именами команд; команды регистрируются как прежде.
9. Докстринг хука `command_options` обновлён (ключ `contract` и его семантика). Импорт `pydantic
   BaseModel` поднят на уровень модуля. Замок не вводился (boot() до системных потоков — обоснование
   уходит в ADR лида). Снятие контракта при `shutdown` не делалось (Д1: команды не снимаются, контракт
   тоже). `run_locked_commands` (TRAPS) не тронут.

Файл `multiprocess_framework/modules/process_module/README.md` — раздел «Хук плагина `command_options`»:
`contract` добавлен в белый список ключей; добавлен пункт «реестр, конфликт, WARNING» (ленивое создание,
`params_in_data=True`, конфликт `ValueError` до регистрации, занятое имя, один WARNING на плагин, не-модель).

Д2 (`introspect.capabilities`) не правился — читает `params_schema_of(contract.schema)` из реестра как
раньше. Д3: проверка по проводу осталась «warn», контракт едет с `params_in_data=True` (сверяется
`message["data"]`, не конверт).

## Результат прогона

Гейт: первый запуск `machine_gate.sh medium f8f-dev-kimi …` вернул **код 75** (`NO WINDOW — skipped` —
medium timed-promoted до heavy на `multiprocess_framework/`, окна нет). По протоколу гейта и указанию
лида тот же прогон переклассифицирован в **light** (один pytest-процесс по своим файлам) и выполнен как
light — это задокументированное понижение, не обход гейта.

```
machine_gate.sh light f8f-dev-kimi …python.exe -m pytest -q --tb=short
  test_plugin_command_contract.py test_plugin_command_options.py
  test_plugin_command_options_acceptance.py test_plugin_preempt_options.py
  test_run_locked_commands.py
```

Итог: **43 passed**, 0 failed (3.77 s). Из них 9 новых тестов `test_plugin_command_contract.py` — все
зелёные; 4 соседних файла (options, options_acceptance, preempt, run_locked) — зелёные, регрессий нет.
Lifecycle-guards: G3 unclosed roots 0, G4 threads without scope path 0. Warnings в выводе — прежние
(`PytestUnknownMarkWarning: timeout`, `DeprecationWarning` из frontend_module), к изменению не относятся.

## Проблемы

- Гейт `medium` недоступен (код 75, окна нет) — прогон выполнен как `light` по протоколу (см. выше).
- CRLF-ловушка дерева: оба файла были CRLF; правки выполнены Edit с LF-представлением, на диске CRLF
  сохранено (проверено `file`).

## Открытые вопросы

- Нет. Отклонений от DESIGN нет. Матрица инъекций не запускалась — отдельный шаг по прогнозу тестера.

## Матрица инъекций

Прогноз: `docs/reports/2026-12-10_device-signal-foundation_F8f_reds.md`, раздел 2 (записан до прогонов).
Механика: эталон `plugins/base.py` скопирован до первой инъекции; каждая из 8 инъекций внесена скриптом
точечной байтовой заменой (CRLF на диске сохранены), прогнан только названный тест через
`machine_gate.sh light f8f-matrix-kimi` (classify сам определяет команду как light — один pytest-процесс
по своим файлам; чужих quiet/stand-окон в machine.lock нет), после каждого прогона файл восстановлен
эталонной копией (не `git checkout`). Ни одна инъекция не дала кода 75.

| # | Инъекция | Ожидаемый падающий тест | Факт |
|---|---|---|---|
| 1 | `contract` не вынут из opts (уехал в `register_command` kwargs) | `test_contract_key_not_passed_to_register_command` | CAUGHT (1 failed, exit 1) |
| 2 | `contract` убран из `_COMMAND_OPTION_KEYS` | `test_contract_reaches_capabilities_params_schema` | CAUGHT (1 failed, exit 1) |
| 3 | Нет ленивого создания реестра (`MessageContractRegistry` не создаётся) | `test_real_process_params_schema` | CAUGHT (1 failed, exit 1) |
| 4 | `override=True` вместо конфликта моделей | `test_other_model_conflict_raises` | CAUGHT (1 failed, exit 1) |
| 5 | `register` зовётся на повторе той же модели | `test_same_model_twice_ok` | CAUGHT (1 failed, exit 1) |
| 6 | WARNING на команду, а не один на плагин | `test_no_registry_warns_once_command_works` | CAUGHT (1 failed, exit 1) |
| 7 | `params_in_data=False` | `test_params_in_data_checks_data_not_envelope` | CAUGHT (1 failed, exit 1) |
| 8 | Регистрация контракта до проверки занятого имени | `test_taken_name_no_contract` | CAUGHT (1 failed, exit 1) |

Итог матрицы: **8/8 caught**, расхождений с прогнозом нет — каждая инъекция роняет ровно свой тест
(прогон каждый раз: «1 failed» по названному тесту).

Финальный прогон после отката (эталон восстановлен): все 9 тестов
`test_plugin_command_contract.py` — **9 passed** (exit 0), lifecycle-guards G3/G4 по нулям.
