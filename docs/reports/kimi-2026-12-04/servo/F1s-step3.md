# F1s — шаг 3: матрица инъекций

STATUS: DONE

## Что сделано

1. Предсказания записаны ДО единого прогона инъекций и закоммичены: `03d1be4d8`
   (`docs/reports/kimi-2026-12-04/servo/F1s-predictions.md`, 13 инъекций I1-I13). После прогонов не правились.
2. Каждая инъекция — патч точной подстановкой (скрипт-подстановщик, контроль «ровно одно вхождение»), прогон
   целевых файлов без `-k`, откат патча `git checkout -- <свой файл>`. Логи —
   `docs/reports/kimi-2026-12-04/servo/logs/f1s-inj-01.txt` … `f1s-inj-13.txt` (в каждом: команда дословно,
   `collected 90 items`, список FAILED, `pytest exit=`).
3. После матрицы — контрольный прогон базы и `git status --short` (чисто).

Команда прогона каждой инъекции (cwd — корень дерева `kimi-servo`, `PYTHONPATH` = корень дерева):

```
M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles
PYTHONPATH="$(pwd)" bash $M/scripts/machine_gate.sh light kimi-servo $M/.venv/Scripts/python.exe -m pytest \
  --tb=no -rf Services/device_hub/tests/test_safe_stop_driver.py \
  Services/device_hub/tests/test_safe_stop_blind_acceptance.py Services/device_hub/tests/test_spi_contract.py
```

Контроль базы после матрицы (та же команда с `-q --tb=short`):

```
======================= 90 passed, 3 warnings in 7.18s ========================
```

## Таблица «предсказано / наблюдено / совпало»

Имена сокращены: `bl:` — `test_safe_stop_blind_acceptance.py`, `мой:` — `test_safe_stop_driver.py`,
`spi:` — `test_spi_contract.py`.

| ID | Предсказано красных | Наблюдено красных | Совпало |
|---|---|---|---|
| I1 (ожидание без срока) | 4: bl `wait_timeout...[own_park, operator_park]`, bl `real_..._returns_by_deadline...`, мой `real_..._outlives...` | те же 4 | да (и `no_terminal_by_deadline` зелёный, как предсказано) |
| I2 (нет ветки TEXT_PARKING) | 8: bl `refusal_already_parking...`, bl `real_..._joins_operator_park...`, мои `joined_park_failed...[2]`, `current_seq_exception...`, `wait_exception_of_joined...`, `join_already_finished...`, `two_concurrent...` | 9: предсказанные 8 + bl `wait_timeout...[operator_park]` | **нет** — находка 1 |
| I3 (нет min(60,…)) | 1: bl `park_timeout..._clamped[clamped_up]` | 2: + bl `accepted_park_with_done_terminal...` | **нет** — находка 2 |
| I4 (нет max(1,…)) | 1: bl `park_timeout..._clamped[clamped_down]` | 3: + bl `real_..._returns_by_deadline...`, мой `real_..._outlives...` | **нет** — находка 3 |
| I5 (нет шага 0) | 3: bl `past_deadline...[2]`, мой `deadline_equal_now...` | те же 3 | да |
| I6 (except только KeyError) | 4: bl `exception_in_call_or_wait[call, wait]`, мои `current_seq_exception...`, `wait_exception_of_joined...` | те же 4 | да |
| I7 (код refused подменён) | 2: bl `refusal_other_than_already_parking[stopping, not_connected]` | те же 2 | да |
| I8 (нет safe_stop в Protocol) | 2: spi `test_protocol_member_list`, bl `..._protocol_declares_safe_stop...` | те же 2 | да |
| I9 (message failed не из reason) | 3: мои `joined_park_failed...[2]`, bl `terminal_outcome[terminal_failed]` | те же 3 | да |
| I10 (seq из reply, не current_seq) | 6: bl `refusal_already_parking...`, мои `joined_park_failed...[2]`, `current_seq_exception...`, `join_already_finished...`, `two_concurrent...` | 7: + bl `real_..._joins_operator_park...` | **нет** — находка 4 |
| I11 (лишний ключ в ok) | 6: bl `accepted_park...`, bl `refusal_already_parking...`, bl `real_..._joins...`, мои `join_already_finished...`, `two_concurrent...`, `second_entry...` | те же 6 | да |
| I12 (описание кода изменено) | 2: bl `codes_are_the_four...`, bl `codes_fit_health...` | те же 2 | да |
| I13 (`<=` -> `<` на шаге 0) | 0 (предсказал «недоступно тестам») | 1: мой `deadline_equal_now...` | **нет** — находка 5 |

Итого: 8 из 13 совпали точно; 5 несовпадений — во всех красных БОЛЬШЕ, чем предсказано; ни одна инъекция не
осталась непойманной, все предсказанные тесты покраснели. Дополнительно подтверждены предсказанные ЗЕЛЁНЫЕ:
I1 — `no_terminal_by_deadline`; I2 — `refusal_other_than_already_parking[оба]`; I3 — `[clamped_down]`;
I4 — `[clamped_up]`; I10 — мой `wait_exception_of_joined...`.

## Находки (предсказания не правились)

1. **I2, лишний красный bl `test_wait_timeout_does_not_exceed_remaining_time[operator_park]`.** Его ветка
   «operator_park» отвечает `TEXT_PARKING`: без ветки присоединения функция уходит в `refused` до `wait`, а тест
   ждёт непустой `probe.waits`. Не учёл, что этот параметр тоже проходит через отказ «уже идёт».
2. **I3, лишний красный bl `test_accepted_park_with_done_terminal_gives_ok_after_one_park_call`.** Тест зовёт
   функцию со сроком 100 с и проверяет `calls == [("park", {"timeout_s": 60.0})]` — то есть тоже фиксирует
   верхнюю границу, не только `park_timeout..._clamped`. Не учёл этот дубль проверки.
3. **I4, лишние красные двух реальных тестов.** Без `max(1,…)` при сроке 0,5 с в `call("park")` уходит
   `timeout_s ≈ 0,5`, а настоящий драйвер отказывает срок вне 1..60 с (`_PARK_TIMEOUT_MIN_S`,
   `ops.py:_park_timeout`) текстом `TEXT_BAD_ARGS` → код `refused` вместо `deadline`. Нижняя граница зажима
   подтверждена не только пробой, но и настоящим драйвером — свойство ловится двумя независимыми путями.
4. **I10, лишний красный bl `test_real_driver_safe_stop_joins_operator_park_and_finishes_it_once`.** С
   `seq = reply.get("seq")` в отказе «уже идёт» ключа нет → `wait(None)` → `None` → `deadline` вместо `ok`.
   Реальный тест тоже проходит путь присоединения — упустил его из списка.
5. **I13, покраснение при предсказании «все зелёные».** На этой машине `time.monotonic()` — `GetTickCount64()`,
   разрешение 15,625 мс (`time.get_clock_info('monotonic')`:
   `implementation='GetTickCount64()', resolution=0.015625`; 1000 подряд вызовов дали 1000 одинаковых значений,
   `perf_counter` — QPC, 1e-7). Поэтому `deadline == now` в моём тесте — настоящее равенство внутри тика, и
   замена `<=` на `<` видна: park зовётся с `timeout_s = 1,0` (вывод прогона: `AssertionError:
   [('park', {'timeout_s': 1.0})]`). Свойство «срок на границе — park не зовём» ловится тестом — лучше, чем
   предсказано. Побочное наблюдение: грубые часы делают окно «ровно равно» шириной до 15,6 мс — при
   `deadline` внутри текущего тика шаг 0 срабатывает как «срок вышел».

## Проверки публичного API за пределами спеки (входы, которых нет в приёмке)

Команда: прямой вызов `safe_stop_via_park` на подставных вызываемых (PYTHONPATH = корень дерева), вывод дословно:

```
wait вернул не-dict ("не словарь"):  {'status': 'error', 'code': 'device.safe_stop.error',
                                      'message': "TypeError: string indices must be integers, not 'str'"}
deadline = NaN:                      {'status': 'ok'}   (park позван с {'timeout_s': 1.0}, ожидание 0,0)
reply без ключа message:             {'status': 'error', 'code': 'device.safe_stop.refused', 'message': 'None'}
reply accepted без ключа seq:        {'status': 'error', 'code': 'device.safe_stop.error', 'message': "KeyError: 'seq'"}
терминал failed без ключа reason:    {'status': 'error', 'code': 'device.safe_stop.error', 'message': "KeyError: 'reason'"}
```

Обещание «не бросает» держится на всех пяти входах (исключения — в лог `logger.exception`, наружу dict).
Открытое наблюдение: `deadline = NaN` критериями не покрыт; поведение — park вызывается со сроком 1,0 с
(`max(1, nan)` даёт 1), ожидание 0,0 с, ответ по итогу `wait`. Наружу не бросает, но «возврат не позже
deadline» для NaN бессмысленно — записано в открытые.

## Что осталось открытым / ненадёжно

- Грубые `time.monotonic()` (15,6 мс) на этой машине: все сроки в тестах квантуются тиком; утверждения вида
  «возврат не позже deadline + 0,3» имеют запас, но точность измерения срока — не лучше тика.
- Инъекции I2/I3/I4/I10 пойманы большим числом тестов, чем предсказано: защита сильнее ожидания, но мои
  предсказания недоучли пересечения сценариев (см. находки 1-4).
- Логи инъекций содержат прогон целиком; предсказания не редактировались (коммит `03d1be4d8` до прогонов).

## Вопросы проверяющему

- Нет новых; вопрос про регистр `Layer:` в силе.
