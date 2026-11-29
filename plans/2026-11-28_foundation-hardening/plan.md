# Plan: надёжность цепочки 1.0, дверь для агентов, фундамент

- **Slug:** foundation-hardening
- **Дата:** 2026-11-28
- **Статус:** DRAFT
- **Plan review:** PENDING
- **Ветка:** `docs/foundation-hardening`

## Контекст

Владелец 2026-11-28 просил оценить систему до 1.0 и архитектуру фреймворка, сохранить вердикты и оставить список идей.
Вердикты — `docs/reports/2026-11-28_critical-path-1.0-verdict.md`, `docs/reports/2026-11-28_framework-architecture-verdict.md`.
Идеи — [`ideas.md`](ideas.md), связь с журналом — [`ideas-journal.md`](ideas-journal.md). Этот план своих механизмов не
владеет: идеи стали задачами существующих планов (один активный план на модуль). Карта «идея → план → задача», посылки, замер
пересечений с ветками — [`amendments.md`](amendments.md); готовые тексты для планов других чатов — [`proposals/`](proposals/).

## Цели

- Каждая идея из `ideas.md` стала задачей существующего плана или отклонена с причиной — **сделано** (`amendments.md` §1).
- У идей очереди 1 (А4, А2, Б1) есть задачи с приёмкой и ранним срезом — F8 `camera-robot-calibration.md`, P6 `word-layout.md`,
  0.14a в предложении для `observability-signal-contracts`.
- Вопросы владельцу заданы и решены — запись 30 `plans/queue/decisions.md`.

## Решения владельца (2026-11-29, «согласен со всем»; запись 30 `decisions.md`)

1. «Слово собрано» — только после DONE всех ячеек.
2. Смена слова при заданиях в пути — дождаться их итога; очередь не чистить, смену не запрещать.
3. Отсчёт слежения от времени кадра до β — нет; сначала замер на дне с железом №2 (β12 `release-1.0`).
4. Версия конверта IPC (В7, F9-16) в 1.0 — нет.
5. Профиль доступа агента по умолчанию — полный, как сейчас.
6. C-129 — в 1.0 (предложение R2-C129 для `robot-protocol-v2`).

**Не утверждено владельцем:** деление на 1.0/2.0 и порядок файлов — предложение manager (`amendments.md` §3, §4).

## Out of scope

- Код. Новые планы на модули с активным планом. Порядок строк очереди владельца (строку для C-129 только предлагаю:
  `proposals/robot-protocol-v2.md`).
- Правка планов чатов «серво» и журнала (`robot-protocol-v2`, `2026-10-27_system-run-state`, `2026-11-27_journal-unified-service`).

## Бюджет

Task 0.1 — одна сессия manager (Opus), только документы; оценка лида — 0,3–0,5 млн токенов. Код оценивают планы-получатели:
`word-layout.md` Phase 5 ≈ 2,2M (1.0), `camera-robot-calibration.md` F8–F9 ≈ 0,6M.

## Порядок выполнения

### Phase 0: планирование

**Цель фазы:** превратить список идей в задачи с приёмкой.

- Task 0.1: Разложить идеи `ideas.md` по планам и написать задачи [DONE 2026-11-29, ждёт стадии 0] (отчёт `reports/0.1-manager.md`)
- Task 0.2: Стадия 0 по новым задачам — `reviewer`, `MODE: plan` [PENDING] (после 0.1)

### Task 0.1 — Разложить идеи `ideas.md` по планам и написать задачи

- **Level:** Senior+ (Opus) · **Assignee:** manager
- **Goal:** каждая идея стала задачей существующего плана или отклонена с причиной.
- **Files:** этот план, `amendments.md`, `proposals/*.md`, `reports/0.1-manager.md`; `plans/word-layout.md`,
  `plans/camera-robot-calibration.md`, `plans/pult-control-panel-phase6.md`, `plans/release-1.0/{design.md,amendments.md}`,
  `plans/2026-07-06_constructor-master/plan.md`, `plans/queue/decisions.md`, `plans/queue/inbox/2026-11-29_inspector-bottles-33_1.md`.
- **Acceptance:** `python scripts/plans_ledger.py status --check --plan plans/2026-11-28_foundation-hardening` — без находок; у А4,
  А2, Б1 есть задачи с приёмкой; вопросы владельцу решены.
- **Handoff:** лид (вердикты и `ideas.md`) -> manager -> `reviewer` (`MODE: plan`), затем владелец.
- **Out of scope:** код; порядок строк очереди; новые планы на модули с активным планом.

### Task 0.2 — Стадия 0 по новым задачам

- **Level:** Senior · **Assignee:** reviewer (`MODE: plan`)
- **Goal:** задачи P5a–P9, F8, F9, 6.7, F9-25…F9-32 и тексты `proposals/` проверены по чек-листу плана до брифов.
- **Files:** только чтение; находки — в `amendments.md` этого плана.
- **Acceptance:** вердикт по каждой задаче; у задач про потоки и состояние (P5a, P5b, P7, R2-A1d) — отдельный пункт «конкурентность».
- **Handoff:** manager -> reviewer -> лид -> владелец.
- **Out of scope:** правка планов других чатов — их лиды вносят `proposals/` сами.

## Что открыто

- Срок резерва ячейки (P5b) и форма кольца итогов в состоянии устройства (P5a) — решает лид на стадии 0; ловушка `last_error` = `null`.
- Литералы случая D `release-1.0/design.md` §2.5 могут сдвинуться после P5b — решает владелец плана приёмки.
