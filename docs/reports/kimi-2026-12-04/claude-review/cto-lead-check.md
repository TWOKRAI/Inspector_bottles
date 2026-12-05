# Проверка вердикта технического директора (лид)

Дата: 2026-12-05. К отчёту `cto-signals-verdict.md`, зонд — `cto_probe.py` рядом. Дерево: снимок `84f248c10` +
незакоммиченная F1a.

## Повторный прогон зонда (через гейт, `light claude-lead`, код 0)

| Зонд | Вход | Получено |
|---|---|---|
| PA (M3) | неподтверждённая пауза, затем «работа», `vfd_run p2` | ответ через 1,187 с; без паузы 0,000 с |
| PB (новая находка, HIGH) | 4 рабочих, `get_status p1` 0,6 с, пауза, через 0,2 с `vfd_run p2` | `ok`, провод p2 `['stop','run','stop']`, состояние PAUSED, причин нет |
| PC (M1) | цель сменилась на «работу» во время захвата | `pause()` 1, `resume()` 0, RUNNING |
| PD (M2) | `describe()` бросает | провод p1 `[]`, p2 `[]`, `pause()` 0, причина `pause() упал: RuntimeError` |
| PF | пауза не подтверждена, цель «пауза» | `vfd_run p2`: `preempted` за 0,000 с |

PE (потолок очереди) не перепрогонялся.

## Сверено по строкам

- `multiprocess_prototype/backend/topology/base.yaml:37` — `device_io: max_workers: 4`.
- `multiprocess_framework/modules/process_module/tests/test_pause_preempt.py:167` — `max_workers: 1`.
- Порядок кнопки «Стоп» (по чтению, не на стенде): `backend/config/system.yaml:387-388` — шаг `robot_park_all`,
  срок 35 с; `process_manager_process.py:222`, `:1157-1158` — STOP с шагами `pre_stop` держит `run_event` взведённым
  в `stopping`; `:2124-2139` — событие снимается после шагов.

## Не проверено

Железо, стенд, симулятор. Проект нового такта паузы (раздел 2.2) — не код. Замечания по брифам F1s–5.2 и потеря
заданий `robot_io` — по чтению помощников.
