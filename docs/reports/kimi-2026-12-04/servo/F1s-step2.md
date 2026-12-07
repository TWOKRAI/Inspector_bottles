# F1s — шаг 2: реализация (GREEN)

STATUS: DONE

## Что сделано

Реализация Д1-Д5, только файлы из списка FILES задания:

1. `Services/device_hub/spi.py` (Д1): в Protocol `DeviceDriver` — `safe_stop(self, deadline: float) ->
   dict | None` с Pre/Post в докстринге; `SAFE_STOP_CODES: Mapping[str, str]` (`MappingProxyType`, ровно четыре
   кода, описания дословно из задания); `Mapping` — в существующую строку `from collections.abc import ...`,
   `from types import MappingProxyType` — новая строка (stdlib); имя в «Public API» докстринга и в `__all__`.
2. `Services/device_hub/drivers/base.py` (Д2, Д4): умолчание `safe_stop(self, deadline) -> None`, не бросает,
   Pre/Post в докстринге; строка Д4 (мгновенный стоп нового вида — `stop`/`abort` из `PAUSE_OPS`, иное имя у
   `pause_action` -> `TypeError`) — в докстринге `safe_stop`, код не тронут.
3. `Services/device_hub/drivers/robot_driver_v2/park.py` (Д3): функция `safe_stop_via_park(call, current_seq,
   wait, deadline)` — логика шагов 0-5 задания (срок вышел — park не зовём; `accepted` -> ждём `seq`;
   `TEXT_PARKING` -> присоединение через `current_seq()`; иной отказ -> `refused`; итога нет -> `deadline`;
   `done` -> `{"status": "ok"}`; `failed` -> `park_failed` с `message = value["reason"] or ""`; исключение ->
   `error` + `logger.exception`). `import time` и `TEXT_PARKING` — в существующие блоки импорта; имя в
   «Public API» докстринга модуля и в `__all__`.
4. `Services/device_hub/drivers/robot_driver_v2/driver.py` (Д3): метод `safe_stop` (4 строки тела с докстрингом,
   в лимите 12) — передаёт `self.call`, `self.park_current_seq`, `self.park_wait`, `deadline`; единственное
   добавление импорта — имя `safe_stop_via_park` в существующую строку `from ...park import ParkMachine`.
5. `Services/device_hub/README.md` (Д5): в пункт про Protocol и умолчания базы добавлены `safe_stop` и
   `SAFE_STOP_CODES`.
6. Правка СВОЕГО теста (не слепого): `test_safe_stop_driver.py::
   test_real_driver_park_outlives_safe_stop_deadline_and_finishes` — первый вариант гонял тик с самого начала и
   ждал, что ход домой 80 мм займёт больше 0,5 с; на E2eRig park закончился за ~0,5 с и ответ был
   `{"status": "ok"}` — моё допущение о длительности хода неверно. Сценарий переделан детерминированно:
   `safe_stop(now + 0,5)` БЕЗ тика (park не кончается) -> код `deadline`, возврат ≤ `deadline + 0,3`; затем тик
   `pulse(drv.tick, 0.05)` и тот же `seq` доезжает до `done/moved`. Свойство то же: срок `safe_stop` park не
   прерывает, park переживает срок и доезжает.

Коммиты:
- `a673df90a` feat(device_hub): договор safe_stop(deadline) — SPI, база, робот v2
- (этот отчёт — следующим коммитом)

## Команды и вывод

GREEN (cwd — корень дерева `kimi-servo`, `PYTHONPATH` = корень дерева):

```
M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles
PYTHONPATH="$(pwd)" bash $M/scripts/machine_gate.sh light kimi-servo $M/.venv/Scripts/python.exe -m pytest -q \
  --tb=short Services/device_hub/tests/test_safe_stop_driver.py \
  Services/device_hub/tests/test_safe_stop_blind_acceptance.py Services/device_hub/tests/test_spi_contract.py
...
G3 unclosed roots: 0
G4 threads without scope path: 0
======================= 90 passed, 3 warnings in 8.40s ========================
```

ruff (есть в `.venv`):

```
$R check Services/device_hub/spi.py Services/device_hub/drivers/base.py \
  Services/device_hub/drivers/robot_driver_v2/driver.py Services/device_hub/drivers/robot_driver_v2/park.py \
  Services/device_hub/tests/test_safe_stop_driver.py Services/device_hub/tests/test_spi_contract.py
All checks passed!
$R format --check <те же шесть файлов>
6 files already formatted            # после `$R format` на park.py (переводы строк приложенного блока)
```

`git show --stat HEAD` — ровно 6 файлов из списка FILES (README.md, base.py, driver.py, park.py, spi.py,
test_safe_stop_driver.py); `git status --short` после коммита — пусто.

## Предсказано / наблюдено

Не применимо (матрица инъекций — шаг 3).

## Что истолковал сам, а не нашёл в задании

- Тексты `message` при `deadline` («срок safe_stop уже вышел» / «срок safe_stop вышел, park прибора идёт
  дальше») — свои: задание требует только непустой текст, тесты сверяют `code` и `status` (вердикт `cto`
  2026-12-05 §8).
- `safe_stop_via_park` размещена в конце `park.py` после класса `ParkMachine` — в задании место не указано.
- Переделка своего реального теста (п. 6 выше) — моё решение по наблюдаемому поведению E2eRig; слепой файл не
  тронут.

## Что осталось открытым / ненадёжно

- `reply["seq"]` и `value["state"]` / `value["reason"]` берутся прямой индексацией: ответ `call` без ключа `seq`
  при `accepted: True` или терминал без `state` упадут в ветку `except` -> код `error` (не `refused`). Задание
  этого входа не описывает; поведение выбрано мной (исключение — «прервало исключение драйвера»).
- «Небольшой запас» возврата после `deadline` числом в задании не задан; слепая приёмка проверяет
  `deadline + 0,3 с`, реализация возвращается сразу после `wait` (запас = накладные расходы одного вызова).
- Тест `test_deadline_equal_now_...` проверяет границу косвенно (см. отчёт шага 1).

## Вопросы проверяющему

- Нет новых; вопрос про регистр трейлера `Layer:` из отчёта шага 1 в силе.
