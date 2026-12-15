# План: плагин раскладки слова `word_layout`

**Slug:** `word-layout`
**Статус:** DRAFT
**Текущий этап** — Phase 5, [ORDER 0.5 и четыре задания](2026-11-28_foundation-hardening/stage-0.md).
P6 влит. P5a и R2-A1d приняты 14.12.2026 в feat/r2-a1d-p5a. P5c принята в `96b989368`. [P5b принята в ветке](word-layout/tasks/P5b.result.md). [P7 принята в ветке](word-layout/tasks/P7.result.md) по [решению 41](queue/decisions.md). β11 открыта.

P5b, P5c и P7 вошли в [поставку восстановления 15.12.2026](../docs/reports/2026-12-15_devices-recovery-checkpoint.md).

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

### Phase 5 — от задания до подтверждённой ячейки

[Актуальный план и открытые решения · ORDER 0.5](2026-11-28_foundation-hardening/stage-0.md) ·
[общие сигналы SIG-IO](2026-11-28_foundation-hardening/signals.md) ·
[таблица переходов](word-layout/P5-outcomes.md). Редакция 13.12.2026. [Шаг 0 и RED](2026-11-28_foundation-hardening/stage-0.md#повторяемый-протокол) завершены, приёмка впереди.
Порядок реализации по решениям 30 и 32 — одна поставка R2-A1d + P5a → P5b → P7.
Один писатель хаба, независимые красные тесты, ревью потоков и инъекции.

#### Срез и итоги

- Task P5a: **[VERTICAL SLICE]** резерв, ключ раскладки и итог до последнего DONE без кадра [DONE 2026-12-14 — `26dd762cd`, 5 сценариев PM, 3/3 DONE] — [приёмка](2026-11-28_foundation-hardening/reports/2026-12-14_pair-approved.md)
  - **Files:** [P5a, состав изменений](word-layout/tasks/P5a.md#files) вместе с [R2-A1d](2026-11-28_foundation-hardening/proposals/R2-A1d.md).
  - **Acceptance:** два источника, отказ до драйвера, сим «МИР», доворот. Включает P8.
  - **Handoff:** reviewer (стадия 0, потоки) → tester (слепые REDS) → исполнитель → reviewer (потоки).
- Task P5b: полная таблица, остановка при неизвестном исходе, сроки и прогресс [DONE 2026-12-14 — `da4f101cb`, приёмка в ветке](word-layout/tasks/P5b.result.md)
  - **Files:** [P5b, состав изменений](word-layout/tasks/P5b.md#files).
  - **Acceptance:** девять DONE для β11, удержание при неопределённости, остановка линии.
  - **Handoff:** reviewer (стадия 0, потоки) → tester (слепые REDS) → исполнитель → reviewer (потоки).
- Task P5c: приёмка α сводит диск и задание по ключу (А1, часть А6) [DONE 2026-12-14 — `96b989368`] ([проверки](../docs/reports/2026-12-14_device-outcomes.md))
  - **Level:** Middle+ · **Assignee:** developer · **Module contract:** impl-only
  - **Files:** [Контракт и проверка P5c](word-layout/tasks/P5c.md), `scripts/alpha_sim/logic.py`, `Plugins/processing/word_layout/plugin.py`, `Plugins/processing/word_layout/tests/test_p3_disk_journal.py`, новый `scripts/alpha_sim/tests/test_alpha_key_pairing.py`.
  - **Design:** P5c добавляет `job=<job_id>` в строку диска вместе с правкой `_TAKE_RE` и литералов P3; R2-A1d пишет в журнал обмена ПК пометку `# job=<job_id> cmd_seq=<n>` перед
    блоком `CVT_JOB` (слова на проводе не меняются); `logic.py` сводит строку диска → пометку → блок с тем же `CMD_SEQ`
    (`_CMD_SEQ_RE`, `logic.py:101-105`) вместо позиции (`:650-654`).
  - **Acceptance:** журнал с потерянным вторым диском → пары остальных дисков верны. Проверено в `96b989368`.
  - **Handoff:** developer(REDS first) -> reviewer · **Out of scope:** чтение через `backend_ctl` (P9).

#### Потери, смена слова, α через `backend_ctl` (P6–P9)

- Task P6: потеря задания в `robot_io` — громко (А2) [DONE] `69afd102b` (ревью ветки раунд 2 APPROVED, слепая приёмка; на железе не проверено; стадия 0 раунда 2 повторно не проверялась)
  - **Level:** Middle+ · **Assignee:** developer · **Module contract:** impl-only
  - **Files:** `Plugins/io/robot_io/plugin.py`, новый `Plugins/io/robot_io/tests/test_loud_drops.py`.
  - **Design:** метка — готовая `_label` («буква 'X', ячейка N», `robot_io/plugin.py:139`; у возврата — имя команды, `:237`). `was_full` и `append` идут в потоке
    `process()`, `popleft` — в форвардере: проверка, вытесненный элемент (`self._deque[0]`), вставка и счётчик — под одним замком.
  - **Acceptance:** строка уровня warning ровно `RobotIoPlugin: задание потеряно (буква 'Е', ячейка 2): вытеснено из очереди` и
    `…: нет клиента хаба`; `last_dropped_job` = `"буква 'Е', ячейка 2: вытеснено из очереди"`; `health.report_error` с
    `context="robot_io.forward.evicted"` / `"robot_io.forward.no_client"`; `maxlen` 2, 5 заданий → 3 строки с буквами первых трёх;
    2 потока × 1000 заданий → `jobs_dropped` равен числу строк. После P5a в строке ещё `job=<job_id>`. Строка —
    одна на потерю: если `health.report_error` сам пишет строку журнала, `log_warning` не добавлять (проверить на стадии 0).
  - **Handoff:** lead -> reviewer(stage 0, concurrency) -> tester(RED, blind) -> developer(GREEN, break-injection) -> reviewer
  - **Out of scope:** драйвер (R2-A1d).
- Task P7: смена слова, геометрия, сброс и возврат ждут задания в пути [APPROVED в ветке] (раунд 6, решение 41)
  - **Files:** [P7, состав изменений](word-layout/tasks/P7.md#files).
  - **Acceptance:** сохранять последний запрос и удержание до сверки оператором.
  - **Handoff:** reviewer (стадия 0, потоки) → tester (слепые REDS) → исполнитель → reviewer (потоки).
- Task P8: [SUPERSEDED] влита в P5a (стадия 0, 2026-11-29: те же объекты, тот же DONE и отказ; доворот добавлен в приёмку P5a)
- Task P9: приёмка α читает только через `backend_ctl` (А6, остаток; 2.0) [PENDING] (после серво — `run_alpha.py`; после журнала 1.5c)
  - **Level:** Middle+ · **Assignee:** developer · **Module contract:** impl-only
  - **Files:** `scripts/alpha_sim/run_alpha.py`, `scripts/alpha_sim/logic.py`, `Plugins/processing/word_layout/plugin.py`
    (`write_event`), тест в `scripts/alpha_sim/tests/`.
  - **Acceptance:** журнал обмена — командой `robot_exchange_log_get`, не файлом (`run_alpha.py:699-700`); итог — `state_get(
    "devices.state.robot_main.job_outcomes")` (P5a), не журнал сима; событие диска — `PluginContext.write_event`, не разбор текста
    (`logic.py:50-60`).
  - **Handoff:** developer -> reviewer

## Бюджет

Phase 1–4 — по факту, не оценивались. Phase 5 (оценка manager, раунд 2 стадии 0, участники × ~56k + работа): P5a ≈ 1,0M, P5b ≈ 0,6M,
P5c ≈ 0,2M, P6 ≈ 0,2M, P7 ≈ 0,4M; итого 1.0 ≈ 2,4M; P9 (2.0) ≈ 0,35M. Порог пересмотра — 3M.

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
