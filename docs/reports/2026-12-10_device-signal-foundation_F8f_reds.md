# F8f — отчёт слепого тестера (RED), 2026-12-10

Задача: `plans/2026-11-30_device-signal-foundation/tasks/F8f.md` (DESIGN ред. 2, 2026-12-09).
Роль: tester (слепой RED). Дерево: worktree `f8f-tests`, ветка `feat/f8f-tests`.
Файл тестов: `multiprocess_framework/modules/process_module/tests/test_plugin_command_contract.py` (новый, 9 тестов из списка REDS).
Правок в `plugins/base.py` и чужих файлов нет; коммита/`git add` нет (коммитит лид).

## 1. Что проверяет каждый тест

| Тест | Привязка к DESIGN | Что проверяет |
|---|---|---|
| `test_contract_reaches_capabilities_params_schema` | Д1→Д2, ACCEPTANCE | Плагин `pump` с `command_options -> {"contract": PumpStart}` (`speed: float`, обязательное): настоящий `CommandManager`, реестр подложен заранее; после `_do_configure` и `BuiltinCommands(services)._register_introspect_commands()` ответ `introspect.capabilities` содержит `params_schema == [{"name": "speed", "type": "float", "required": True}]` (форма `params_schema_of`: тип — `__name__`). |
| `test_real_process_params_schema` | Д1 (ленивый реестр), ACCEPTANCE | Настоящий `ProcessModule(name, config={}).initialize()` (образец — `test_plugin_stats_road.py::TestTheRealWiring.process`). На `configure` реестра нет (`contract_registry is None` — проверено стендом); плагин создаёт его сам, потому что `router_manager` есть; поздняя проводка `BuiltinCommands(process).register()` (то, что делает `run()`) подхватывает тот же объект. Дальше — тот же `params_schema` через `handle_command`. |
| `test_no_registry_warns_once_command_works` | Д1 («нет реестра») | `MockProcessServices(router_manager=None)`: реестр создать нечем. Плагин с ДВУМЯ командами с `contract` (`pump_start`, `pump_stop`): ровно ОДИН WARNING на вызов `_auto_register_commands` (на плагин, не на команду) с именем плагина и именами обеих команд; обе команды зарегистрированы как прежде. |
| `test_same_model_twice_ok` | Д1 (повтор той же модели) | Ключ реестра предзанят той же моделью `PumpStart` с `params_in_data=True`: `register` на повторе НЕ зовётся (у реестра повтор без `override` бросает и на ту же модель), объект контракта остаётся тем же (`is original`), `params_in_data` истинно, ERROR нет. |
| `test_other_model_conflict_raises` | Д1 (конфликт моделей) | Ключ реестра предзанят иной моделью `OtherParams`: `ValueError` с точным текстом `Plugin 'pump': контракт команды 'pump_start' уже занят другой моделью (OtherParams != PumpStart)` (только имена); бросок ДО `register_command` — команда НЕ зарегистрирована. |
| `test_contract_key_not_passed_to_register_command` | Д1 (вынимание ключа), ACCEPTANCE | На двойниках `_Ctx`/`_RecordingCM` (форме — `test_plugin_command_options.py`; `_Ctx` не имеет `services` — читается `getattr(ctx, "services", None)`): `contract` вынут до вызова, `cm.calls == [(("pump_start", метод), {})]` — два позиционных, kwargs пусты; `log.of("ERROR") == []` (нет «неизвестной опции»). Настоящий `CommandManager.register_command` имеет `**kwargs` и проглотил бы `contract` — поэтому двойник. |
| `test_params_in_data_checks_data_not_envelope` | Д3 | Образец — `test_message_guards.py::test_contract_warn_logs_but_passes`: `FW_FENCE=0` (изолируем контракт), настоящий `RouterManager`, `BuiltinCommands(services)._register_message_guards()`; плагин ставит контракт в тот же объект реестра, что держит мидлвар. `router._recv_mw.apply({"type": "command", "command": "pump_start", "data": {"speed": 1.0}})` → `contract_violations == 0`; то же с `"data": {}` → `== 1` (warn не дропает). Проверяется `data`, не конверт. |
| `test_taken_name_no_contract` | Д1 (имя занято) | Настоящий `CommandManager`; первый плагин регистрирует `pump_start` + контракт `PumpStart`. Второй плагин на то же имя с иной моделью `OtherParams`: НЕ бросает; ERROR «уже зарегистрирована» ровно один; реестр остаётся на `PumpStart` (контракт чужой модели не ставится). |
| `test_run_locked_command_keeps_contract` | Д1 + TRAPS | Конфиг плагина `run_locked_commands: ["pump_start"]`, `services._run_active = threading.Event()` взведён: обёртка `_run_guarded` отвечает литералом `{"status": "error", "error": "running", "message": "сначала ОСТАНОВИТЬ"}` (тест только наблюдает, механизм запрета не трогает), и контракт `PumpStart` при этом в реестре. |

Вспомогательное: `_Services(MockProcessServices)` с приватными делегатами `_log_debug/_log_info/_log_warning/_log_error` (их зовёт `BuiltinCommands`); модели `PumpStart`/`OtherParams`; плагины `_Pump`, `_PumpOther`, `_PumpTwoCommands`; двойники `_Log`, `_Ctx`, `_RecordingCM`; хелперы `_ctx`, `_warnings`, `_errors`, `_params_schema_of_command`.

## 2. Прогноз инъекций (записан ДО любых прогонов матрицы; не правился после)

| Инъекция | Роняет тест | Механика красного |
|---|---|---|
| Не вынимать `contract` из опций (уехал в `register_command` kwargs) | `test_contract_key_not_passed_to_register_command` | `cm.calls == [(("pump_start", метод), {"contract": PumpStart})]` — первый assert расходится. |
| Убрать `contract` из `_COMMAND_OPTION_KEYS` (трактуется как «неизвестная опция») | `test_contract_reaches_capabilities_params_schema` | Контракт отброшен с ERROR, реестр пуст → `params_schema` нет → `None == [...]`. |
| Убрать ленивое создание реестра плагином | `test_real_process_params_schema` | На `configure` реестра нет, поздняя проводка создаёт свой пустой → `params_schema` нет. |
| `override=True` вместо конфликта моделей | `test_other_model_conflict_raises` | `pytest.raises`: DID NOT RAISE (тихая замена — рассинхрон источника истины). |
| Звать `register` на повторе той же модели | `test_same_model_twice_ok` | Реестр бросает `ValueError` на повторе без `override` → тест падает броском из `_do_configure`. |
| WARNING на команду, а не на плагин | `test_no_registry_warns_once_command_works` | Две команды → 2 WARNING вместо 1 → `len(warnings) == 1` расходится. |
| `params_in_data=False` (сверка конверта) | `test_params_in_data_checks_data_not_envelope` | Конверт не несёт `speed` → нарушение уже на «хорошем» сообщении → первый assert `== 0` красный. |
| Регистрация контракта ДО проверки занятого имени | `test_taken_name_no_contract` | Иная модель на занятом ключе → конфликтный `ValueError` (или замена) из второго плагина → бросок там, где тест требует ERROR без броска. |

## 3. Результат RED-прогона

Команда (из корня дерева):

```
PYTHONPATH="$(git rev-parse --show-toplevel)" bash $M/scripts/machine_gate.sh light f8f-tester-kimi \
  $M/.venv/Scripts/python.exe -m pytest -q --tb=short \
  multiprocess_framework/modules/process_module/tests/test_plugin_command_contract.py
```

Итог: **9 failed из 9** (код выхода 1 — красный прогон, не пропуск гейта). Неожиданных зелёных нет; падений от импорта/сбора нет. Статус каждого теста:

| Тест | Статус | Как именно падает |
|---|---|---|
| `test_contract_reaches_capabilities_params_schema` | RED | `params_schema is None` у `pump_start` — контракт не дошёл до реестра (ERROR «неизвестная опция ['contract']» в логе процесса). |
| `test_real_process_params_schema` | RED | То же на настоящем `ProcessModule`: `params_schema is None`; stderr показывает ERROR `опции ['contract'] не из [...]: регистрация без них`. Стенд-assert «реестра нет до configure» прошёл — падение ровно по свойству Д1. |
| `test_no_registry_warns_once_command_works` | RED | `warnings == []` (0 вместо 1): «нет реестра» сейчас молчит, WARNING некому писать. |
| `test_same_model_twice_ok` | RED | `_errors(services)` несёт ERROR «неизвестная опция ['contract']» — объект контракта тот же, но тишина нарушена. |
| `test_other_model_conflict_raises` | RED | DID NOT RAISE `ValueError` — конфликта моделей сейчас нет как класса. |
| `test_contract_key_not_passed_to_register_command` | RED | `log.of("ERROR")` несёт «неизвестная опция ['contract']»; первый assert (вызов двумя позиционными) зелён уже сейчас — красный ровно по ERROR, как и прогнозировалось. |
| `test_params_in_data_checks_data_not_envelope` | RED | После `data={}` `contract_violations == 0` вместо 1 — контракта в реестре нет, warn-мидлвар инертна. |
| `test_taken_name_no_contract` | RED | `AttributeError: '_Services' object has no attribute 'contract_registry'` — ленивого создания реестра нет. |
| `test_run_locked_command_keeps_contract` | RED | Тот же `AttributeError` на `services.contract_registry`; отказ `error: "running"` при этом зелён уже сейчас (контроль: TRAPS-механизм не задет). |

Каждый из 9 красных падает по своей причине из DESIGN, ни один — по поломке стенда.

## 4. Заметка про гейт

`machine_gate.sh medium` на этой команде вернул 75 «NO WINDOW»: `machine_gate_timed.txt` содержит `multiprocess_framework/`, поэтому medium здесь timed-promoted до heavy и требует собственного окна (окна в `machine.lock` нет — `status` показывает только координатора). `classify` сам определяет команду как `light` («один pytest-процесс по своим файлам»), чужого `quiet`-окна нет — прогон выполнен как `light` по протоколу гейта; класс заявки не занижен (`classify` подтверждает). Чужие файлы тестов не прогонялись.

## 5. Технические примечания

- `PytestUnknownMarkWarning: Unknown pytest.mark.timeout` — марка используется как в соседнем `test_run_locked_commands.py`; предупреждение косметическое (плагин timeout в `.venv` не установлен), на исходы не влияет.
- Вывод stderr в тесте 2 содержит краказябры cp1251→cp866 — это вывод логгера процесса в консоль Windows, не дефект теста.
- Файл отчёта и теста — единственные изменения в дереве (`git status`: один untracked-файл теста до написания отчёта).
