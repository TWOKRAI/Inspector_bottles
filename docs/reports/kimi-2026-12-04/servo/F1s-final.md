# F1s — итог: договор драйвера `safe_stop(deadline)`

STATUS: DONE

## Что сделано

Договор `safe_stop(deadline) -> dict | None` набран по DESIGN лида (Д1-Д5), только файлы из списка FILES:

- `Services/device_hub/spi.py` — член Protocol `DeviceDriver.safe_stop` с Pre/Post; `SAFE_STOP_CODES`
  (`MappingProxyType`, ровно 4 кода, описания дословно); импорты stdlib; имя в «Public API» и `__all__`.
- `Services/device_hub/drivers/base.py` — умолчание `safe_stop -> None`, не бросает; строка Д4 в докстринге.
- `Services/device_hub/drivers/robot_driver_v2/park.py` — `safe_stop_via_park(call, current_seq, wait,
  deadline)`: шаг 0 (срок вышел — park не зовём), зажим срока park в 1..60 с, присоединение по `TEXT_PARKING`
  через `current_seq()`, ожидание итога до `deadline`, четыре кода ответа, `except` -> `error` + лог.
- `Services/device_hub/drivers/robot_driver_v2/driver.py` — метод `safe_stop` (4 строки), импорт имени в
  существующую строку.
- `Services/device_hub/README.md` — Д5.
- Тесты: `test_safe_stop_driver.py` (мои, 9 функций: failed на присоединении, исключения `current_seq`/`wait`,
  граница `deadline == now`, уже закрытый park, гонка двух входов, повторный вход, настоящий драйвер «park
  пережил срок»); `test_spi_contract.py` — `"safe_stop"` в `test_protocol_member_list`.
- Слепая приёмка `test_safe_stop_blind_acceptance.py` не правилась.

Коммиты ветки `feat/kimi-servo` поверх `d7c57c454` (слепая приёмка):

| Хеш | Тема |
|---|---|
| `f2b639061` | test(device_hub): hazard-тесты safe_stop до реализации (красные) |
| `f972fff8d` | docs(device_hub): отчёт F1s шаг 1 — чтение и красные |
| `a673df90a` | feat(device_hub): договор safe_stop(deadline) — SPI, база, робот v2 |
| `67b960810` | docs(device_hub): отчёт F1s шаг 2 — реализация (GREEN) |
| `03d1be4d8` | docs(device_hub): предсказания инъекций F1s до прогона |
| `10ebd3828` | docs(device_hub): матрица инъекций F1s — 13 прогонов, находки |

Отчёты шагов: `docs/reports/kimi-2026-12-04/servo/F1s-step1.md`, `F1s-step2.md`, `F1s-step3.md`,
`F1s-predictions.md`. Логи матрицы: `docs/reports/kimi-2026-12-04/servo/logs/f1s-inj-01..13.txt` — **на диске,
не в git**: каталог `**/logs/` в `.gitignore` (строка 56), насильно не добавлял.

## Команды дословно (воспроизведение)

Окружение: Python `D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe`;
cwd — корень дерева `kimi-servo`; `PYTHONPATH` = корень дерева (проверено: `import Services.device_hub` ->
путь внутри `kimi-servo`).

Красные до реализации:

```
M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles
PYTHONPATH="$(pwd)" bash $M/scripts/machine_gate.sh light kimi-servo $M/.venv/Scripts/python.exe -m pytest -q \
  --tb=line Services/device_hub/tests/test_safe_stop_blind_acceptance.py
======================= 23 failed, 2 warnings in 12.30s =======================

PYTHONPATH="$(pwd)" bash $M/scripts/machine_gate.sh light kimi-servo $M/.venv/Scripts/python.exe -m pytest -q \
  --tb=line Services/device_hub/tests/test_safe_stop_driver.py Services/device_hub/tests/test_spi_contract.py
======================= 10 failed, 57 passed, 2 warnings in 8.53s =======================
```

Причины красных до реализации: `ImportError: safe_stop_via_park`, `AttributeError: ... 'safe_stop'`,
`test_protocol_member_list` (нет `"safe_stop"` в Protocol) — то есть «нет метода, нет таблицы кодов, нет
функции», не ошибки самих тестов.

Зелёные после реализации (и контроль после матрицы инъекций):

```
PYTHONPATH="$(pwd)" bash $M/scripts/machine_gate.sh light kimi-servo $M/.venv/Scripts/python.exe -m pytest -q \
  --tb=short Services/device_hub/tests/test_safe_stop_driver.py \
  Services/device_hub/tests/test_safe_stop_blind_acceptance.py Services/device_hub/tests/test_spi_contract.py
======================= 90 passed, 3 warnings in 7.18s ========================
```

ruff на изменённых файлах: `ruff check` — `All checks passed!`; `ruff format --check` — `6 files already
formatted` (после одного прогона `ruff format` на `park.py`).

## Таблица инъекций (предсказано / наблюдено)

Подробно — `F1s-step3.md`; логи `f1s-inj-*.txt` содержат `collected 90 items` и списки FAILED. Кратко:

| ID | Инъекция | Совпало |
|---|---|---|
| I1 | ожидание без срока | да (4 = 4) |
| I2 | нет ветки TEXT_PARKING | красных 9 > 8 предсказанных (находка 1) |
| I3 | нет min(60,…) | красных 2 > 1 (находка 2) |
| I4 | нет max(1,…) | красных 3 > 1 (находка 3) |
| I5 | нет шага 0 | да (3 = 3) |
| I6 | except только KeyError | да (4 = 4) |
| I7 | код refused подменён | да (2 = 2) |
| I8 | нет safe_stop в Protocol | да (2 = 2) |
| I9 | message failed не из reason | да (3 = 3) |
| I10 | seq из reply, не current_seq | красных 7 > 6 (находка 4) |
| I11 | лишний ключ в `{"status": "ok"}` | да (6 = 6) |
| I12 | описание кода изменено | да (2 = 2) |
| I13 | `<=` -> `<` на шаге 0 | красный 1 > 0 предсказанных (находка 5) |

Все 13 инъекций пойманы хотя бы одним предсказанным тестом; несовпадения — только «красных больше, чем
предсказано» (пересечения сценариев и грубые часы, см. находки в F1s-step3.md). Предсказания не правились.

## Что осталось открытым / ненадёжно

- `time.monotonic()` на этой машине — `GetTickCount64()`, разрешение 15,625 мс: сроки квантуются тиком; окно
  «deadline == now» реально шириной до одного тика (внутри тика шаг 0 отвечает «срок вышел»). Это же делает
  замену `<=` на `<` видимой тестом — случайно полезная особенность, на другой машине с QPC тест I13 может не
  различать операторы.
- `deadline = NaN` не покрыт критериями: функция зовёт park со сроком 1,0 с (`max(1, nan)` -> 1), ждёт 0,0 с и
  отвечает по итогу `wait`; наружу не бросает. Записано как наблюдение, поведение не утверждено лидом.
- Ответ `call` с `accepted: True`, но без ключа `seq`, и терминал `failed` без ключа `reason` падают в код
  `error` (KeyError внутри, наружу не бросает) — мой выбор, в задании эти входы не описаны.
- «Небольшой запас» возврата после `deadline` числом не задан; слепая приёмка проверяет `deadline + 0,3 с`,
  мой реальный тест — тоже 0,3 с.
- Логи матрицы на диске, но вне git (`.gitignore: **/logs/`).
- Хук коммита на каждом коммите предупреждал: `Layer: Services` нет в списке (разрешено строчное `services`);
  коммиты проходили, трейлер оставлен как в промте.

## Вопросы проверяющему

1. Оставить трейлер `Layer: Services` (как в промте) или дальше писать строчным `services`?
2. Поведение при `deadline = NaN` (park со сроком 1,0 с, ожидание 0) — оставить как есть или считать вход
   недопустимым (вернуть `deadline`-код без вызова park)? Критерии молчат.
3. Логи инъекций нужны в git (добавить с `-f` / исключением в `.gitignore`) или достаточно на диске?

СТОП. Дальше — только по слову проверяющего.
