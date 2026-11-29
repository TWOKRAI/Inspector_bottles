# Предложение для `plans/2026-11-21_observability-signal-contracts/`

От: manager, Task 0.1 плана `2026-11-28_foundation-hardening`, 2026-11-29, `main` = `ae8fc52ea`.

**Почему предложение, а не правка.** План заперт (`contract.lock`, 78 задач), и `plans_ledger.py status --check` уже показывает
`CONTRACT_DRIFT`: изменены `plan.md` и 22 файла `tasks/` после одобрения без поправки. Моя правка потребовала бы
`plans_ledger.py amend`, а он освятил бы и эти 22 чужих изменения, которых я не проверял. Поправку пишет лид плана: сначала
записать уже сделанное, потом добавить строки ниже (поправка 11 и дальше). `plan.md` там 21,7 КБ при бюджете 16 КБ.

## Строки в срез 0 «правда ответов» (зона 1.0)

```
- Task 0.14a: `state.get` отдаёт возраст и класс свежести рядом со значением (Б1, фреймворк) — 1.0 [PENDING] (сейчас: файл вне веток)
- Task 0.14b: ветка `devices.*` получает метку свежести (Б1, `backend_ctl`) — 1.0 [PENDING] (после слияния журнала)
- Task 0.15: страница событий отличает «пусто» от «наблюдения нет» (Б2) — 1.0 [PENDING] (после слияния журнала)
```

- **0.14a** · Middle · developer · Files: `multiprocess_framework/modules/state_store_module/manager/state_store_manager.py`
  (`:334-338` — сейчас только `value`), тест. Новый вид — параметром запроса (`with_age: true`) или отдельным полем; старый ответ —
  голое `value`, не ломать (FREEZE). Возраст считает сервер по своим часам. Acceptance: процесс, переставший писать, через N с читается
  `stale` с `age_s` > N; `ml_inference` с постоянным `"status": "running"` (`Services/ml_inference/plugin/plugin.py:419`) виден
  замёрзшим. Handoff: developer(REDS first) -> reviewer.
- **0.14b** · Middle · developer · Files: `backend_ctl/driver.py` (`:2317` — вне `processes.<X>` класс `no_data`), тест.
- **0.15** · Middle · developer · Files: `backend_ctl/events.py` (ответ `page()` `:552-560`: `items`, `count`, `next_cursor`, `dropped`,
  `bookmark`), тест. Добавить `observing: bool` и `last_record_ts`; правило владельца — ноль есть результат, только когда доказано, что
  наблюдение шло. Acceptance: осиротевшая подписка → `observing: false`, а не пустая страница.

## Строки в 2.0

```
- Task 4.19: ручки наблюдения через `backend_ctl`: след кадра, журнал обмена робота, публикация хаба на каждом такте (Б6) — «2.0» [PENDING]
- Task 4.20: сбой записи аудита `backend_ctl` считается и виден в `session_log` (Б7) — «2.0» [PENDING]
```

- 4.19: след кадра включается только окружением (`logger_core.py:2227-2238`); у журнала обмена нет своего инструмента; хаб пишет
  `status`, `stats`, `conn` каждый такт без ручки. Правило владельца: ручка нулевой цены, когда выключена.
- 4.20: `backend_ctl/audit.py:169-172` — `except Exception: pass`; файл вне ветки журнала, можно раньше на свободном слоте.
- **Б5 → вход в дизайн 2.12 (57 → 19):** `chain_status` (состояние линии, счётчики по шагам, устройства, последняя потеря; в
  `system_overview` состояния линии нет, `overview.py:129-136`) и `explain_disk(job_id)` — запрос к журналу по ключу диска после
  word-layout P5a. Приёмка `chain_status` включает вид «рецепт → кто кому шлёт» (правило Г3: graphify провода рецепта не видит).
  Ничего не убирать.
