# F1a — предсказания инъекций (лид, 2026-12-06, до прогона)

Основание: чтение `test_stop_not_blocked.py` и незакоммиченного диффа в `kimi-servo` (HEAD `84f248c10`).
Имена ниже — тесты `Plugins/hub/device_hub/tests/test_stop_not_blocked.py` без префикса `test_`.
«A2» — новый тест приёмки 5 («реестр из 5 приборов до `start()` -> одна WARNING»).

| # | Поломка | Обязаны стать красными (остальные зелёные) |
|---|---|---|
| I1 | убрать Д1: операции без `spec.executor` и команды `_KEYED_DEVICE_COMMANDS` снова без `device_io` | `other_device_starts_fast`, `stop_preempts_waiting_same_device`, `running_then_stop_repeat`, `flood_on_a_refuses_only_a`, `pause_scenarios_r1_r3` |
| I2 | `preempts=False` у `vfd_stop` (`VFD_OPS`) | `stop_preempts_waiting_same_device`, `running_then_stop_repeat`, `immediate_ops_classified` |
| I3 | `robot_park_all`: `executor` снова `device_io` | `park_all_off_device_io`, `no_device_io_targets_all` |
| I4 | в тестовом стенде `preempt_on_pause: False` у всех стендов | `pause_scenarios_r1_r3` (уже на сценарии r1) |
| I4b | убрать `preempt_on_pause: true` из `base.yaml` | ни одного: боевой конфиг тестами хаба не закрыт |
| I5 | убрать `ValueError` «preempts требует immediate=True» | `immediate_ops_classified` |
| I6 | убрать вызов `log_warning` в `_update_counters` | `workers_warning`, A2 |
| I7 | убрать вызов `_check_stop_protection` | `unprotected_stop_reason`, `workers_warning`, A2 |

Другие файлы наборов хаба: ожидаю красные в `test_op_commands.py` при I1, I2, I3 и в тестах `robot_park_all` при I3.
Прочие красные в этих наборах записать по именам как наблюдение.

Если I4b подтвердится нулём, добавить литеральный тест на `base.yaml` (метка у `device_io`, наличие `device_stop`)
и повторить I4b: красным обязан стать только он.
