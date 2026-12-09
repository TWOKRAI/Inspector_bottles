# F1s — шаг 1: чтение и красные

STATUS: DONE

## Что сделано

1. Прочитаны `F1s.md` (дерево `review-servo-f1`, ветка `docs/servo-review`), `design.md` §8в, образцы
   (`manager.py:_park_all` строки 825-925, `test_robot_v2_park_all.py:430-499`), `DECISIONS.md` (ADR-PH-005,
   ADR-PH-006), `park.py`, `driver.py`, `spi.py`, `drivers/base.py`, `texts.py`.
2. Шаг 0 задания перепроверен по дереву `kimi-servo` — расходится ли с кодом: **нет, сходится**:
   - `ParkMachine` отдаёт итог по `seq` через `wait_terminal(seq, timeout_s)` (`park.py:147`): ждёт на
     `Condition` под `_mlock` не дольше `timeout_s` реального времени, хранит 8 последних терминалов, терминал,
     записанный до вызова, возвращается сразу; терминал — `{"state": "done"|"failed", "step", "reason", ...}`;
   - драйвер: `park_wait` (`driver.py:904`) -> `ParkMachine.wait_terminal`; номер идущего park —
     `park_current_seq` (`driver.py:894`) -> `RobotState.park_view().seq`;
   - у v1 (`robot_driver.py`) слова «park» нет — `grep -i park Services/device_hub/drivers/robot_driver.py` пуст;
     `safe_stop` у v1 остаётся базовым `None`, v1 не правится.
3. Слепой файл `test_safe_stop_blind_acceptance.py` есть в ветке (коммит `d7c57c454`) и КРАСНЫЙ по правильной
   причине: 23 failed — `ImportError: safe_stop_via_park` (подставные вызываемые), `AttributeError: ... no
   attribute 'safe_stop'` (база, v1, настоящий драйвер), `AttributeError: module spi ... SAFE_STOP_CODES` /
   отсутствие члена Protocol (контракт). Ошибок самих тестов не видно.
4. Свои тесты — `Services/device_hub/tests/test_safe_stop_driver.py` (новый, 9 функций, 10 случаев; то, чего
   слепой файл не покрывает): failed-терминал на пути присоединения (в т.ч. `reason: None` -> пустой `message`),
   исключение из `current_seq`, исключение из `wait` присоединённого park, граница `deadline == now` (park не
   зовём), присоединение к уже закрытому park, гонка двух одновременных `safe_stop`, повторный вход после `done`
   (новый park, новый `seq`), настоящий `RobotDriverV2`: ход домой дольше срока `safe_stop`.
5. `test_spi_contract.py::test_protocol_member_list` — вписано `"safe_stop"` после `"set_degraded"` (красный до
   реализации).

Коммиты:
- `f2b639061` test(device_hub): hazard-тесты safe_stop до реализации (красные)
- (этот отчёт — следующим коммитом)

## Команды и вывод

Окружение: Python `D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.venv/Scripts/python.exe`,
`PYTHONPATH` = корень дерева `kimi-servo`. Проверка пути (cwd — корень дерева):

```
PYTHONPATH="$(pwd)" $M/.venv/Scripts/python.exe -c "import Services.device_hub as m; print(m.__file__)"
D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\kimi-servo\Services\device_hub\__init__.py
```

Красные слепой приёмки (до реализации):

```
M=d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles
PYTHONPATH="$(pwd)" bash $M/scripts/machine_gate.sh light kimi-servo $M/.venv/Scripts/python.exe -m pytest -q \
  --tb=line Services/device_hub/tests/test_safe_stop_blind_acceptance.py
...
E   AttributeError: '_Spy' object has no attribute 'safe_stop'
======================= 23 failed, 2 warnings in 12.30s =======================
```

Красные своих тестов и правки Protocol (до реализации):

```
PYTHONPATH="$(pwd)" bash $M/scripts/machine_gate.sh light kimi-servo $M/.venv/Scripts/python.exe -m pytest -q \
  --tb=line Services/device_hub/tests/test_safe_stop_driver.py Services/device_hub/tests/test_spi_contract.py
...
======================= 10 failed, 57 passed, 2 warnings in 8.53s =======================
```

Причины падения своих тестов (точечный прогон трёх представителей):

```
E   ImportError: cannot import name 'safe_stop_via_park' from 'Services.device_hub.drivers.robot_driver_v2.park'
E   AttributeError: 'RobotDriverV2' object has no attribute 'safe_stop'
E   AssertionError: assert {'OP_SPECS', ...} == {'OP_SPECS', ...}   # test_protocol_member_list: нет "safe_stop"
```

`git status --short` после коммита — пусто (pre-commit ничего не откатил; `git show --stat HEAD` — ровно два
файла: `test_safe_stop_driver.py` (+338), `test_spi_contract.py` (+1)).

## Что истолковал сам, а не нашёл в задании

- В гонке двух входов ожидание `timeout_s` у `call("park")` проверяю неравенством `0 < timeout_s <= 30.0`, а не
  литералом: остаток до срока считается в момент вызова и чуть меньше 30,0 с (у слепого файла литералы только у
  зажатых границ 1,0 и 60,0).
- «park с ходом домой дольше срока» делаю на настоящем драйвере так: робот уведён из дома (`jog_step` dx 80,
  как `_off_home` в `test_robot_v2_park_all.py:460-465`), `safe_stop(now + 0,5)` под тиком `pulse(drv.tick,
  0.05)`; часы драйвера — `FakeClock` (стоят), поэтому сам park своим сроком не истекает и доезжает после
  возврата `safe_stop` — проверяю `park_wait(seq, 30.0)` -> `done/moved`.
- Сценарий «без тика» слепого файла: park начинает сам `safe_stop` — принято как данность (так записано в
  промте), свои тесты этому не противоречат.

## Что осталось открытым / ненадёжно

- Тест `test_deadline_equal_now_is_already_late_and_park_not_called` передаёт `deadline = time.monotonic()`:
  между вычислением и проверкой в реализации проходят микросекунды, поэтому случай «ровно равно» на деле
  «чуть меньше»; свойства это проверяет (шаг 0 — `deadline <= now`), но именно равенство в момент проверки не
  гарантировано.
- Реальный тест «park дольше срока» опирается на то, что ход домой 80 мм занимает заметно больше 0,5 с
  реального времени на этом стенде-заглушке; если E2eRig когда-нибудь станет мгновенным, тест перестанет
  проверять ветку срока (упадёт в `ok`) — это будет видно по покраснению, не молчаливой потере.
- Хук коммита предупредил: `Layer: Services` нет в списке (разрешено строчное `services`); коммит прошёл,
  это только предупреждение. В промте оставлено `Layer: Services` — оставляю как в промте.

## Вопросы проверяющему

- Нужен ли строчный регистр трейлера (`Layer: services`) в следующих коммитах, или оставить `Layer: Services`
  по промту?
