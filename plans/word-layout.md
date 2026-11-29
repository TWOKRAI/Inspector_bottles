# План: плагин раскладки слова `word_layout`

**Ветка:** `feat/word-layout` (создаётся при старте реализации; сейчас WIP на `feat/pult-control-panel`)
**Slug:** `word-layout`
**Статус:** Phase 1-2 DONE (ядро + плагин, 49 тестов зелёных, ruff чист). Phase 3 ЧАСТИЧНО:
`word_layout` вписан в `hikvision_letter_robot.yaml` (`infer.predictions → layout.word_layout`),
структура рецепта провалидирована headless. Осталось: robot_io-проводка (железо/калибровка),
live-smoke на стенде, Phase 4 (README/STATUS + memory).

**Корректность детекта (важно):** в `hikvision_letter_robot` `center_crop` режет кадр по
триггеру линии → `ml_inference` даёт ~1 предсказание на диск (без пауз между разными буквами).
Поэтому «новый диск» = смена буквы ИЛИ пауза; дедуп по БУКВЕ (не углу — дрожит ±1-2°);
`settle_frames=1` в рецепте (для тракта «1 кадр на диск» >1 не возьмёт диск).

## Цель

Новый processing-плагин `word_layout` — **планировщик раскладки слова** для робота-сортировщика.
По целевому слову, координатам первого/последнего диска и потоку распознаваний
(`ml_inference` → буква + угол) выдаёт для каждого диска **задание роботу
`{x_mm, y_mm, angle_deg}`**: куда положить и на сколько довернуть.

«По сути всё уже есть» — недостающее звено между распознаванием и укладкой.

## Решения владельца (2026-06-16)

1. **Поток дисков — конвейер-сортировщик.** Диски едут по ленте, `ml_inference` читает
   каждый по очереди, робот хватает с ленты (по энкодеру) и кладёт в слот слова с
   доворотом. → Переиспользуем CVT-путь `robot_io` → `robot_enqueue_job` → `send_job(x,y)`.
2. **Угол — только плагин, железо потом.** v1: плагин СЧИТАЕТ угол доворота и кладёт в
   задание `{x,y,angle_deg}`. Реальный доворот в Lua-прошивке (`cvt_universal_full.lua`,
   `send_job` + протокол + драйвер) — **follow-up**. Укладка по (x,y) работает уже сейчас.
3. **Подбор буквы — потоковый жадный.** Каждый распознанный диск → первый незаполненный
   слот слова с этой буквой; ненужные буквы/дубли пропускаются; слово готово, когда все
   слоты заполнены.

## Решения по умолчанию (правятся при ревью)

- **Источник слова:** register-поле `target_word` (владелец задаёт в пульте/инспекторе) +
  опциональный входной порт `word` (на будущее — мост из телефона). Прямой мост
  `phone.state.word → порт` — отдельный мелкий follow-up (см. «Открытые вопросы»).
- **Координаты (по уточнению владельца):** основной режим `use_pitch=True` — от ПЕРВОГО
  диска по направлению `line_angle_deg` (90 = вдоль +Y: X постоянный, Y растёт) с шагом
  `pitch_mm` (0 = авто = диаметр 110 мм). Слово любой длины ложится с ОДНИМ шагом. Альт.
  режим `use_pitch=False` — равномерно между first и last. Все поля — register (в пульт).
- **Выход роботу — полная поза `{x_mm, y_mm, z_mm, r_deg}`** (+char/slot/raw_angle). z —
  `place_z_mm`, r — доворот (у КАЖДОГО диска свой; финальная ориентация общая `angle_zero_deg`).
- **Радиус 55 мм** — авто-шаг = диаметр 110 мм + проверка зазора (`spacing_warn`).
- **Два слова:** `target_word` с пробелом → пробел = `word_gap_slots` пустых ячеек (дефолт 1)
  на ТОЙ ЖЕ линии. Две отдельные строки (свой первый/последний) — follow-up.
- **Угол:** `correction = wrap180(angle_zero_deg − angle_sign·detected_angle)`; при
  `angle_valid=False` (полная симметрия буквы) `correction=0`. `angle_zero_deg`/`angle_sign` —
  калибровка нуля модель↔робот (открытый вопрос памяти letter+angle).
- **Детект нового диска (debounce):** эмитим, когда уверенное предсказание стабильно
  `settle_frames` кадров И «взведены»; после эмита разоружаемся, взводимся снова, когда
  предсказания пропали/слабые (диск ушёл). Опц. порт `trigger` — взять диск принудительно
  (кнопка пульта / датчик), минуя авто-debounce.

## Структура

```
Plugins/processing/word_layout/
  __init__.py
  geometry.py     # чистые функции: slot_positions, correction_angle, wrap180, parse_word
  assembler.py    # WordAssembler — потоковый жадный матчер (stateful)
  plugin.py       # WordLayoutPlugin(ProcessModulePlugin), category=processing
  config.py       # WordLayoutPluginConfig (register_bindings)
  registers.py    # WordLayoutRegisters (живые поля + readonly прогресс)
  README.md  STATUS.md
  tests/
    test_geometry.py
    test_assembler.py
    test_plugin.py
```

## Фазы

### Phase 1 — Чистое ядро (geometry + assembler) + тесты
**Layer:** plugins

- `geometry.py`:
  - `wrap180(deg) -> float` — привести угол к (−180, 180].
  - `parse_word(text, gap_slots) -> list[Cell]` — буквы + пробелы→gap-ячейки; нормализация
    регистра (upper). Возвращает ячейки с флагом «буква/пробел» и индексом слота.
  - `slot_positions(first_xy, last_xy, cells) -> list[(x,y)]` — линейная интерполяция по
    всем ячейкам (буквы + gap), позиции только для букв (в порядке). n=1 → first.
  - `correction_angle(detected_deg, angle_valid, zero_deg, sign) -> float`.
  - `spacing_ok(positions, diameter) -> bool` — зазор ≥ диаметра.
- `assembler.py`:
  - `WordAssembler(slots: list[Slot])` где `Slot={char,x,y,filled}`.
  - `offer(label, angle_deg, angle_valid) -> Job|None` — первый незаполненный слот с
    `char==label.upper()`; заполнить, вернуть `{slot, x_mm, y_mm, char, angle_deg, raw_angle}`;
    иначе None. `remaining()`, `done`, `reset()`.
- **Тесты:** wrap180 границы; parse одно/два слова + gap; интерполяция (включая n=1, концы);
  correction (valid/невалидный/sign/zero); матчер (порядок, дубли, ненужные, готовность).
- **Acceptance:** `pytest Plugins/processing/word_layout/tests/test_geometry.py test_assembler.py` зелёный; ruff чист.

### Phase 2 — Плагин `word_layout`
**Layer:** plugins

- `registers.py` (`SchemaBase`): `target_word`, `first_x/first_y/last_x/last_y` (мм),
  `disk_radius_mm=55`, `word_gap_slots=1`, `angle_zero_deg=0`, `angle_sign=1`,
  `min_confidence=0.5`, `settle_frames=3`, `use_trigger=False`, `predictions_source="predictions"`,
  `job_key="robot_job"`. Readonly: `word_norm`, `slots_total`, `slots_filled`, `next_letter`,
  `last_label`, `last_angle_deg`, `last_correction_deg`, `jobs_emitted`, `done`, `spacing_warn`.
- `config.py`: `WordLayoutPluginConfig(PluginConfig)` + `register_bindings`.
- `plugin.py`: входы `predictions`(list[dict]), `word`(опц.), `trigger`(опц.); выход
  `robot_job`(dict, опц.) + frame pass-through. `process()`:
  1. слово: из порта `word` или `target_word`; геометрия из регистров → при изменении
     пересобрать `WordAssembler` (positions);
  2. debounce/trigger → при «новом» уверенном диске `offer()`;
  3. успех → положить `item[job_key]={x_mm,y_mm,angle_deg,label,slot,word}`, счётчики,
     publish прогресса в state (для дисплея/дашборда).
- **Тесты:** pass-through; смена слова пересобирает; жадный эмит один раз на диск;
  debounce не дублирует; trigger форсит; готовность.
- **Acceptance:** `pytest Plugins/processing/word_layout/` зелёный; ruff чист.

### Phase 3 — Проводка + рецепт
**Layer:** mixed (plugins + prototype)

- `robot_io`: пробросить `angle_deg` в `robot_enqueue_job` (если есть в job) — forward-compat,
  драйвер пока игнорирует (железо потом). 1–2 строки, без риска.
- Рецепт распознавания: камера/лента → (crop) → `ml_inference` (модель буква+угол) →
  `word_layout` → `robot_io`. Поля `word_layout` (first/last/word/калибровка) — в пульт-дашборд.
- Проверить headless: порты, wire, blueprint check 0 ошибок.
- **Acceptance:** рецепт грузится; jobs уходят в hub (лог `robot_enqueue_job`).

### Phase 4 — Docs + memory + smoke
- `README.md`/`STATUS.md` плагина; запись памяти (dual-write `docs/claude/memory/` +
  локально) + MEMORY.md индекс.
- Smoke: headless-прогон рецепта (предсказания → jobs с координатами слотов), при наличии —
  qt-mcp дашборд (поля плагина правятся вживую).

## Порядок выполнения

> Сверено по git 2026-10-03; статус задачи пишется один раз — здесь. Id `P1`–`P4` — это Phase 1–4 раздела «Фазы» выше.

- Task P1: Чистое ядро — `geometry.py` + `assembler.py` + тесты [DONE 2026-06-16 — `23a65d8b`; `Plugins/processing/word_layout/`]
- Task P2: Плагин `word_layout` — регистры, конфиг, `process()` [DONE 2026-06-16 — `23a65d8b`; позже правки `5ed21461`, `87d50a0f` (2026-10-01, порог уверенности)] (после P1)
- Task P3: Проводка + рецепт + журнал каждого диска [DONE 2026-11-09 — `plans/word-layout/tasks/P3.md`, отчёт `docs/reports/2026-11-09_word-layout_P3.md`; код — ветка `feat/word-layout-p3`; стенд — smoke, не приёмка α: подачи списком (R1 полосы Д) ещё нет] (после P2) — `angle_deg` до `robot_io` доходит (`place_rz_deg` → `place_rz` → `CVT_JOB`, сторожа Г1а/Г1б); журнал на каждый диск; `first_y −440` в `letter_robot_sim.yaml`
- Task C-32: Второй одинаковый диск подряд — новый диск по `sidecar.track_id`, журнал смены слова [DONE 2026-10-25 — `plans/word-layout/tasks/C-32.md`; сим-прогон случая C — после R1 полосы Д]
- Task C-37: Слово с порта и запись регистра `target_word` равноправны — действует последнее пришедшее, источник в журнале [DONE 2026-10-26 — `plans/word-layout/tasks/C-37.md`; регистр — одно хранилище слова; форма GUI — C-46]
- Task P4: Docs + memory + smoke [DONE 2026-11-10, ветка `feat/word-layout-p4` влита в локальный `main`, push не выполнялся] — скрипт `scripts/alpha_sim/` (случаи B, D, C, «домой», стоп), README/STATUS плагина и скрипта, урок в `docs/claude/memory/` (слушатель порта на macOS — spawn-потомок); стенд: B/D/C красные по геометрии съёма и углу, код 1, вердикт α — Task 1.2; отчёт `docs/reports/2026-11-10_word-layout_P4.md`

### Phase 5 — итог задания и ключ диска (из `plans/2026-11-28_foundation-hardening/`, идеи А1, А2, А5–А7; зона — предложение manager)

Решения владельца — запись 30 `plans/queue/decisions.md` (2026-11-29): «слово собрано» только по DONE всех ячеек; смена слова
при заданиях в пути ждёт их итога, очередь не чистится. Драйверная половина — `proposals/robot-protocol-v2.md` того плана;
журнал 4.1, 4.2 — `proposals/2026-11-27_journal-unified-service.md`. Код `word_layout` и `robot_io` ведёт чат «серво»
(границы — `docs/handoffs/2026-11-28_servo-lane-start-prompt.md`). Задачи P5a, P5b, P7 меняют потоки и состояние: стадия 0.

#### Срез и резерв ячейки (P5a, P5b)

- Task P5a: **[VERTICAL SLICE]** ключ диска доходит до драйвера, один итог возвращается (А1, 1.0) [PENDING] (после слияния `fix/robot-servo-intent`; вместе с R2-A1d, один исполнитель)
  - **Level:** Senior+ · **Assignee:** teamlead · **Module contract:** public-api-change (аргументы `robot_enqueue_job`)
  - **Goal:** `job_id` (ключ диска) идёт `word_layout` → `robot_io` → хаб → драйвер v2 → сим v2; итог (`queued`, `done`, `refused` с
    `reason_code`) возвращается в `word_layout` по ключу; отказ освобождает ячейку.
  - **Files:** `Plugins/processing/word_layout/plugin.py`, `Plugins/io/robot_io/plugin.py`, `Plugins/hub/device_hub/plugin.py`
    (только путь итога), `Services/device_hub/drivers/robot_driver_v2/jobs.py`, новый `Plugins/processing/word_layout/tests/test_job_outcome_slice.py`.
  - **Steps:** 1) ключ — строка из `sidecar.track_id` и метки, уникальной между перезапусками процесса зрения (у `track_id`
    счёт с нуля; поле `boot` журнала — процесса-писателя, не зрения); 2) одна схема задания без переименования под «ключи v1»
    (`robot_io/plugin.py:137-139`, `:174-188`), буква и ячейка доходят до драйвера; 3) драйвер держит таблицу `job_id → CMD_SEQ`,
    `CVT_JOB` не меняется (контракт прошивки `delta_v2.yaml`); 4) обратный путь — состоянием устройства (кольцо последних
    итогов) через `PluginContext`, без импорта хаба в плагин, только `dict`.
  - **Acceptance:** тест на настоящих объектах с симом v2: задание вне зоны → итог `refused` с причиной, ячейка свободна
    (`introspect_registers("layout")`), причина видна через `backend_ctl`; принятое → `done`, ячейка заполнена. Ответ команды
    называет стадию (`queued`, позиция N), не «ok» (правило Г1).
  - **Handoff:** lead -> reviewer(stage 0, concurrency) -> tester(RED, blind) -> teamlead(GREEN, break-injection) -> reviewer
  - **Out of scope:** резерв со сроком и повторы (P5b); журнал как хранилище итога (до включения журнала — состояние).
  - **Traps:** `devices.state.<id>.last_error` всегда `null` — стор отвергает merge строки (стенд 2026-11-28): форму кольца проверить
    стендом до кода; срок ответа `robot_io` 1 с (`robot_io/plugin.py:38`) — итог DONE приходит до 30 с позже, ждать его нельзя.
- Task P5b: резерв ячейки со сроком, повторы букв, «слово собрано» по DONE, приёмка α по ключу (А1 п. 2, 3, 6; часть А6; 1.0) [PENDING] (после P5a)
  - **Level:** Senior · **Assignee:** teamlead · **Module contract:** impl-only
  - **Goal:** у ячейки три состояния: свободна, резерв, заполнена; резерв без итога за срок снимается с видимой причиной.
  - **Files:** `Plugins/processing/word_layout/assembler.py`, `Plugins/processing/word_layout/plugin.py`, `scripts/alpha_sim/logic.py`,
    новый `Plugins/processing/word_layout/tests/test_cell_reservation.py`.
  - **Steps:** 1) срок резерва — регистр, умолчание берёт лид по циклу робота (≈ 3,1 с на задание на стенде T5.6) с запасом;
    2) второй диск той же буквы при резерве первой ячейки идёт во вторую (C-32, «ПЕРЕМИРИЕ»); 3) `assembled` = только ячейки с DONE;
    4) `logic.py:650-654` сводит диск и задание по ключу, не по позиции.
  - **Acceptance:** итог потерян → через срок ячейка свободна, строка журнала «резерв снят: нет итога за N с»; «ПЕРЕМИРИЕ» с отказом
    по второй Е → слово не собрано, пока следующая Е не дала DONE; приёмка α сводит по ключу (тест `scripts/alpha_sim/tests`).
  - **Handoff:** lead -> reviewer(stage 0) -> tester(RED, blind) -> teamlead(GREEN) -> reviewer
  - **Out of scope:** чтение α только через `backend_ctl` (P9). **Traps:** литералы случая D (`release-1.0/design.md` §2.5) могут
    сдвинуться: «собрано» теперь позже — сверить с владельцем плана приёмки.

#### Громкие потери, смена слова, сквозные тесты (P6–P9)

- Task P6: каждая потеря задания в `robot_io` — громко (А2, ранний срез; 1.0) [PENDING] (сейчас; файл вне веток)
  - **Level:** Middle · **Assignee:** developer · **Module contract:** impl-only
  - **Goal:** вытеснение из очереди (`robot_io/plugin.py:150-156`) и «нет клиента хаба» (`:230-232`) пишут строку журнала и
    `last_dropped_job`, как уже делает отказ хаба (`:263-282`).
  - **Files:** `Plugins/io/robot_io/plugin.py`, новый `Plugins/io/robot_io/tests/test_loud_drops.py`.
  - **Steps:** до P5a ключ строки — буква и ячейка из `_label`; после P5a — `job_id`. Новых регистров нет (снимок
    `catalog_register_fields.txt`, C-108, не трогать).
  - **Acceptance:** очередь `maxlen` 2, 5 заданий → 3 строки «задание потеряно (<буква>, ячейка N): вытеснено» с буквой и ячейкой
    каждого; без клиента → строка с причиной «нет клиента хаба»; `last_dropped_job` равен последней.
  - **Handoff:** developer(REDS first, break-injection) -> reviewer
  - **Out of scope:** вытеснение в драйвере (R2-A2d).
- Task P7: смена слова ждёт задания в пути (А5, решение 30.2; 1.0) [PENDING] (после P5b)
  - **Level:** Middle+ · **Assignee:** developer · **Module contract:** impl-only
  - **Goal:** новое слово применяется, когда у старого нет резервов; очередь не чистится, смена не запрещается.
  - **Files:** `Plugins/processing/word_layout/plugin.py`, новый `Plugins/processing/word_layout/tests/test_word_change_waits.py`.
  - **Acceptance:** смена при двух резервах → строка «смена слова ждёт 2 задания»; новое слово действует после двух итогов или
    снятия резервов по сроку P5b; диск нового слова до этого — пропуск с причиной «смена слова ждёт заданий».
  - **Handoff:** developer(REDS first) -> reviewer
  - **Out of scope:** отмена задания, уже отданного роботу.
- Task P8: сквозной тест роботной половины на настоящих объектах (А7 п. 1; 1.0) [PENDING] (после P5a)
  - **Level:** Middle+ · **Assignee:** developer · **Module contract:** n/a (тест)
  - **Files:** новый `Plugins/processing/word_layout/tests/test_e2e_robot_chain.py`.
  - **Acceptance:** `word_layout` → `robot_io` → хаб → драйвер v2 → сим v2: укладка с доворотом до DONE и отказ по зоне; вызов в
    потоке-демоне со сроком; ожидаемые значения — литералы; инъекция «итог не возвращается» даёт красный.
  - **Handoff:** developer -> reviewer
- Task P9: приёмка α читает только через `backend_ctl` (А6, остаток; 2.0) [PENDING] (после слияния servo — `run_alpha.py`; после журнала 1.5c)
  - **Level:** Middle+ · **Assignee:** developer · **Module contract:** impl-only
  - **Files:** `scripts/alpha_sim/run_alpha.py`, `scripts/alpha_sim/logic.py`, тест в `scripts/alpha_sim/tests/`.
  - **Acceptance:** журнал обмена — командой `robot_exchange_log_get`, не файлом (`run_alpha.py:699-700`); DONE — итог P5a, не журнал
    сима; событие диска — структурная запись (`PluginContext.write_event`), не разбор текста (`logic.py:50-60`).
  - **Handoff:** developer -> reviewer

## Бюджет

Phase 1–4 — по факту, не оценивались. Phase 5 (оценка manager 2026-11-29, участники × ~56k + работа): P5a ≈ 0,9M (стадия 0,
слепой tester, teamlead, ревью конкурентности), P5b ≈ 0,6M, P6 ≈ 0,15M, P7 ≈ 0,25M, P8 ≈ 0,3M; итого 1.0 ≈ 2,2M; P9 (2.0) ≈ 0,35M.
Порог пересмотра — 3M.

## Открытые вопросы / follow-up

- **Мост слова из телефона:** `phone.state.word` → порт `word_layout`. Варианты: телефон
  эмитит слово как signal при приёме; или подписка плагина на state. Решить в Phase 3.
- **Доворот в железе:** `send_job(x,y,rz)` + Lua + протокол + драйвер (решение 2 — отдельно).
- **Калибровка нуля модель↔робот:** подобрать `angle_zero_deg`/`angle_sign` на реальном
  железе (открытый пункт памяти letter+angle).
- **Две строки** (свои первый/последний на слово) — если понадобится多.

## Грабли (учесть)
- Нормализация регистра буквы и слова (кириллица upper) — лейблы модели vs `target_word`.
- Эмит ровно один раз на диск (debounce/разоружение) — иначе слот «залипает» каждый кадр.
- `angle_valid=False` — НЕ пропускать диск, а ставить `correction=0` (симметрия, доворот не нужен).
- Новый корень state (`word_layout.**`) — дашборд/дисплей должен быть подписан (glob bind).
