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

Решения владельца: запись 30 `plans/queue/decisions.md` — «слово собрано» только по DONE всех ячеек (30.1), смена слова ждёт
задания в пути (30.2); полоса Р2 2026-11-28 — «задание с ошибкой или неизвестным исходом — стоп и ждать оператора»
(`docs/handoffs/2026-11-28_servo-lane-start-prompt.md`, «Решения владельца»). **Владелец файлов** `word_layout`, `robot_io`,
хаба, драйвера и рецептов α/β — чат «серво» (BOUNDARIES того же промпта): все задачи фазы — **после серво или по согласию чата
серво**; раньше них идут слияние R2-S1 и run-state 2.15 (ветка `feat/run-state-2-15-servo-ready` правит `V2/state.py` и хаб
`plugin.py`). Драйверная половина R2-A1d — ещё не задача: текст в `proposals/robot-protocol-v2.md` того плана. P5a, P5b, P6, P7
меняют потоки и состояние: стадия 0 и слепой tester.

**Стадия 0 (2026-11-29, два раунда, последний — CHANGES REQUESTED):** P5a, P5b, P7 не прошли — у каждой раздел «Дизайн открыт»,
статус BLOCKED: стадия 0 не пройдена; дизайн — teamlead после слияния `fix/robot-servo-intent`. P6 — исправлена точечно (Н-6), повторно не проверена. P5c, P9 — APPROVED.

#### Конец задания → итог → ячейка

Таблица, правила снятия `!`, срока и повтора — [`word-layout/P5-outcomes.md`](word-layout/P5-outcomes.md) (общая для P5a, P5b и
R2-A1d). Стадия 0 нашла в ней неверные и неполные строки (Н-2…Н-4, Н-7, Н-8) — помечены там; до дизайна teamlead не исполнять.

#### Срез и итоги (P5a, P5b, P5c)

- Task P5a: **[VERTICAL SLICE]** ключ задания до драйвера и итог обратно без нового диска; сквозной тест роботной половины (А1, А7 п. 1; P8 влита сюда) [BLOCKED] (стадия 0 не пройдена; дизайн — teamlead после слияния `fix/robot-servo-intent`; затем после серво или по согласию чата серво; вместе с R2-A1d — ещё не задача — один исполнитель)
  - **Level:** Senior+ · **Assignee:** teamlead · **Module contract:** public-api-change (аргумент `job_id` у `robot_enqueue_job`)
  - **Files:** `Plugins/processing/word_layout/plugin.py`, `Plugins/processing/word_layout/registers.py`,
    `Plugins/processing/word_layout/config.py` (ключ `robot_device_id`, умолчание `robot_main`), `Plugins/io/robot_io/plugin.py`,
    `multiprocess_prototype/frontend/forms/tests/snapshots/catalog_register_fields.txt`, новый
    `Plugins/processing/word_layout/tests/test_job_outcome_slice.py`.
  - **Design:** 1) `job_id = "<inc>-<n>"` ставит `word_layout` при выдаче задания: `inc` — метка воплощения процесса `layout` (8 hex из
    `uuid4` в `configure`), `n` — счётчик; от `track_id` не зависит (есть и в триггер-режиме). Строку диска P5a **не меняет**:
    `_TAKE_RE` (`scripts/alpha_sim/logic.py:51-54`) кончается `\[(\d+)/(\d+)\]$`, а `test_p3_disk_journal.py:133`, `:227` сравнивают
    строку целиком (стадия 0, Н-5); `job=` в строку диска добавляет P5c вместе с регуляркой.
    2) `robot_io` переносит `job_id`, букву и ячейку в команду, не снимает их. 3) Итог: `ctx.state_proxy.subscribe(
    "devices.state.<robot_id>.job_outcomes", cb, exclude_self=True, sync=False)` (образец `Plugins/io/telemetry_sink/plugin.py:138`);
    шаг 0 — проверить подписку в процессе `layout`; не работает — воркер плагина, опрос 5 Гц. 4) Колбэк идёт не в потоке
    `process()` (`thread_safe = False`): замок `self._lock` вокруг ассемблера и записи регистров в обоих местах; после итога —
    `_publish_state()` из колбэка. 5) Итог с чужим `inc` — игнор со строкой журнала. `cells` и `last_job_outcome`
    публикуются в `processes.layout.state.word_layout` (их читает монитор 6.8). Путь подписки — из `robot_device_id`.
    6) Сторона драйвера — R2-A1d (ещё не задача, чат «серво»; не в Files этой задачи): драйвер v2 `jobs.py`, `state.py` (кортеж
    `_Job`), `Services/device_hub/spi.py:164` (`args_schema`), хаб `plugin.py`.
  - **Acceptance:** новые регистры `cells` (по ячейкам: `.` `r` `#` `!`) и `last_job_outcome` (`"<job_id> <итог>: <причина>"`). Тест на
    объектах `word_layout` → `robot_io` → хаб → драйвер v2 → сим v2, вызов в потоке-демоне со сроком: слово «МИР», три диска →
    `cells` `rrr`; после трёх DONE `###` и `done` = True **без нового диска** не позже 2 с после последнего DONE; доворот — `ARGS[9]`
    `CVT_JOB` в журнале обмена сима равен литералу теста; серво выключено → у ячейки `.`, `last_job_outcome` содержит `refused`
    (**недостижимо в этом дизайне — стадия 0, Н-1**, см. «Дизайн открыт»);
    инъекция «колбэк не зовётся» → красный. Ответ `robot_enqueue_job` называет стадию (Г1). На стенде — те же регистры через
    `introspect_registers("layout")`.
  - **Дизайн открыт (стадия 0, раунд 2; не решено, решает teamlead):**
    - Н-1. Вход: серво выключено, диск взят. `dropped` и отказ при постановке рождаются в `robot_io` и хабе, кольцо `job_outcomes`
      пишут только постановка и тик драйвера (R2-A1d) → ячейка остаётся `r`, приёмка «`.` и `refused`» красная. Канал через state
      процесса `layout` отфильтрует `exclude_self=True`. Нужен канал для итогов, рождённых до драйвера.
    - Н-4 (перезапуски `layout`, `devices`, разрыв `seq`) — см. P5b.
  - **Handoff:** lead -> reviewer(stage 0, concurrency) -> tester(RED, blind) -> teamlead(GREEN, break-injection) -> reviewer(concurrency)
  - **Out of scope:** таблица целиком, срок, повторы (P5b); журнал как хранилище итога. **Traps:** `devices.state.<id>.last_error`
    всегда `null` (стор отвергает merge строки, стенд 2026-11-28) — форму `job_outcomes` (список 64 записей с монотонным `seq` или
    словарь по `job_id`) проверить стендом в шаге 0; срок ответа `robot_io` 1 с (`:38`) — итог ждать нельзя.
- Task P5b: вся таблица итогов, удержание `!`, срок-сигнал, прогресс по DONE (А1 п. 2, 3, 6) [BLOCKED] (стадия 0 не пройдена; дизайн — teamlead после слияния `fix/robot-servo-intent`; после P5a)
  - **Level:** Senior+ · **Assignee:** teamlead · **Module contract:** impl-only
  - **Files:** `Plugins/processing/word_layout/assembler.py`, `plugin.py`, `registers.py`, `catalog_register_fields.txt`,
    `Plugins/processing/word_layout/tests/test_p3_disk_journal.py`, новый `tests/test_cell_outcomes.py`; README плагина — шагом docs.
  - **Design:** таблица `word-layout/P5-outcomes.md`. `slots_filled` = число `#`; `done` = все `#` (30.1); `next_letter` — буква первой `.`; `[k/n]` в строке
    диска: k = число `r`+`#`+`!` после выдачи (сегодня — `slots_filled`, число выданных), литералы α `[1/9]…[9/9]` не меняются, `slots_filled 9` — после последнего DONE.
    Повтор буквы при `r` первой ячейки — во вторую (C-32).
  - **Acceptance:** тест на каждую строку таблицы с литералами `cells`; `unknown` → `!` и через `outcome_timeout_s` строка «нет итога за
    10 с, задание <job_id>», ячейка остаётся `!`; смена слова → все `.`; поздний `done` после смены → строка «итог устаревшего
    задания», `cells` прежний; тот же итог дважды — применён один раз; разрыв `seq` → `!` у заданий старше разрыва (**не определено — Н-4**). Системный СТОП:
    до отправки — `cancelled` (`.`), после — `unknown` (`!`) — строка теста (идея А5 «и стоп»).
  - **Дизайн открыт (стадия 0, раунд 2; не решено, решает teamlead):**
    - Н-1. В Files нет `robot_io`: `dropped` и отказ при постановке в таблицу не попадают (см. P5a).
    - Н-2. Строки таблицы с пометками «неверно / неполно»: таймаут транспорта — должен быть `unknown`; `RobotAborted`,
      `RobotCommandError` после отправки; `SessionChanged` → `cancelled`; «линия — стоп» без исполнителя.
    - Н-3. Нет `sent` → нет сигнала, `r` вечен, P7 запирает смену слова; нужны сигнал по сроку и от `queued` и перевод `r` → `!`.
    - Н-4. Перезапуск `layout`: ячейки `.`, задания прошлого воплощения лягут в них; как узнать о перезапуске `devices` — не названо;
      правило «разрыв `seq`» не определено (seq задания без итога неизвестен).
  - **Handoff:** lead -> reviewer(stage 0, concurrency) -> tester(RED, blind) -> teamlead(GREEN) -> reviewer
  - **Out of scope:** кнопка «ячейка лежит / пусто» (вопрос владельцу); α (P5c).
- Task P5c: приёмка α сводит диск и задание по ключу (А1, часть А6) [PENDING] (после P5a и R2-A1d)
  - **Level:** Middle+ · **Assignee:** developer · **Module contract:** impl-only
  - **Files:** `scripts/alpha_sim/logic.py`, новый `scripts/alpha_sim/tests/test_alpha_key_pairing.py`.
  - **Design:** строка диска несёт `job=<job_id>` (P5a); R2-A1d пишет в журнал обмена ПК пометку `# job=<job_id> cmd_seq=<n>` перед
    блоком `CVT_JOB` (слова на проводе не меняются); `logic.py` сводит строку диска → пометку → блок с тем же `CMD_SEQ`
    (`_CMD_SEQ_RE`, `logic.py:101-105`) вместо позиции (`:650-654`).
  - **Acceptance:** журнал с потерянным вторым диском → пары остальных дисков верны (сегодня — сдвиг и FAIL всех строк диска).
  - **Handoff:** developer(REDS first) -> reviewer · **Out of scope:** чтение через `backend_ctl` (P9).

#### Потери, смена слова, α через `backend_ctl` (P6–P9)

- Task P6: потеря задания в `robot_io` — громко (А2) [PENDING] (стадия 0: раунд 2 CHANGES REQUESTED, Н-6 — исправлено точечно, повторно не проверено; после серво или по согласию чата серво)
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
- Task P7: смена слова, пересборка по геометрии и возврат ждут задания в пути (А5, решение 30.2) [BLOCKED] (стадия 0 не пройдена; дизайн — teamlead после слияния `fix/robot-servo-intent`; после P5b)
  - **Level:** Senior · **Assignee:** teamlead · **Module contract:** impl-only
  - **Files:** `Plugins/processing/word_layout/plugin.py`, новый `Plugins/processing/word_layout/tests/test_word_change_waits.py`.
  - **Design:** «в пути» = `r`; `!` не ждём. Пока ждём — новых заданий нет ни по старому, ни по новому слову: диск уходит пропуском
    «смена слова ждёт N заданий» (иначе смена может не наступить). То же правило у `_ensure_assembler` (`first_x`, `pitch_mm`…) и у
    сигнала возврата (`_maybe_return`; `_build_return_jobs` берёт только `#`).
  - **Acceptance:** смена при двух `r` → строка «смена слова ждёт 2 задания»; диск в ожидании → пропуск с этой причиной; новое слово —
    после двух итогов; смена при `!` — сразу; правка `pitch_mm` при `r` — ждёт; возврат при `r` — ждёт.
  - **Handoff:** lead -> reviewer(stage 0, concurrency) -> tester(RED, blind) -> teamlead(GREEN) -> reviewer
  - **Дизайн открыт (стадия 0, раунд 2; не решено, решает teamlead):**
    - Н-3. `r` без `sent` держится вечно → смена слова не наступает, все диски — пропуск «смена слова ждёт N заданий», выхода у
      оператора нет.
    - Н-7. Возврат (`_build_return_jobs` берёт только `#`) и правка геометрии снимают `!`, хотя диск мог остаться; решение 25 есть
      только для смены слова.
    - Н-8. То же слово повторно ничего не пересобирает (`plugin.py:485-486`) — снять удержание оператору нужно двумя сменами.
  - **Out of scope:** отмена задания, уже отданного роботу.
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
