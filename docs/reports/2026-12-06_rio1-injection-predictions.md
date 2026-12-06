# RIO1: предсказания инъекций (до прогона матрицы)

Исполнитель. Матрица НЕ гонялась: её гонят в окне heavy по запросу лида. Предсказания — чтением кода, не прогоном.
Файлы набора: `test_rio1_blind_acceptance.py` (слепой, «L…»), `test_robot_io_hub_busy.py` (хазарды, «Z-…»), для
останова ещё `test_stop_accounting_{blind,hazards}.py` (путь журнала). Хазарды: Z-vanish (исчезающий клиент),
Z-full (process в полную очередь), Z-shut2 (shutdown дважды), Z-shut-pause, Z-stop-pause, Z-return-label,
Z-limit-up (лимит поднят на ходу), Z-bounds (границы регистра).

Прогонщик: `C:/Users/INNOTECH/AppData/Local/Temp/claude/s/768912036114/scratchpad/rio1/inj.py` (`check` / `apply <id>` /
`revert`, бэкап в `inj_backup/`, подстановка ровно одного вхождения; `check` без прогона тестов подтвердил: все 22
якоря встречаются по одному разу в коммите реализации) и `rio1-matrix.sh <id>…` (heavy-окно сессии `claude-rio1-dev`,
revert в `trap`). Тесты в матрице: оба файла RIO1 и два файла останова.

## Таблица лида (поправки исполнителя после чтения собственного кода)

| id | Инъекция | Красные строки (предсказание) |
|---|---|---|
| I1 | задание — в хвост очереди после ожидания (счёт повторов при этом обнуляется на новом проходе) | L1, L2 (последовательность, пауза, queue_len), L3б, L6, L7, L9, проводка; Z-vanish (новый проход читает `_client`), Z-full. L10, L11 возможно зелёные: ожидание цело |
| I2 | `pop` `_command`/`_label` внутри цикла (на повторе уйдёт `robot_enqueue_job`) | L2 (команда повторов), L3а, L3б, L10, L11, L14 (подпись потери), Z-return-label |
| I3 | повторять `preempted` | L4 (счётчики, инцидент, state), сторож L4 |
| I4 | счёт повторов — поле экземпляра без обнуления | L6 (оба); L7/L5 зелёные (одно задание) |
| I5 | повторять срок (код `None`) | L8 и сторож L8; L12 и L13 зелёные |
| I6 | не проверять `pause_event` в ожидании | L9; Z-stop-pause и Z-shut-pause зелёные (их выход идёт по stop/_closed) |
| I7 | не проверять `stop_event` в ожидании (только `_closed`) | L10 (выход ≈0,15 с после stop, третий запрос), Z-stop-pause (цикл крутится, поток не выходит), Z-return-label |
| I8 | не проверять `_closed` в ожидании | L11, Z-shut2, Z-shut-pause (запросы после shutdown) |
| I9 | повторять любой отказ | L4 (+сторож), L8 (+сторож), L12 (+сторож); L13 зелёный (исключение ловится выше) |
| I10 | пауза 1 с вместо 0,2 с | L2 (`dt ≤ 0,7`), L7 (оба), L9 (2-й запрос через 0,5 с после снятия); L10, L3б, проводка зелёные |
| I11 | умолчание 10 вместо 25 | L7 (оба), `test_l7_register_default_limit…` |
| I12 | повтор считается в `hub_errors` | L2 («не растут»), L6, L7, L10, L11, L14, Z-limit-up |
| I13 | лимит 0 читается как умолчание (`or 25`) | L5 (+сторож), L14 (поправка: лид называл только L5) |
| I14 | убрать `jobs_preempted`/`hub_busy_retries` из payload | L2 (оба state-теста), L4 (state) |
| I15 | публиковать state на каждом повторе | L2 (оба state-теста: публикаций 5, не 2) |
| I16 | лимит читается один раз на задание | L14, Z-limit-up |
| I17 | ловить исключение из `request` и повторять | L13 (+сторож) |

## Свои инъекции под хазард-тесты

| id | Инъекция | Красные строки (предсказание) |
|---|---|---|
| H1 | `self._client.request` вместо локальной `client` | Z-vanish (AttributeError в потоке воркера); S6 в `test_stop_accounting_blind.py` (по чтению) |
| H2 | снять `_in_flight` на каждом повторе | L11 (нет `in_flight_at_stop`), Z-shut2 |
| H3 | потеря при останове не считается (`_count_dropped` убран) | L10, L11, Z-shut2, Z-shut-pause, Z-stop-pause, Z-return-label |
| H4 | подпись потери при останове из `job`, не из локальной `label` | L10, L11, Z-shut-pause, Z-stop-pause, Z-return-label (подпись `robot_enqueue_job`) |
| H6 | ожидание `time.sleep(0,2)` до цикла вместо срезов | L10 (выход ≈0,15 с); Z-stop-pause на границе 0,1 с (может мигать); L9, L11 зелёные (после сна цикл ещё проверяет паузу и `_closed`) |

## Не покрыто инъекциями (честно)

- Границы регистра (Z-bounds) краснит только правка `min`/`max` в `registers.py`; такой инъекции в списке нет.
- `info` «≈0,2 с на повтор» и `readonly=True` счётчиков тестами не проверены.
- Окно гонки «`shutdown` после проверки `_stopping`, до `request`» (запрос уходит один раз после `shutdown`) не
  воспроизводится тестом: сужение невозможно без замка на время запроса.

## Круг 2 (ревью concurrency): предсказания ДО прогона

Новые тесты в `test_robot_io_hub_busy.py`: Z-real-busy и Z-real-preempted (настоящий `DeviceHubClient` и конверт формы
`reply_to_request`), Z-count-stop (повтор, прерванный остановом, не растит `hub_busy_retries`), Z-fields (инцидент
`preempted` несёт `device_id`, `hub_message`, `job`), Z-recover-preempted (после `preempted` следующий `ok` не пишет
«hub восстановлен») с контролем Z-recover-control (после обычного отказа пишет один раз), Z-meta-info (`info` лимита) и
Z-meta-readonly (счётчики `hub_busy_retries`, `jobs_preempted` — `readonly=True`). Прогон — только `test_robot_io_hub_busy.py`.

| id | Инъекция | Красные строки (предсказание) |
|---|---|---|
| I18 | `client.py`: `_normalize_response` не разворачивает `result` в ответ (`{"status": "error", "message": ...}` без `{**detail}`) | Z-real-busy (запросов 1, `hub_errors` 1), Z-real-preempted (`jobs_preempted` 0, `hub_errors` 1). Остальные тесты набора зелёные: они кормят плагин готовым словарём; в этом слепое пятно |
| I19 | `hub_busy_retries += 1` до ожидания, а не после | Z-count-stop (счёт 1, ожидается 0); остальные зелёные |
| I20 | в вызове `report_error` по `preempted` убрать `hub_message` | Z-fields |
| I21 | в вызове `report_error` по `preempted` подпись `job=command` вместо `job=label` | Z-fields (при подписи укладки `job` станет `robot_enqueue_job`) |
| I22 | после `preempted` взвести `_last_was_error = True` | Z-recover-preempted; контроль Z-recover-control зелёный |
| I23 | `registers.py`: убрать «≈0,2 с на повтор» из `info` | Z-meta-info |
| I24 | `hub_busy_retries`: `readonly=False` | Z-meta-readonly[hub_busy_retries] |
| I25 | `jobs_preempted`: `readonly=False` | Z-meta-readonly[jobs_preempted] |

Наблюдено (шлюз light, только `test_robot_io_hub_busy.py`, по одной инъекции, после каждой revert; дерево продуктового
кода чистое): все восемь совпали с предсказанием. I18 — красные ровно Z-real-busy и Z-real-preempted (18 из 20 зелёные,
то есть слепой файл и остальные хазарды этой поломки клиента не видят); I19 — Z-count-stop; I20 и I21 — Z-fields;
I22 — Z-recover-preempted (контроль Z-recover-control зелёный); I23 — Z-meta-info; I24 — Z-meta-readonly[hub_busy_retries];
I25 — Z-meta-readonly[jobs_preempted]. Расхождений предсказано/наблюдено нет.
