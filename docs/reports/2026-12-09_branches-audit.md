# Аудит веток: что не в main, почему и что можно удалить

Дата: 2026-12-09. `main` = `aac8d3adc`. Собрал координатор `inspector-bottles-d7`. Только чтение: ни одна ветка и ни одно дерево не удалены и не изменены.

## Коротко

- Локальных веток **265** (с `main`), удалённых `origin/*` **121**, рабочих деревьев **31**.
- **170** уже влиты в `main` (из них 6 ещё держат рабочие деревья).
- **37** не влиты по хэшу, но все их коммиты есть в `main` в другом виде (rebase, squash, cherry-pick): `git cherry` не нашёл ни одного уникального.
- **57** с уникальными коммитами: часть — живая работа, часть — старые черновики, часть — древняя история до чистки.
- Рабочее дерево `main`: **147 неотслеженных или изменённых файлов** (чужие пробы, отчёты, правки ORDER и Атласа).

## 1. Живая работа — НЕ удалять (11 + R2-DAY)

Волна «стоп и серво»; в `main` пока нет, ждут слияния по слову владельца.

| Ветка | Рабочее дерево | Что |
|---|---|---|
| `feat/kimi-servo` | kimi-servo | F1a, F1s, F1t, F1p-R, F1g (ревью APPROVED), основная ветка волны |
| `feat/f1b-impl` | f1b-dev | F1b: сейчас идёт; в дереве 1 незакоммиченный файл |
| `feat/f1t-impl` | f1t-dev | F1t, уже влита в kimi-servo (`ea5c7a2ce`); можно убрать после слияния волны |
| `tests/f1b-blind` | f1b-tester | слепые тесты F1b (29) |
| `tests/f1t-blind` | f1t-tester | слепые тесты F1t |
| `tests/f1s-blind` | f1s-tester | слепые тесты F1s |
| `tests/f1pr-blind` | f1pr-tester | слепые тесты F1p-R, 1 файл не закоммичен |
| `feat/f1pr-impl` | f1pr-dev | F1p-R |
| `feat/rio1-impl` | rio1-dev | RIO1, ревью APPROVED, в ORDER не упомянута |
| `tests/rio1-blind` | rio1-tester | слепые тесты RIO1 |
| `docs/servo-review` | review-servo-f1 | планы, задания, передачи серво-полосы |
| `fix/robot-day-servo-off` | r2-day | R2-DAY (ORDER 2.2); отстала на 1159 коммитов, нужен rebase |

После слияния волны в `main` все слепые тесты-ветки (`tests/*-blind`) и `feat/f1*-impl` станут лишними: удалять вместе с деревьями.

## 2. Можно удалять сразу: влиты в main

**164 веток без рабочих деревьев** (`git branch -d` удалит без `-D`, потому что git сам проверит слияние):

`backup/servo-215-pre-rebase`, `dev/link-default-off`, `dev/packet-1500`, `dev/redtest-decl`, `dev/w1-a`, `dev/w1-b`, `dev/w1-c`, `dev/w2-a`, `dev/w2-c`, `dev/w2-c2`, `dev/w2-c2c`, `dev/w2-t1`, `docs/camera-4.2d-4.2e-status`, `docs/camera-journal-design`, `docs/camera-order-note`, `docs/camera-plan-merge`, `docs/config-validation-analysis`, `docs/device-common-base`, `docs/dsf-n6-state-path-adr`, `docs/foundation-hardening`, `docs/hub-signals`, `docs/journal-210-merged`, `docs/journal-53-close`, `docs/journal-memory-lessons`, `docs/plans-sync-2026-10-12`, `docs/premerge-test-scope`, `docs/queue-transfer`, `docs/refactor-mcp-rule`, `docs/robot-device-architecture`, `docs/run-state-2-5`, `docs/run-state-lane-f-close`, `docs/system-run-state-approve`, `feat/camera-device-service`, `feat/camera-device-w2`, `feat/dcb-c61-stand-probe`, `feat/dsf-f1c-preempts`, `feat/dsf-f1k-keyed-preempt`, `feat/dsf-f3-condition-codes`, `feat/gfp-t1-latest-mailbox`, `feat/gfp-t10-frame-buffer-plugin`, `feat/gfp-t13-source-queue`, `feat/gfp-t14-rec-overload-recipe`, `feat/gfp-t2-frame-pump`, `feat/gfp-t3-wiring`, `feat/gfp-t4-metrics`, `feat/gfp-t5-deferred-copy`, `feat/gfp-t5-tester-base`, `feat/gfp-t6-cheap-frame`, `feat/gfp-t7-synth-recipe`, `feat/gfp-t8-capture-time`, `feat/gfp-t9-frame-buffer`, `feat/journal-2-10-audit-summary`, `feat/journal-53a-fallback`, `feat/journal-admin-commands`, `feat/journal-bench-final`, `feat/journal-collapse`, `feat/journal-command-observer`, `feat/journal-command-refuse`, `feat/journal-contract`, `feat/journal-diagnostics`, `feat/journal-enable`, `feat/journal-envelope`, `feat/journal-envelope-node`, `feat/journal-feed`, `feat/journal-groups`, `feat/journal-losses`, `feat/journal-mcp`, `feat/journal-names-impl`, `feat/journal-old-form`, `feat/journal-passport`, `feat/journal-policy`, `feat/journal-protection`, `feat/journal-read-reservation`, `feat/journal-routes`, `feat/journal-safeguard`, `feat/journal-seam-read`, `feat/journal-sections`, `feat/journal-selector`, `feat/journal-service`, `feat/journal-sql`, `feat/journal-storage-suite`, `feat/journal-sweeper`, `feat/journal-unknown-impl`, `feat/journal-window`, `feat/lifecycle-stop-window`, `feat/memory-plugin`, `feat/pipeline-node-timing`, `feat/pult-belt-speed`, `feat/robot-hub-request-stop`, `feat/robot-v2-t37`, `feat/robot-v2-t53e`, `feat/run-state-2-10`, `feat/run-state-2-15-servo-ready`, `feat/run-state-2-2d`, `feat/run-state-2-2e`, `feat/run-state-2-6`, `feat/run-state-2-8f`, `feat/tooling-gate-self-service`, `feat/tooling-machine-gate-hook`, `fix/c36-fresh-queues`, `fix/day1-capture-traps`, `fix/dcb-h2-plate-fallback`, `fix/dcb-h4-lost-frames`, `fix/dcb-h5-probe-no-frame`, `fix/dcb-h9-mvs-driver-name`, `fix/frame-saver-save-now`, `fix/gfp-merge-gates`, `fix/journal-import-cycle`, `fix/lane-t-win-baseline`, `fix/launcher-c76`, `fix/layer-render-before-1.0`, `fix/lifecycle-c60`, `fix/memory-tags-robot`, `fix/modbus-link-drop`, `fix/robot-servo-intent`, `fix/robot-sim-zero-path`, `fix/robot-stop-gate`, `fix/seed-safe-hooks`, `fix/splash-stall-timeout`, `fix/t55-green-main`, `fix/vfd-draw-lock`, `fix/vfd-reply-envelope`, `integ/dcb-phase1`, `integ/gfp-phase-a`, `integ/gfp-phase-b`, `integ/multicam-obs`, `merge/c30-11of17`, `merge/journal-step1`, `plan/mco-wave2`, `refactor/memory-t1`, `refactor/memory-tidy`, `test/dcb-h3-plate-wrap`, `test/journal-diagnostics`, `test/journal-window`, `test/vrc-platform-probe`, `tests/gfp-t1-blind`, `tests/gfp-t10-blind`, `tests/gfp-t13-blind`, `tests/gfp-t14-blind`, `tests/gfp-t3-blind`, `tests/gfp-t4-blind`, `tests/gfp-t6-blind`, `tests/gfp-t8-blind`, `tests/gfp-t9-blind`, `tests/layer-render-6.2-blind`, `tests/lifecycle-1.1-blind`, `tests/lifecycle-1.11-blind`, `tests/lifecycle-c60-blind`, `tests/line-sim-6.5-blind`, `tests/ls-12h-blind`, `tests/robot-v2-t32-blind`, `tests/robot-v2-t36-blind`, `tests/robot-v2-t52-blind`, `tests/robot-v2-t534-blind`, `tests/run-state-2-6-blind`, `tests/run-state-2-8f-blind`, `tests/splash-stall-blind`, `worktree-agent-a3de46e9e9d2558da`, `worktree-agent-a47364853dea5e62e`, `worktree-agent-a584c4d62d62083c0`, `worktree-agent-a66596ecc7e040d83`, `worktree-agent-a8ebefc745d8f3f03`, `worktree-agent-aa0d96a9ca0286231`, `worktree-agent-aab2093207e1555fe`

**6 влитых веток с рабочим деревом** (сначала `git worktree remove`, и если в дереве есть незакоммиченное, спросить владельца):

- `feat/camera-prep-kimi` ← `D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/cam-prep`
- `feat/journal-unified-service` ← `D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/journal`
- `feat/kimi-journal` ← `D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-journal`
- `feat/kimi-small` ← `D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/kimi-small`
- `fix/journal-purge-interval-warn` ← `D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/jiw`
- `worktree-agent-ad34d74f4fe8f3eae` ← `D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/.claude/worktrees/agent-ad34d74f4fe8f3eae`

## 3. Можно удалять: не влиты по хэшу, но всё содержимое уже в main (37)

Нужен `git branch -D` (git сам их не признаёт влитыми). Проверка: `git cherry main <ветка>` без строк `+`.

`backup/r2s1-85b84d815`, `backup/r2s1-ddda95174`, `backup/robot-v2-t53-pre-rebase2`, `backup/servo215-c8290810d`, `docs/journal-26-summary`, `docs/journal-page`, `feat/journal-bench16`, `feat/journal-bench17`, `integ/213-214`, `integ/24-stand`, `integ/25-c125`, `integ/c36-stand`, `integ/run-state-ui`, `test/c36-acceptance`, `test/c36-retire-blind`, `test/idle-displays-blind`, `test/inbox-watch-blind`, `test/jiw-read-field`, `test/journal-28-pairing`, `test/journal-names`, `test/journal-safeguard`, `test/journal-unknown`, `test/paused-by-blind`, `test/presence-watch-blind`, `tests/c30-115-blind`, `tests/c55a-blind`, `tests/foundation-c53-blind`, `tests/gate-self-service-blind`, `tests/lr03-blind`, `tests/memory-plugin-blind`, `tests/robot-servo-blind`, `tests/robot-v2-t53e-blind`, `trial/journal-premerge`, `worktree-agent-a175e9c4418a239a5`, `worktree-agent-a22c5e484230fff6a`, `worktree-agent-ab82927f9ee078ceb`, `worktree-agent-abfd5c35b81238cd4`

## 4. Старьё с уникальными коммитами — решает владелец

Содержимое не в `main` по хэшу; ниже оценка по файлам (одинаковы ли файлы ветки и `main`).

| Ветка | Дата | Что | Оценка | Рекомендация |
|---|---|---|---|---|
| `docs/plans-review` | 2026-11-30 | docs(plans): все планы в таблице §4, полосы волн н | 114 файлов, 81 уже как в main | владелец: проверить, что нужное влито |
| `docs/queue-transfer-3` | 2026-11-30 | chore(plans): пробный вариант переноса без четвёрт | пробный вариант переноса очереди, 1 коммит | удалить |
| `docs/layer-render-status` | 2026-11-27 | docs(handoffs): layer-render — передача и промт по | 1 handoff от 11-27, промт выполнен, документ устарел (отчёт полосы 25) | удалить |
| `backup/r2-servo-86ce2ec0e` | 2026-11-26 | fix(services): R2-S1, замечания 2-5 ревью — гонка  | копия до rebase R2-S1, 30 из 45 файлов как в main | удалить после проверки владельцем (бэкап) |
| `dev/w2-b` | 2026-11-25 | chore(code_reader): W2-b/b1 — замороженный код, НЕ | «замороженный код, НЕ проверен»; 8 файлов | владелец: W2-b в 2.0, DEFERRED |
| `tester/w1-a` | 2026-11-25 | test(camera_device): слепые тесты личности и здоро | 1 файл отличается от main | проверить и удалить |
| `tester/w1-b` | 2026-11-25 | test(code_reader): слепые тесты живой записи тригг | файл идентичен main | удалить |
| `tester/w1-c` | 2026-11-25 | test(process_module): слепые тесты имени процесса  | файл идентичен main | удалить |
| `feat/arch-map` | 2026-11-07 | fix(nav_bench): тест stdin-двойника читает и пишет | 2 коммита nav_bench, идентичны с c82; есть на origin | удалить (есть на origin) |
| `fix/lifecycle-boot-stop-c82` | 2026-11-07 | fix(nav_bench): тест stdin-двойника читает и пишет | те же 2 коммита, на origin | удалить (есть на origin) |
| `feat/atlas-lookup-map` | 2026-11-06 | docs(plans): трек атласа на паузе — видение, верди | Атлас на паузе, 8 коммитов; в дереве `atlas-map` | оставить, пока лид Атласа не решит (Фаза 6) |
| `fix/recipe-save-noise` | 2026-11-06 | fix(recipe): service.save и RecipeEngine.save/load | 9 файлов, не в main; в дереве `lane-d-c30` 3 незакоммиченных файла | владелец: сверить с C-30, не удалять вслепую |
| `tests/c30-110-blind` | 2026-11-02 | test(camera): C-30 1.10 — приёмочные тесты слепого | слепые тесты C-30 1.10, 1 файл отличается; 1 незакоммиченный | владелец: после решения по C-30 |
| `tests/lifecycle-1.9b-injections` | 2026-10-26 | test(process_manager): T1.9b — предусловие H1/H3/H | инъекции T1.9b, 7 из 21 файлов как в main | проверить и удалить |
| `backup/robot-v2-t53-pre-rebase-2026-10-19` | 2026-10-18 | docs(handoffs): полоса Р2 — T5.3 круг 2 решён, код | копия до rebase T5.3 | удалить после проверки (бэкап) |
| `feat/robot-v2-t53b` | 2026-10-18 | feat(robot-comm): удаление программ, слабые замки, | T5.3b, код не начат на 10-18 | удалить: задача переписана |
| `test/robot-v2-t53a-tester` | 2026-10-18 | docs(plans): T5.3 бриф ред. 3 — стадия 0 р.2 (25 п | брифы и тесты T5.3a | удалить после проверки |
| `test/robot-v2-t53b-tester` | 2026-10-18 | test(device-hub): T5.3a слепые тесты приёмки M1 —  | слепые тесты T5.3a | удалить после проверки |
| `fix/t55d-qt-gc` | 2026-10-03 | fix(tests): сборка Qt-мусора по метке новизны видж | Qt-мусор, 4 коммита от 10-03 | проверить и удалить |
| `tests/t55d-blind` | 2026-10-03 | test(framework): слепая приёмка Task 5.5d — Qt-мус | слепая приёмка 5.5d | проверить и удалить |
| `tests/t47d1-blind` | 2026-10-02 | test(overflow): failing blind tests for Task 4.7d- | слепые 4.7d-1 | проверить и удалить |
| `tests/t47d4-blind` | 2026-10-02 | test(robot_control): failing blind tests for Task  | слепые 4.7d-4 | проверить и удалить |
| `worktree-agent-a60f8dcb20f9133a4` | 2026-07-27 | feat(observability): эксперимент 2.2 — маркер уста | эксперимент 2.2 от 07-27 | удалить после проверки |
| `feat/cross-tab-process-create` | 2026-05-27 | feat(prototype): cross-tab создание процессов + де | cross-tab, 05-27 | удалить после проверки |
| `feature/registers-field-objects-pydantic-v2` | 2026-03-04 | Add architecture documentation for App, Core, Comp | история до чистки (файлы не общие с main) | оставить на origin, локальную удалить |
| `prototype` | 2026-03-02 | chore: save current state before registers refacto | история до чистки (файлы не общие с main) | оставить на origin, локальную удалить |
| `new_worker` | 2026-02-09 | Что то непонятное | история до чистки (файлы не общие с main) | оставить на origin, локальную удалить |
| `имя_ветки` | 2025-11-18 | начало новой структуры | история до чистки (файлы не общие с main) | оставить на origin, локальную удалить |
| `hikvision` | 2025-11-13 | Новые командный менеджер и логер | история до чистки (файлы не общие с main) | оставить на origin, локальную удалить |
| `new_preobrazovanie` | 2025-10-28 | что то не рабочее | история до чистки (файлы не общие с main) | оставить на origin, локальную удалить |
| `fix/graph` | 2025-08-14 | добавил чтоб можно было разрешение оси Х делать | история до чистки (файлы не общие с main) | оставить на origin, локальную удалить |
| `threading` | 2025-08-14 | 1 | история до чистки (файлы не общие с main) | оставить на origin, локальную удалить |

### Древняя история (13 веток, 03–04 2026, 100–320 коммитов; есть на origin)

`clean_v3`, `experiment_v3`, `feat/phase-3-multi-camera-router`, `feat/phase-5a-chain-mvp`, `feat/phase-7`, `feat/phase-8-graph-editor`, `feat/phase4b-plus-middleware`, `feat/widgets-reorg`, `feature/region`, `feature/style_ui`, `manual_refactored`, `master`, `refactor/data-schema-v2`

Это ветки до перехода на нынешнюю структуру (v1/v2 удалены, `e128b930`). Локально удалить безопасно, потому что `origin` хранит копию. Удалять ли их на origin, решает владелец отдельно (это push).

## 5. Рабочие деревья без ветки или с незакоммиченным

| Дерево | Что | Рекомендация |
|---|---|---|
| `cto-servo` | detached, 9 незакоммиченных файлов, 12-05 | спросить, не работа ли CTO |
| `lane-d-c30-tester-14` | detached, чистое, 11-06 | удалить |
| `r2-day-tester` | detached, 2 незакоммиченных, 11-27 | спросить |
| `agent-ad34d74f4fe8f3eae` | ветка влита, 1 незакоммиченный | проверить, удалить |
| `lane-d-c30` | ветка `fix/recipe-save-noise` не влита, 3 незакоммиченных | не трогать до решения по C-30 |
| остальные влитые (`cam-prep`, `jiw`, `journal`, `kimi-journal`, `kimi-small`) | чистые | удалить |

## 6. Удалённые ветки `origin/*`

Всего 121; влиты в main: 85. Удаление на origin — push, нужно слово владельца; мной не делается.

## 7. Как удалять безопасно (после слова владельца)

1. Сначала копия всего: `git bundle create ../branches-2026-12-09.bundle --all` (одним файлом, ничего не теряется).
2. Деревья: `git worktree remove <путь>` для чистых; с незакоммиченным спросить.
3. Влитые: `git branch -d`; не влитые, но эквивалентные из раздела 3: `git branch -D`.
4. Живую работу раздела 1 и всё из раздела 4 с пометкой «владелец» не трогать.

## Что я оставил открытым / ненадёжно

- «Эквивалентно» — по `git cherry` (хэш изменений), а не по смыслу: если коммит правили при переносе, он может числиться как уникальный (раздел 4) — это ошибка в безопасную сторону.
- Оценка «файл как в main» ничего не говорит о смысле: файл мог позже измениться. Решения «удалить после проверки» в разделе 4 нужны человеку или `reviewer`, а не мне.
- Деревья проверялись только на число незакоммиченных файлов, содержимое не смотрел. В главном дереве 147 таких файлов, не мои.
- Не проверял, читает ли какой-либо документ эти ветки по имени (например, ORDER ссылается на `fix/robot-day-servo-off`, `feat/kimi-servo`).
