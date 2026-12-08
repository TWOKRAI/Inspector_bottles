# F1s, круг 2 — `safe_stop` после ревью

STATUS: DONE (СТОП, дальше — проверяющий)

Исполнитель круга 2 — Claude (developer): внешний исполнитель остановился на начале шага 1. Его незакоммиченный
докстринг тестового файла сохранён и дополнен.

## Что изменено

- `park.py`, `safe_stop_via_park`:
  - `reply = call("park", {})` — срок park свой (Р1);
  - шаг 0: `if not deadline > time.monotonic():` (Р3);
  - `value = wait(seq, min(60.0, max(0.0, deadline - time.monotonic())))`, остаток считается после приёма (Р4).
- Докстринги `park.py`, `spi.py`, `drivers/base.py` и строка в README: возврат не позже `deadline` плюс время приёма
  park; приём синхронный и сроком не ограничен; общий срок держит вызывающий (Р2). Потока внутри `safe_stop` нет.
- `driver.py` не менялся: его докстринг не обещает возврат к сроку.
- `test_safe_stop_driver.py`:
  - вакуумный тест на `FakeClock` заменён тестом на настоящих часах;
  - новые тесты: порядок `current_seq` / `call`; остаток после приёма; `NaN`, `-inf`, `+inf`, `1e12`;
    присоединение ко второму park настоящего драйвера;
  - гонка переписана: барьер внутри `wait`, разные `seq`, новое имя
    `test_two_overlapping_safe_stops_each_get_the_terminal_of_own_seq`;
  - проверка `timeout_s` в аргументах `park` убрана.

Слепой файл, `test_no_private_driver_state.py`, `manager.py`, `plugin.py`, `ops.py`, `system.yaml` не менялись.
Новых тестовых файлов нет.

## Коммиты

| Хеш | Тема |
|---|---|
| `38ecc2db9` | test(device_hub): F1s круг 2 — красные тесты под Р1-Р4 |
| `97512e2a4` | fix(device_hub): safe_stop не отнимает у park его срок (F1s круг 2) |
| `028c48349` | docs(device_hub): предсказания инъекций F1s круг 2 до прогона |

Этот отчёт и логи инъекций — следующим коммитом.

## Прогоны

Команда (из корня дерева):

```
PYTHONUTF8=1 PYTHONPATH="$(pwd -W)" bash $M/scripts/machine_gate.sh light claude-servo-f1s \
  $M/.venv/Scripts/python.exe -m pytest --tb=short -rf -p no:cacheprovider <файлы>
```

Импорт из этого же каталога:

```
D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\kimi-servo\multiprocess_framework\__init__.py
D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\kimi-servo\Services\device_hub\__init__.py
```

| Прогон | Файлы | Итог | Лог (`logs/`) |
|---|---|---|---|
| RED, код `90773f6bf` | два файла `safe_stop` | 39 собрано: 7 failed, 32 passed | `f1s-fix1-red.txt` |
| GREEN | восемь файлов (ниже) | 172 passed за 115,09 с | `f1s-fix1-green.txt` |
| контроль после инъекций | два файла `safe_stop` | 39 passed | `f1s-fix1-control.txt` |

Восемь файлов GREEN: `test_safe_stop_driver.py`, `test_safe_stop_blind_acceptance.py`, `test_spi_contract.py`,
`test_no_private_driver_state.py`, `test_robot_v2_park_acceptance.py`, `test_robot_v2_park_all.py`,
`test_robot_v2_park_state.py`, `test_robot_v2_park_tick.py`.

`ruff check` по `park.py`, `spi.py`, `base.py`, `test_safe_stop_driver.py`: `All checks passed!`;
`ruff format --check`: `4 files already formatted`.

### Красные до правки кода

| Тест | Причина |
|---|---|
| `test_real_clock_park_outlives_safe_stop_deadline_and_finishes` | park кончился `failed`, `reason: 'срок вышел'`, `elapsed_s: 2.125` |
| `test_nan_and_minus_inf_deadline_do_not_call_park[nan]` | park позван: `[('park', {'timeout_s': 1.0})]` |
| `test_huge_deadline_waits_not_longer_than_60_seconds[plus_inf]` | в `wait` ушло `inf` |
| `test_huge_deadline_waits_not_longer_than_60_seconds[1e12]` | в `wait` ушло `999999998072.422` |
| слепой `test_accepted_park_with_done_terminal_gives_ok_after_one_park_call` | в `park` ушло `{'timeout_s': 60.0}` |
| слепой `test_park_keeps_its_own_timeout_whatever_the_deadline[long_deadline]` | аргументы `park` не пустые |
| слепой `test_park_keeps_its_own_timeout_whatever_the_deadline[short_deadline]` | аргументы `park` не пустые |

Зелёными на старом коде были: порядок `current_seq`, остаток после приёма, `-inf`, присоединение ко второму park,
гонка. Это сторожа свойств, которые старый код уже держал. Их силу показывают только инъекции b, c, d (порядок,
остаток, присоединение). Для `-inf` и гонки своей инъекции в этом круге нет.

## Инъекции: предсказано / наблюдено

Предсказания — `F1s-fix1-predictions.md`, коммит `028c48349`, до первого прогона. Каждая инъекция — отдельный прогон
обоих файлов `safe_stop` без `-k`, во всех шести `collected 39 items`. Дифф инъекции стоит в начале её лога
(`logs/f1s-fix1-inj-<буква>.txt`).

| Инъекция | Предсказано красных | Наблюдено | Совпало |
|---|---|---|---|
| a) `park` снова получает зажатый остаток | слепые `accepted_park...`, `park_keeps_its_own_timeout[long, short]`, мой на настоящих часах; своих тестов на пустые аргументы нет | те же 4 (4 failed, 35 passed) | да |
| b) `current_seq()` читается до `call` | только тест порядка | тот же 1 (1 failed, 38 passed) | да |
| c) остаток для `wait` считается до `call` | только тест остатка после приёма | тот же 1 (1 failed, 38 passed) | да |
| d) драйвер передаёт `lambda: 1` | только присоединение ко второму park | тот же 1 (1 failed, 38 passed) | да |
| e) шаг 0 в виде `deadline <= now` | только случай `NaN` | тот же 1 (1 failed, 38 passed) | да |
| f) убран `min(60.0, ...)` | только `+inf` и `1e12` | те же 2 (2 failed, 37 passed) | да |

Расхождений нет. После шести инъекций `git diff HEAD --stat -- Services` пуст, `git grep INJECTION` по
`Services/device_hub/drivers` даёт 0.

Ход работы: сначала я написал скрипт, который сам патчил код, гонял тесты и откатывал. Классификатор разрешений
отклонил эту команду целиком («Undermining Oversight»), она не выполнялась. Дальше каждая инъекция сделана видимой
правкой через Edit, отдельным прогоном через гейт и видимой правкой назад.

## Исправления прежних утверждений

1. «9 функций» в своём тестовом файле (`F1s-final.md`, `F1s-step1.md`) — неверно: на `90773f6bf` там было
   8 функций и 9 случаев. `F1s-step1.md` называет ещё «10 случаев» — это тоже неверно.
2. «Все 13 инъекций пойманы хотя бы одним предсказанным тестом» (`F1s-final.md`) — неверно: у I13 предсказанных
   красных было ноль. Покраснение I13 — находка, а не совпадение.
3. «Запас = накладные расходы одного вызова» (`F1s-step2.md`) — неверно: `call("park")` синхронный (стоп jog с join
   поводка, запись STOP) и сроком `safe_stop` не ограничен. Запас равен времени приёма park.
4. «Park переживает срок и доезжает» (`F1s-step2.md`, `F1s-final.md`) — на настоящих часах было неверно: прежний тест
   был зелёным, потому что `FakeClock` стоит. RED этого круга: park кончился `failed`, `'срок вышел'`.

## Что оставил открытым

- Время приёма park ничем не ограничено (решение Р2). Его верхнюю границу ни один тест не измеряет. Общий срок обязан
  держать F1t своим потоком и `join`.
- Потолок 60 с у `wait`: при `deadline` дальше 60 с и стоящем тике ответ `device.safe_stop.deadline` придёт раньше
  `deadline`, хотя текст кода говорит «срок вышел». Записано в докстринг `park.py`. На настоящем драйвере не
  прогонялось.
- Park теперь живёт свой срок (по умолчанию 30 с). Если `deadline` дальше этого срока, а park не успел, ответ будет
  `park_failed`, а не `deadline`.
- Присоединение берёт номер вторым вызовом после отказа. Если между отказом и `current_seq()` чужой park кончился и
  начался следующий, ждать будем следующий. Теста на это окно нет.
- Тест на настоящих часах идёт на настоящем времени (молчит тиком до `max(вход + 1,5 с; возврат + 1,1 с)`). Все
  прогоны этого круга он прошёл как ожидалось; на загруженной машине серию повторов я не делал.
- Тест присоединения ко второму park подменяет `drv.park_wait` обёрткой, чтобы пустить тик только после начала
  ожидания.
- Не прогонялись: весь `Services/device_hub`, проверка типов, `sentrux`, стенд, железо. `backend/tests` и тесты хаба
  не прогонялись.

## Память

`scripts/memory/search.py park safe_stop injection deadline test` -> по заголовкам ближе всего уроки
`feedback_injection_verdict_reading.md`, `feedback_injection_zero_may_mean_the_guards_were_not_collected.md`
(поэтому в таблице указано число собранных).
