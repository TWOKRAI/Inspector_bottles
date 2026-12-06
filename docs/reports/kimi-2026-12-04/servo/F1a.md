# F1a — команды по ключу, стоп-класс и защита паузы

STATUS: DONE_WITH_CONCERNS — реализация, наборы и матрица инъекций прогнаны; независимого тестера не было, ревью предварительное, доводка (пп. 1-8 задания) открыта.

## Шаг 0 и границы

- Повторный `clear_queue` v1 только очищает локальный список (`Services/device_hub/drivers/robot_driver.py`); повторный
  `jog_abort` повторно пишет `man_abort=1`. Вред на железе не проверен; сетевые вызовы не выполнялись.
- Сторож `robot_park_all` принимает любой непустой `metadata.executor`, поэтому переход на `device_stop` его не ломает.
  Тело команды и сторож остаются замороженными, включая прежний текст отказа без исполнителя.
- D5: `DeviceHubClient._normalize_response` превращает внешний `success=False` в `status="error"` и сохраняет сообщение.
  `robot_io` такой ответ считает отброшенным заданием, увеличивает `jobs_dropped`/`hub_errors` и сообщает в `health`;
  `backend_ctl` также распознаёт `success is False`. Несовместимого потребителя по прочитанным путям не найдено.
- Независимого тестера и ревью не было, задача не проверена.

## RED до реализации

Коммит: `84f248c10 test(hub): добавить красные приёмки стоп-класса F1a`.

```bash
cd D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-servo
bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" medium kimi-servo env PYTHONUTF8=1 PYTHONPATH="D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-servo" QT_QPA_PLATFORM=offscreen "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe" -m pytest -q --tb=short Plugins/hub/device_hub/tests/test_stop_not_blocked.py > docs/reports/kimi-2026-12-04/servo/logs/f1a-red.txt 2>&1
```

```output log=f1a-red.txt
collected 11 items
Plugins\hub\device_hub\tests\test_stop_not_blocked.py FFFFFFFFFF.        [100%]
G3 unclosed roots: 0
G4 threads without scope path: 0
================== 10 failed, 1 passed, 1 warning in 32.30s ===================
```

Проходящий `test_stop_a_then_b_measurement` — намеренный замер известного остатка immediate-команд, а не признак готовности.
Lint после исправления неиспользуемой переменной: `All checks passed!` (`logs/f1a-red-lint.txt`).

## Дополнительные файлы — объявлено ДО их возможной правки

`FILES` брифа не включает старые тесты, но отдельно называет литералы метаданных. Следующие файлы содержат проверки
прежнего маршрута `device_io` или прежнего набора полей `OpSpec`. Они перечислены здесь заранее; фактически менять можно
только подтверждённо конфликтующие ожидания и обвязку, с сохранением силы проверок:

1. `Plugins/hub/device_hub/tests/test_op_commands.py` — точные словари `command_options` и список команд с `executor`.
2. `Services/device_hub/tests/test_spi_contract.py` — точный кортеж полей по умолчанию `OpSpec`.
3. `multiprocess_framework/modules/process_module/tests/test_plugin_command_options.py` — названный брифом контроль
   метаданных; менять только при реальном конфликте.
4. `Plugins/hub/device_hub/tests/test_robot_park_all_command.py` — обвязка исполнителей и старое имя исполнителя.
5. `Plugins/hub/device_hub/tests/test_robot_park_all_plugin_acceptance.py` — литерал `executor=device_io` и обвязка.
6. `Plugins/hub/device_hub/tests/test_robot_v2_commands.py` — литерал регистрации `robot_park_all`.
7. `Plugins/hub/device_hub/tests/test_spi_commands_acceptance.py` — литерал регистрации `robot_park_all`.

Причина: Д1–Д3 намеренно меняют публичные метаданные и требуют новый `device_stop`. Это не разрешение ослабить тесты:
каждое изменение должно сохранить или усилить наблюдаемое свойство, а вход/было/стало попадёт в итоговый отчёт.
Если конфликт окажется не литералом нового контракта, а потерей старого свойства, задача будет остановлена.

## Итог (claude-servo, 2026-12-06)

Коммиты: `e652f2958` (F1a: код, тесты, правки старых тестов), `20b8dba59` (литералы и golden прототипа под `base.yaml`),
коммит 2 (этот отчёт, ADR-PH-005, статус ADR-DH-016, логи, правка гонки в `test_other_device_starts_fast`).
Независимого тестера у F1a не было: задача не верифицирована. Ревью предварительное.

### Полные наборы до коммита 1

| Набор | collected | итог |
|---|---|---|
| `Plugins/hub/device_hub/tests` + `test_plugin_command_options.py` | 645 | 644 passed, 1 failed (`logs/f1a-full-plugins-pco.txt`) |
| `Services/device_hub/tests` | 1475 | 1466 passed, 6 skipped, 3 failed, 997,6 с (`logs/f1a-full-services.txt`) |

Все 4 красных вызваны F1a (чужих красных нет). Вход / было / стало:

| Тест | было | стало | причина |
|---|---|---|---|
| `Plugins/.../test_r2s1_plugin_default.py::test_default_config_refuses_job_and_park_all_under_latch_does_not_move` | стенд `executors={"device_io": {}}`, `KeyError: 'robots'` | `{"device_io": {}, "device_stop": {}}` | `robot_park_all` теперь на `device_stop`, стенд его не объявлял |
| `Services/.../test_no_private_driver_state.py::test_tests_do_not_touch_driver_state_fields`, `::test_seam_whitelist_is_literal` | `_SCANNED_FILES = 92`, найдено 93 | `93` + строка в комментарии | единственный новый файл с момента литерала — `test_stop_not_blocked.py` (RED `84f248c10`) |
| `Services/.../test_robot_v2_draw.py::test_draw_polyline_shared_spec_without_executor` | литерал: 12 операций данных + `robot_park_all` с `executor` в `command_options` | `spec.executor` — те же 12 (литерал сохранён); `command_options` с `executor` — 55 команд литералом | Д1: все не-`immediate` и `device_*`, `hik_*` — на `device_io` |

Перепрогон четырёх: `8 passed` (`logs/f1a-fixed-reds.txt`). Полные наборы после правки целиком не повторялись (менялись только эти тесты).
Прототип (подтверждено прогоном `logs/f1a-proto-red.txt`: 6 failed, 3 passed): `test_devices_executors.py` (3) и
`test_build_characterization.py` (3) краснели от `base.yaml`; литералы расширены, golden пересобраны штатно
(`UPDATE_BUILD_SNAPSHOTS=1`), diff снимков — только секция `executors` процесса `devices` (+7/−1 строк в каждом).
`git grep` имён исполнителей в `snapshots/`: только `device_io` в двух golden. Затем весь `multiprocess_prototype/backend/tests`
+ `backend/topology/tests`: 560 passed (`logs/f1a-proto-full.txt`).

### Матрица инъекций (набор `Plugins/hub/device_hub/tests` + `Services/device_hub/tests/test_spi_contract.py`, 695 тестов; предсказания лида записаны до прогона)

| # | предсказано | наблюдено | итог |
|---|---|---|---|
| I1 | `other_device_starts_fast`, `stop_preempts_waiting_same_device`, `running_then_stop_repeat`, `flood_on_a_refuses_only_a`, `pause_scenarios_r1_r3`; в `test_op_commands.py` красные | 8 failed: те же 5 + 3 в `test_op_commands.py` | совпало |
| I2 | `stop_preempts_waiting_same_device`, `running_then_stop_repeat`, `immediate_ops_classified`; красные в `test_op_commands.py` | 3 failed: ровно эти 3; в `test_op_commands.py` красных нет | НЕСОВПАДЕНИЕ в части `test_op_commands.py` |
| I3 | `park_all_off_device_io`, `no_device_io_targets_all`; красные в тестах `robot_park_all` и `test_op_commands.py` | 14 failed: `park_all_off_device_io` + `unprotected_stop_reason` + 4 в `test_robot_park_all_command.py` + 6 в `test_robot_park_all_plugin_acceptance.py` + `test_r2s1_plugin_default` + 1 в `test_robot_v2_commands.py`; `no_device_io_targets_all` и `test_op_commands.py` зелёные | НЕСОВПАДЕНИЕ |
| I4 | `pause_scenarios_r1_r3` (на r1) | 1 failed: `pause_scenarios_r1_r3`, `('r1', ...['stop'])` | совпало |
| I4b | ни одного | первый прогон: 1 failed, `test_other_device_starts_fast` (`['stop', 'park'] == ['stop']`); повтор после правки гонки: 695 passed, 0 failed | совпало после правки (см. ниже) |
| I5 | `immediate_ops_classified` | 1 failed: он же | совпало |
| I6 | `workers_warning`, A2 | 2 failed: `workers_warning`, `workers_warning_registry_before_start` | совпало |
| I7 | `unprotected_stop_reason`, `workers_warning`, A2 | 3 failed: эти три | совпало |

Логи: `logs/f1a-inj-I1.txt` … `I7.txt`, `f1a-inj-I4b-first.txt`, `f1a-inj-I4b.txt`, `f1a-inj-I4b-proto.txt`. После каждой инъекции правка откатывалась
скриптом; после матрицы `git diff` по `plugin.py`, `spi.py`, `base.yaml` пуст.

Находки по несовпадениям (предсказания не менялись):
1. **I2.** Красных в `test_op_commands.py` нет: тест не фиксирует `preempts` у `vfd_stop`. Кроме того, `_check_stop_protection`
   берёт список стоп-команд из `spec.preempts`, поэтому снятие признака в каталоге рантайм не ловит; держит только литерал
   `test_immediate_ops_classified`.
2. **I3.** `CommandManager` отказывает в регистрации (`command_manager.py`: «executor — тот же исполнитель, что и preempts»), команда
   остаётся без `executor` и `targets`. Поэтому `no_device_io_targets_all` зелёный (нечего находить), а красным становится
   `unprotected_stop_reason` (у `robot_park_all` нет `preempts`). `test_op_commands.py` зелёный: список проверяет `executor`
   только на истинность, не его значение `device_stop`.
3. **I4b, первый прогон.** Красный `test_other_device_starts_fast` не связан с `base.yaml`: тесты хаба его не читают (`git grep` пуст),
   стенд задаёт свои исполнители. Причина — гонка в самом тесте: `robot_park_all` исполняется асинхронно на `device_stop` и
   может дописать `park` в `robot.wire` до проверки `== ["stop"]`; прогон шёл через ночной сон машины (6 ч 53 мин по часам).
   Проверка заменена на `robot.wire[0] == "stop" and set(robot.wire) <= {"stop", "park"}`; `test_stop_not_blocked.py`: 12 passed
   (`logs/f1a-green-stop-after-i4b.txt`), затем I4b повторён: 0 красных в наборе хаба, как предсказано. Причина гонки проверена
   чтением, повторного воспроизведения не было: это слабое место доказательства.
4. **I4b и новый тест.** Набор хаба боевой `base.yaml` не закрывает (0 красных). Но тесты прототипа его закрывают: под I4b краснеют 6
   (`test_devices_executors.py` ×3, `test_build_characterization.py` ×3, `logs/f1a-inj-I4b-proto.txt`). По решению координатора
   отдельный литеральный тест не добавлялся.

### Замеры и прочее

- Приёмка 6: `robot_stop` B начат через 3,000 с после A (`logs/f1a-acceptance6-measure.txt`).
- A1/A2 учтены (см. выше «Передача» в истории коммита `e652f2958`): ровно два прохода сверки; A2 — `(5)` в тесте «по одному» и `(6)` в тесте реестра до `start()`.

## Что оставлено открытым / ненадёжно

- Независимого тестера не было; ревью предварительное; доводка пп. 1-8 задания (в т.ч. снятие переопределения `_do_configure`, `preempt_on_pause()` из F1p-R) не сделана.
- Полные `Plugins/hub/device_hub/tests` и `Services/device_hub/tests` после правки четырёх красных не повторялись целиком; повторены только изменённые тесты и матрица (695 тестов хаба на каждую инъекцию).
- Гонка I4b подтверждена чтением, не повторным воспроизведением.
- `Services/device_hub/DECISIONS.md` 34,2 КБ при бюджете 32 КБ (превышение до правки).
- Строковый контракт «`executor` из `command_options` хаба ⊆ исполнители процесса `devices`» ничем не сторожится: `test_catalog_executors_are_declared_by_devices_process` смотрит только `spec.executor`. `device_stop` объявлен в `base.yaml`, но защиты от его потери нет, кроме литералов прототипа.
- `ruff format --check` ругается на `Plugins/hub/device_hub/tests/test_no_private_access.py` — файл не менялся, чужой остаток.
- Оговорка про время: часы машины прыгнули (сон ~7 ч), окно было просрочено и продлено; все прогоны матрицы I1-I7 идут по ~5,5-5,9 мин.
