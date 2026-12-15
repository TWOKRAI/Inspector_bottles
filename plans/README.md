# plans/ — task plans (plan-driven workflow)

Manager (`/dev:plan <task>`) creates one plan per non-trivial task. **Дата ISO всегда в имени** — для хронологического поиска.

- **Single plan (без фаз, < 50 строк ТЗ):** `plans/YYYY-MM-DD_<slug>.md` (один файл).
- **Plan layout v2 (по умолчанию для всего остального):** `plans/YYYY-MM-DD_<slug>/plan.md` (контракт, задачи одной строкой) + `design.md` (спецификация, если нужна) + `tasks/<id>.md` (одна задача — один файл) + `tasks/<id>.result.md` (итог ≤ 2 KB) + `reports/` (длинные отчёты) + `amendments.md` (правки после approve, только дописывание). В `tasks/` допустимы только `<id>.md` и `<id>.result.md`. Бюджеты размера проверяет `plans_ledger.py status --check`.
- **Multi-phase plan (legacy, новые не создаём):** `plan.md` + `phase-1.md`, `phase-2.md`, … — существующие читаются и закрываются как раньше.

`<slug>` follows the convention in [`.claude/commands/dev/plan.md`](../.claude/commands/dev/plan.md): `kebab-case`, `<domain>-<topic>`, ≤ 40 chars. No bare counters (`PLAN-001`).

`YYYY-MM-DD` — день создания плана (когда Manager вызван `/dev:plan`).

## Lifecycle

1. **`/dev:plan <task>`** → Manager writes plan file (или папку layout v2), creates branch `<type>/<slug>` (`feat`/`fix`/`refactor`/`docs`) **и регистрирует план строкой в ledger «Активные» ниже** (`python3 scripts/plans_ledger.py add <plan>`).
2. **`/dev:implement Task X.Y`** → Developer implements the task, commits с `Refs: plans/YYYY-MM-DD_<slug>.md` (для layout v2 — `.../plan.md`; `phase-N.md` только у legacy multi-phase) trailer, flips status `[PENDING]` → `[DONE]`.
3. **`/dev:ship`** → verifies `Refs:` trailers on the branch; когда все задачи `[DONE]` → закрывает план (`Status: DONE`) **и архивирует его (archive-on-done): `python3 scripts/plans_ledger.py close <plan>` — `git mv` в `_archive/<YYYY-Qn>/` + перенос строки в «Архив»**. У плана layout v2 с `contract.lock` `close` требует раздел `## Итог` в `plan.md` (строка заголовка ровно такая): без него или при превышении предела (2560 байт) — отказ с кодом 2 и `CLOSED_WITHOUT_SUMMARY`, `--force` не снимает; план, закрытый без сработавшего kill (критерий остановки плана: брошен или заморожен досрочно), закрывается только явной записью владельца: дата и цитата — в `## Итог` плана (его копирует `SUMMARY.md`), у однофайлового плана — рядом со строкой `Status`.
4. **`/dev:plan-status`** → `python3 scripts/plans_ledger.py status` — обзор всех планов без перечитывания + progress bar для плана текущей ветки.

## Layout v2

Структура каталога плана после `tasks/<id>.md` (Task 2.3+), одна строка на элемент:

```
plans/YYYY-MM-DD_<slug>/
├── plan.md              # контракт: цель, one-line индекс задач, гейты, Бюджет
├── tasks/<id>.md         # тело одной задачи (шаблон TASK.template.md)
├── tasks/<id>.result.md  # итог задачи (<= 2 KB): SHA, числа приёмки, отступления
├── amendments.md         # изменения после approve — только дописывание
├── decisions.md          # обоснования решений по фазам/задачам
├── contract.lock         # заморожен approve; читают amend/status --check
└── SUMMARY.md            # пишет close — читай архивный план через него, не открывая каталог
```

Команды (`scripts/plans_ledger.py`), одна строка на команду:

- `status --check --plan <plan>` — гейт на план (перед approve/hand-back).
- `approve <plan>` — заморозить контракт, записать `contract.lock`.
- `amend <plan>` — записать одобренную поправку, обновить `contract.lock`.
- `brief <id> [--plan <plan>]` — спавн-готовый бриф из `tasks/<id>.md`.
- `summary <plan>` — превью `SUMMARY.md` перед `close`.
- `close <plan>` — архивировать (пишет `SUMMARY.md`, затем `git mv`).

## Поиск планов

```bash
# По slug (находит независимо от даты):
ls plans/*_<slug>*

# По периоду:
ls plans/2026-05-*    # за май 2026
ls plans/2026-Q2*     # с шаблоном квартала (если используешь)

# По коммитам:
git log --grep="Refs: plans/" --oneline
git log --grep="Refs: plans/2026-05" --oneline    # коммиты по планам мая
```

## Template

New plans start from [`.claude/plugins/core/templates/PLAN.template.md`](../.claude/plugins/core/templates/PLAN.template.md).

Manager выбирает: single-file (атомарная задача, < 50 строк ТЗ) или layout v2 (всё остальное); multi-phase — legacy.

## Формат задачи и прогресс

Статус задачи пишется **один раз** — строкой в разделе `## Порядок выполнения` плана (заголовок начинается с «Порядок выполнения»; номер `3.` допустим):

```
- Task <id>: название [PENDING] (после <id>)
- Task <id>: название [DONE 2026-10-02 — `хеш`; числа приёмки]
```

Статусы — закрытый набор: `PENDING`, `IN PROGRESS`, `DONE`, `BLOCKED`, `DEFERRED`, `SUPERSEDED`. Процент = `DONE / (всего − DEFERRED − SUPERSEDED)`, рядом всегда `N из M`.
Тело задачи статус не повторяет: при расхождении побеждает строка списка. Id — `1.1`, `1b.2a`, `1.2.3`, `T2-k`, `P1.1`; грамматика одна с трейлером `Task:` (`.claude/COMMIT_GUIDE.md`, раздел `Task:`): префикс до 3 заглавных, число до 3 цифр и необязательная строчная буква после него (`1.3a`), сегменты `.N` (тоже с необязательной строчной буквой) и суффиксы `-[a-z0-9]+` (латиница и цифры); `T2.K`, `Т.1` (кириллица), `5.10.f` — не id. Старые планы в других форматах читаются терпимо
(заголовок `#### Task X.Y` + `**Статус:**`, таблица с `✓`, `tasks/<id>.md`); массово их не переписываем — приводим к эталону при касании.

```bash
python scripts/plans_progress/plans_progress.py --html     # страница data/plans_progress.html: шкалы, ячейки по задачам, раскрытие
python scripts/plans_progress/plans_progress.py --json     # те же данные для скриптов
python scripts/plans_progress/plans_progress.py --check --baseline plans/queue/progress-baseline.txt   # линт; красный только на новую блокирующую находку
```

Закрытый план уходит в `_archive/` (`close`); страница показывает его в свёрнутой секции «Архив». Подробности — [`scripts/plans_progress/README.md`](../scripts/plans_progress/README.md).

## Ledger — единый индекс (не перечитывай все планы)

Этот файл — **ledger** (файл учёта, машиночитаемый): агент в новой сессии читает его
ОДИН раз, чтобы узнать «что открыто», вместо перечитывания каждого плана. Таблицы
ведёт скрипт `scripts/plans_ledger.py`, а `claude-kit-claude plugin doctor` сверяет их
с файлами (`--fix` архивирует закрытый план и добавляет недостающую строку):

```bash
python3 scripts/plans_ledger.py status            # сверка: задачи N/M, фаза, находки
python3 scripts/plans_ledger.py add <plan>        # зарегистрировать / освежить строку
python3 scripts/plans_ledger.py close <plan>      # archive-on-done (git mv + строка в «Архив»)
```

Колонки: **план** — путь относительно `plans/` (ссылкой или как есть); **ветка**;
**фаза** — фаза первой открытой задачи, которая может отличаться от приоритета владельца в ORDER.
**Задачи** в строке `add` — `done/total` со всеми отложенными и заменёнными задачами. Для рабочего прогресса использовать текстовый `status --plan` и сводку. Из знаменателя они исключают также задачи с неизвестным статусом. **Статус** — `DRAFT` / `ACTIVE` / `DONE` / `ARCHIVED`
(`DONE` сверяй с git: `git merge-base --is-ancestor <ветка> main`); **обновлено** — дата.

## Активные

| план | ветка | фаза | задачи | статус | обновлено |
|------|-------|------|--------|--------|-----------|
| [constructor-maturity](2026-05-29_constructor-maturity/plan.md) | refactor/constructor-maturity | — | 0/0 | DRAFT | 2026-09-20 |
| [sql-insert-many-atomic](2026-06-05_sql-insert-many-atomic.md) | fix/sql-insert-many-atomic | — | 0/5 | DRAFT | 2026-09-20 |
| [constructor-master](2026-07-06_constructor-master/plan.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [QUEUE](QUEUE.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [backend-ctl-proof-discipline](backend-ctl-proof-discipline.md) | — | — | 8/16 | ACTIVE | 2026-09-20 |
| [backend-ctl-review-remediation](backend-ctl-review-remediation.md) | — | — | 0/16 | DRAFT | 2026-09-20 |
| [camera-robot-calibration](camera-robot-calibration.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [current-path](current-path/plan.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [dataset-circle-capture](dataset-circle-capture.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [depends-on-readiness](depends-on-readiness.md) | feat/depends-on-readiness | — | 0/0 | DRAFT | 2026-09-20 |
| [device-tree-recipe](device-tree-recipe.md) | feat/robot-vfd-services | — | 0/0 | DRAFT | 2026-09-20 |
| [draw-mode-rework](draw-mode-rework/plan.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [framework-architecture-rework](framework-architecture-rework/plan.md) | refactor/framework-architecture-rework | — | 0/11 | DRAFT | 2026-09-20 |
| [framework-layer-grouping](framework-layer-grouping/plan.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [frontend-constructor](frontend-constructor/plan.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [gui-telemetry-read-model](gui-telemetry-read-model.md) | feat/gui-telemetry-read-model | — | 0/0 | DRAFT | 2026-09-20 |
| [letter-robot-cycle](letter-robot-cycle/plan.md) | feat/pult-control-panel | — | 0/6 | DRAFT | 2026-09-20 |
| [line-sim](line-sim/plan.md) | feat/line-sim | — | 0/0 | DRAFT | 2026-09-20 |
| [observability-closure](observability-closure/plan.md) | feat/observability-closure | — | 0/0 | DRAFT | 2026-09-20 |
| [observability-dx](observability-dx.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [observability-f1-hardening](observability-f1-hardening.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [observability-review-remediation](observability-review-remediation.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [observability-roadmap](observability-roadmap.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [observability-unified-routing](observability-unified-routing.md) | — | — | 16/31 | ACTIVE | 2026-09-20 |
| [observation-port](observation-port/plan.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [otel-export](otel-export.md) | feat/otel-export | — | 8/21 | ACTIVE | 2026-09-20 |
| [pipeline-color-inspection](pipeline-color-inspection.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [proto-frontend-carve](proto-frontend-carve.md) | docs/plan-proto-frontend-carve | — | 0/0 | DRAFT | 2026-09-20 |
| [pult-control-panel](pult-control-panel.md) | feat/pult-control-panel | — | 0/0 | DRAFT | 2026-09-20 |
| [robot-calibration](robot-calibration.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [robot-place-pose](robot-place-pose.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [robot-protocol-v2](robot-protocol-v2/plan.md) | feat/robot-protocol-v2 | — | 0/0 | DRAFT | 2026-09-20 |
| [storage-stack-embedded-first](storage-stack-embedded-first.md) | feat/storage-stack-embedded-first | — | 0/11 | DRAFT | 2026-09-20 |
| [supervisor-alerting](supervisor-alerting.md) | feat/supervisor-alerting | — | 0/0 | DRAFT | 2026-09-20 |
| [supervisor-backoff-jitter](supervisor-backoff-jitter.md) | feat/supervisor-backoff-jitter | — | 0/0 | DRAFT | 2026-09-20 |
| [supervisor-strategies](supervisor-strategies.md) | feat/supervisor-strategies | — | 0/0 | DRAFT | 2026-09-20 |
| [telemetry-coherence-remediation](telemetry-coherence-remediation.md) | feat/telemetry-coherence | — | 11/12 | ACTIVE | 2026-09-20 |
| [telemetry-dashboard](telemetry-dashboard.md) | feat/telemetry-dashboard | — | 5/6 | ACTIVE | 2026-09-20 |
| [telemetry-delivery-simplification](telemetry-delivery-simplification.md) | feat/comm-system-target-architecture | — | 1/6 | ACTIVE | 2026-09-20 |
| [telemetry-publish-control](telemetry-publish-control.md) | feat/telemetry-publish-control | — | 0/0 | DRAFT | 2026-09-20 |
| [telemetry-pull-on-demand](telemetry-pull-on-demand.md) | — | — | 0/0 | DRAFT | 2026-09-20 |
| [telemetry-stage6](telemetry-stage6.md) | — | — | 11/12 | ACTIVE | 2026-09-20 |
| [transport-single-policy](transport-single-policy.md) | продолжение | — | 0/9 | DRAFT | 2026-09-20 |
| [truth-holes-closure](truth-holes-closure.md) | — | — | 13/15 | ACTIVE | 2026-09-20 |
| [word-layout](word-layout.md) | feat/word-layout | — | 0/0 | DRAFT | 2026-09-20 |
| [gui-service](2026-09-22_gui-service/plan.md) | feat/gui-service | — | 0/0 | APPROVED ред. 2 | 2026-09-22 |
| [memory-rules-delivery](2026-10-11_memory-rules-delivery/plan.md) | docs/memory-rules-delivery | phase 0 | 0/9 | DRAFT | 2026-10-11 |
| [release-1.0](release-1.0/plan.md) | docs/release-1.0-plan | phase 1 | 0/5 | DRAFT | 2026-10-25 |
| [recipe-save-noise](2026-10-26_recipe-save-noise/plan.md) | fix/recipe-save-noise | phase 1 | 0/16 | ACTIVE | 2026-10-26 |
| [draw-universal](2026-11-11_draw-universal/plan.md) | feat/draw-universal | phase 0 | 0/12 | ACTIVE | 2026-11-11 |
| [dataset-sidecar-truth](2026-11-11_dataset-sidecar-truth/plan.md) | docs/ds-1-sidecar-truth | phase 0 | 0/10 | ACTIVE | 2026-11-11 |
| [observability-signal-contracts](2026-11-21_observability-signal-contracts/plan.md) | refactor/observability-signal-contracts | phase 0 | 0/78 | DRAFT | 2026-11-21 |
| [camera-device-service](2026-10-18_camera-device-service/plan.md) | feat/camera-device-service | — | 19/47 | SUPERSEDED -> device-common-base | 2026-11-26 |
| [multicam-observability](2026-11-25_multicam-observability/plan.md) | integ/multicam-obs | — | 8/18 | SUPERSEDED -> device-common-base | 2026-11-26 |
| [device-common-base](2026-11-26_device-common-base/plan.md) | docs/camera-plan-merge | phase 1 | 0/58 | DRAFT | 2026-11-26 |
| [foundation-hardening](2026-11-28_foundation-hardening/plan.md) | docs/foundation-hardening | phase 0 | 0/1 | DRAFT | 2026-11-28 |
| [journal-unified-service](2026-11-27_journal-unified-service/plan.md) | feat/journal-unified-service | phase 1 | 27/65 | DRAFT | 2026-11-30 |
| [platform-unification](2026-12-13_platform-unification.md) | — | — | 4/5 | DRAFT | 2026-12-13 |
| [developer-tools](2026-12-13_developer-tools/plan.md) | — | — | 7/9 | ACTIVE | 2026-12-15 |
| [atlas](2026-10-04_atlas/plan.md) | feat/atlas | phase 1R | 53/82 | ACTIVE | 2026-12-15 |

## Архив

Завершённые планы → [`_archive/<YYYY-Qn>/`](_archive/) (квартал по дате в имени:
Q1=Jan-Mar, Q2=Apr-Jun, Q3=Jul-Sep, Q4=Oct-Dec). Per-quarter индекс —
`_archive/<YYYY-Qn>/README.md`.

| план | ветка | фаза | задачи | статус | обновлено |
|------|-------|------|--------|--------|-----------|

## Archive-on-done (конвенция)

План, у которого **все** задачи закрыты (остаток — только backlog или гейт будущего
релиза), покидает активный набор — `python3 scripts/plans_ledger.py close <plan>`:

1. `git mv plans/<plan> plans/_archive/<YYYY-Qn>/<plan>` — квартал по дате в имени.
2. Строка в `_archive/<YYYY-Qn>/README.md` (файл создаётся, если квартала ещё нет).
3. Строка ledger переезжает из «Активные» в «Архив» со статусом `ARCHIVED`.
4. **Никогда не удаляй** план — история `Refs:` зависит от него. **Не архивируй** план с открытыми задачами (скрипт откажет, rc=1) — держи его в «Активные».

## Why this structure

- **Plan name** (с датой) ≡ branch name ≡ `Refs:` trailer = единая нить task → code → commits → reviewer context.
- Дата в имени папки/файла — **хронологический поиск без git log** (`ls plans/` сортирует по времени автоматически).
- Agents в новой сессии восстанавливают контекст из `plans/YYYY-MM-DD_<slug>.md`, no human handoff needed.
- `git log --grep="Refs: plans/<slug>"` returns the whole task history in one query.

## Migration from old format (если есть legacy планы)

Старые планы без даты (`plans/<slug>.md` или `plans/<slug>/`) остаются как есть — конвенция применяется только к **новым** планам после внедрения. Если хочется унифицировать — переименуй вручную, добавив дату создания (см. `git log --diff-filter=A -- plans/<slug>.md` для определения даты).
