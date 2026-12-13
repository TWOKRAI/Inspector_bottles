# Аудит планов, группа B («ждут триггера»), 2026-12-09

Читающий аудит. `main` = HEAD сессии (`aac8d3adc`). Статус задач — по git (`merge-base --is-ancestor`, `git grep`), шапкам не верил.
Тесты и стенд не запускались; планы, ORDER.md, defects.md и код не правились.

## 1. Коротко

- Планов с tier `waiting` — 20; с открытыми задачами по счёту скрипта — 15 (112 строк «открыто»). Из них 8 — дубли каталога `plans/code-reader-gui/` (фазовые файлы того же плана), реально открытых строк 104.
- **ВЫПОЛНЕНЫ по git: 15 задач в 7 планах** (шапки и галочки не обновлены): topology-port-join 5, dataset-sidecar-truth 4, r2-env-isolation-defects 2, devices-tab-recipe-errors 1, framework-heartbeat-import-race 1, worker-start-honest 1, tooling-gate-self-service 1. Эти 6 планов (без dataset-sidecar-truth) можно закрывать целиком.
- УСТАРЕЛА/ОТБРОШЕНА: 3–4 (AU6, robot-calibration F4, F8-5; F8-6 закрывается с планом) и 7 «ссылок» мастер-плана (F9-4/5/11/12/17/18/21 — указатели на другие планы, не работа).
- ЖИВЫХ 1.0-задач в группе: 0. Ждущие планы целиком относятся к 2.0 (ниже строки 27a ORDER.md) или без места. В волнах 0–6 из этой группы стоит только то, что уже названо там отдельно.
- Живых 2.0: stand-recipe-switch 18, storage-stack 11 (подтверждены 1.2, 1.3), atlas-passport 9, code-reader-gui 5, device-tree-recipe 3, dataset-sidecar-truth 2, robot-calibration 1, constructor-master ≈ 25 (F9 DRAFT и F8-3/4, G7).
- НЕЯСНО: ~12 задач (storage-stack 1.1/1.4/2.x/3.x/4.1 в коде не проверялись; G7, F8-4, F9-27, 5.10).
- Не в списке 15, но tier waiting: gui-graceful-close, pult-control-panel-phase6, memory-tidy, tooling-py-modernization, robot-place-pose — разбор в §2.

## 2. По планам

«Чего ждёт» — по колонке «Триггер» §4.2 ORDER.md (`waiting_on` в JSON пуст у всех: tier берётся из ORDER, не из поля `После:`).

| План | Чего ждёт | Дождался? | Итог | Живых |
|---|---|---|---|---|
| stand-recipe-switch | 2.0 (ORDER 34): горячая смена рецепта | Нет. `recipe.activate` в `recipe/service.py:84` всё ещё СИНХРОННЫЙ, `job_id` в PM нет; R-8…R-17 открыты в defects.md | оставить 2.0; 1.4, 1.5 уже superseded | 18 |
| atlas-passport | «место не решено» (ORDER 27b: атлас-один-вход, 2026-12-08) | Нет. K1.1 (счёт Kill-2) не раньше 11-10 — срок прошёл, `K1.1.result.md` нет | слить решением владельца с atlas Phase 6 (6.0–6.2, вердикт Fable 12-08) | 9 |
| topology-port-join | «место не решено» | Нечего ждать: всё в `main` | ЗАКРЫТЬ: C16.1 `09a925a4b`, C22.1, C25/C28 слияние `b084a9712`, C28.2 `57eb95307`, C28.3 `30793f042` | 0 |
| code-reader-gui (.md и каталог) | 2.0, считыватель (ORDER 35) | Нет; камерная часть ушла в device-common-base | оставить 2.0; каталог — это фазы того же плана, не отдельный план | 5 |
| dataset-sidecar-truth | 2.0, группа датасета | Частично: 0.1, 1.1a, 1.1b, 2.1 в `main`; пауза «до конца 1.0» (handoff `222093a03`) | оставить 2.0; шапка DRAFT устарела | 2 (+4 deferred) |
| devices-tab-recipe-errors | «не начат» | Сделан: `3789e052e` (F3, ревью APPROVED) + `d89188e7b` | ЗАКРЫТЬ | 0 |
| framework-heartbeat-import-race | «не начат» | Сделан: C-92, `bf09e038a` | ЗАКРЫТЬ | 0 |
| worker-start-honest | «не начат» | Сделан: C-91, `708491c84` | ЗАКРЫТЬ | 0 |
| r2-env-isolation-defects | «не начат» | Сделан: D1 `d0994e819`, D2 `477573696` (в плане отмечены DONE, скрипт не распознал формат) | ЗАКРЫТЬ | 0 |
| tooling-gate-self-service | «задача не отмечена» | Сделана: 1.1 закрыта `81f0f9b0a`, `merge-begin/merge-end` в гейте работают | ЗАКРЫТЬ (поставить галочку) | 0 |
| robot-calibration | Р8 (железо, v2) | Нет | F4 — SUPERSEDED (решение 25; `pixel_to_robot` в `Plugins/processing/pixel_to_robot`); F5 — в 2.0 | 1 |
| device-tree-recipe | решение О-7 до Р7 | Нет. B2 жив: `cmd_device_sync_set` перебирает `new_ids` (set) без порядка носителей | оставить 2.0 | 3 |
| storage-stack-embedded-first | долгие прогоны сима / нужда в ретенции | Нет. `insert_many` в цикле без транзакции (`base_repository.py:82-95`); WAL/`synchronous` в `Services/sql` не найдены | оставить 2.0 | 11 |
| constructor-master | «закрыть таблицей по H.6» | Нет; два месяца без движения | не закрывать без решения; см. §3 | ≈39 (8 deferred отдельно) |
| gui-graceful-close | 1.0, волна 6, стенд L1b/L4 | Нет (ORDER 6.4) | оставить как есть; 6 «unknown»-строк — формат задач | 0 по счёту |
| pult-control-panel-phase6 | 1.0, 6.8 после P5a | Нет (ORDER 5.3) | оставить | 0 по счёту |
| memory-tidy | 2.0, 3.1–3.6 | 4 done, 6 deferred | оставить 2.0 | 0 открытых |
| robot-place-pose | «Р4 — делать на v2» | 3/3 done | ЗАКРЫТЬ (кандидат: все задачи DONE) | 0 |
| tooling-py-modernization | «задач в формате нет» | — | не проверял, НЕЯСНО | — |

## 3. Живые и спорные задачи

| id | План | Суть | 1.0/2.0 | Куда | Доказательство |
|---|---|---|---|---|---|
| 1.1b, 1.3, 3.1, 10.1, 10.2 | stand-recipe-switch | малые: H1 на стенде, `log_dir`, `seq` на подписчика, тексты | 2.0 | остаться | R-9, R-12, defects.md:234-238 открыты; `seq` в `delta_dispatcher` не найден |
| 1.2, 4.1, 4.2, 5.1, 6.1, 6.2, 7.x, 8.1, 9.1, 2.1, 5.2 | stand-recipe-switch | PM ведёт смену, `recipe.activate` async | 2.0 | остаться одним блоком | `service.py:84` «СИНХРОННАЯ»; `job_id` в `process_manager_module` 0 вхождений |
| 4.3, 5.1, 6.1, 6.2a/b/c, 7.2b, 7.3, 7.3b | atlas-passport | Kill-2/Kill-3, `atlas origin` | 2.0 | решение владельца: слить в atlas Phase 6 или закрыть как поглощённые | amendments 22, ORDER 27b, `docs/reports/2026-12-08_atlas-system-verdict.md` |
| 1.1, 1.2, 3.1, 3.2 | code-reader-gui | прогон на камере, ревью+инъекции 1.2, стенд, документы | 2.0 | 3.1 → device-common-base 1.5 | 1.2 код `7e1640c97` в `main`, нет ревью Opus и инъекций |
| 2.3 | code-reader-gui | секция во вкладке Services «только по слову владельца» | 2.0 | оставить | текст плана |
| 1.1c | dataset-sidecar-truth | `join_frame_truth` | 2.0 | остаться | `join_frame_truth` в коде нет, только упоминание в `scripts/alpha_sim/logic.py:358` |
| 2.3 | dataset-sidecar-truth | рецепт сима, приёмка стенд | 2.0 | остаться, после draw-universal 3.1 | — |
| F5 | robot-calibration | две камеры, автомиграция | 2.0 | в `camera-robot-calibration` (хвост) | `plans/robot-calibration.md:430`; F4 — ORDER 30 |
| E1, V1 | device-tree-recipe | чистка, удаление `devices.yaml`, qt-mcp | 2.0 | остаться; E1 ждёт О-7 | `combo.py` на месте |
| B2 | device-tree-recipe | носители раньше мостов | 2.0 | остаться (блок для stand-recipe-switch 5.1) | `plugin.py:1230-1236` set без порядка; R-10 открыт |
| 1.2, 1.3 | storage-stack | атомарный `insert_many`, WAL | 2.0, но 1.2 — реальный дефект | остаться | `base_repository.py:82-95` цикл `execute`; `git grep journal_mode Services/sql` пусто |
| 1.1, 1.4, 2.1–2.3, 3.1–3.3, 4.1 | storage-stack | JSON `data`, ретенция 14 д, CI-диалект, снапшоты | 2.0 | НЕЯСНО (в коде не проверял) | — |
| AU6 | constructor-master | перенос `test_blueprint_wire_inspector.py` | — | ЗАКРЫТЬ | файла нет в git; удалён `2942c949c` (D4) |
| G7 | constructor-master | флип флагов | — | НЕЯСНО; закрыть итогом | шаги 5–10 в `main` (`76ad4d5b` …), последний коммит плана 2026-07-16 |
| F8-3 | constructor-master | Registers⇄StateStore | 2.0 | отдельным планом по нужде (ORDER 4.2) | ADR не написан |
| F8-4 | constructor-master | один стандарт логирования | 2.0 | НЕЯСНО | — |
| F8-5 | constructor-master | `min_depth ≥ 0.65` | — | отбросить: решение владельца 2026-07-15 «depth — warning, не гоняться» | `.sentrux/rules.toml:27` = 0.53 |
| F8-6 | constructor-master | финальная сверка | — | закрыть вместе с планом | — |
| F9-4, 5, 11, 12, 17, 18, 21 | constructor-master | «Ссылка: …» на другие планы | — | закрыть как указатели; работа живёт в целевых планах | тексты задач |
| F9-23 | constructor-master | шапки = git, `BRANCH_MISSING` | — | в основном сделана | `plans_progress.py:156`, README:54 |
| F9-27 | constructor-master | ярусная карта = коду | — | вероятно сделана | `modules/tests/test_module_tiers.py`, `MODULE_TIERS.md` |
| F9-25, 26, 28, 29 | constructor-master | размер/цикл `process_manager`, база без наследников | 2.0 | слить в `framework-architecture-rework` (ORDER 42) | тот же файл `process_manager_process.py`, один писатель |
| F9-2, 3, 7, 8, 13, 14, 32 | constructor-master | каталог команд, `params_schema`, профили `backend_ctl` | 2.0 | слить в `backend-ctl-review-remediation` | пересечение с F9-12 «Ссылка» |
| F9-0, 1, 6, 9, 10, 15, 16, 19, 20, 30, 31 | constructor-master | гигиена и свойства фундамента | 2.0 | остаться DRAFT, стадия 0 не проходила | ORDER 45: «DRAFT, не закоммичен» |
| F9-22, 24 | constructor-master | WIP-лимит, линт противоречий | 2.0 | только по слову владельца (полоса М) | ORDER 45 |
| 5.10 (deferred) | constructor-master | TabSpec/TabRegistry | — | вероятно уже есть в коде | `frontend/tab_factory.py:28` импортирует `TabRegistry, TabSpec` |

Поглощение constructor-master планами `gui-constructor`/`frontend-constructor`: открытые задачи мастера — про фреймворк (F8/F9, G7), не про GUI. GUI-часть (Ф4/Ф5) ушла в gui-constructor ещё до этого аудита; ни одной открытой GUI-задачи, поглощённой ими, я не нашёл, кроме 5.10 (выше).

## 4. Решения за владельцем

1. Закрыть 6 планов целиком (topology-port-join, devices-tab-recipe-errors, framework-heartbeat-import-race, worker-start-honest, r2-env-isolation-defects, tooling-gate-self-service) и robot-place-pose: поставить DONE и убрать из §4.2 ORDER.
2. atlas-passport: слить остаток (Kill-2/Kill-3, `atlas origin`) в atlas Phase 6 «один вход», либо закрыть как поглощённый; K1.1 просрочена (должна была пройти после 11-10).
3. constructor-master: закрыть таблицей (как записано в ORDER 4.2), а F9 вынести отдельным планом или раздать: F9-25/26/28/29 в framework-architecture-rework, F9-2/3/7/8/13/14/32 в backend-ctl-review-remediation; «Ссылки» F9-* закрыть; F8-5 отбросить по решению от 2026-07-15.
4. dataset-sidecar-truth: статус DRAFT убрать (код 4 задач в `main`), оставить 2 живые на 2.0.
5. robot-calibration: F4 пометить SUPERSEDED (ORDER 30 это уже просит), F5 перенести хвостом в camera-robot-calibration.
6. storage-stack 1.2 (атомарный `insert_many`, живой дефект) — оставить в 2.0 или поднять в 1.0 (слабый кандидат, триггер «долгие прогоны сима»).
7. code-reader-gui: удалить дублирование «каталог + файл» из подсчёта (каталог — фазовые файлы).

## 5. Что я оставил открытым / ненадёжно

- Не проверял в коде: storage-stack 1.1, 1.4, 2.1–2.3, 3.1–3.3, 4.1; G7, F8-4, F9-27, 5.10 — выводы «вероятно» стоят на одном-двух признаках.
- Для F9 проверил по git только 8 из 33 задач (F9-6/9/10/16/22/24/27/31 — быстрый grep, без вывода «сделано» кроме F9-23/27). Остальные взяты из текста плана и ORDER 45.
- «Выполнена» для 15 задач — по слияниям и именам коммитов; тесты не запускал, поведение не подтверждал (в defects.md сверял только C-91/C-92).
- stand-recipe-switch: открытость R-8…R-17 взята из defects.md, где статусы могут отставать; прямо проверил только синхронность `recipe.activate`, отсутствие `job_id` и `seq`.
- В рабочем дереве есть чужие незакоммиченные правки atlas (`plan.md`, `amendments.md`, Phase 6): учёл как данные, не как факт `main`.
- tooling-py-modernization, robot-place-pose, memory-tidy, gui-graceful-close, pult-control-panel-phase6 разобраны только по счётчикам и ORDER, без чтения планов.
- Детали 1.0/2.0 по строкам ORDER.md взяты на 2026-12-01 (шапка ORDER); с тех пор строки могли сдвинуться.
