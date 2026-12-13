# Аудит планов, группа A: закрытые планы с открытыми задачами (2026-12-09)

Кто: читающий аудитор (по заданию координатора `inspector-bottles-d7`). Только чтение; код, планы, `ORDER.md`, тесты и стенд не трогались.
База: `main` = `aac8d3adc`. Статус каждой задачи — по git (`git merge-base --is-ancestor <sha> main`, `git log`, `git grep` по коду), а не по шапкам.

## 1. Коротко

- Планов: **18** (`archived=false`, `tier=closed`, есть открытые задачи). Строк открытых задач: **131** (скрипт показывает 122: у `camera-device-service` счётчик скрипта не сходится со списком на 9 строк).
- **Выполнено: 82** (задача сделана, чекбокс в плане просто не отмечен).
- **Отброшено / устарело / заменено: 12.**
- **Живых-1.0: 2** (C0.5 и C6.3 — уже стоят в `ORDER.md` строка 0.1).
- **Живых-2.0: 33.**
- **Неясно: 2.**
- Главный вывод: у каждой живой задачи уже есть двойник в актуальном плане (`2026-11-26_device-common-base`, `2026-11-21_observability-signal-contracts`, `storage-stack-embedded-first`). Переносить вручную почти нечего. Нужно закрыть эти 18 шапок и убрать их из «хвостов».

## 2. По планам

| План | Итог | Живых |
|---|---|---|
| 2026-10-18_camera-device-service | закрыть, в архив; хвост уже переехал в `device-common-base` (`mapping.md`) | 17 (2 из них 1.0) |
| 2026-11-24_gui-frame-path | закрыть, в архив; остаток T11/T12/T14/T16 = GT11/GT12/GT14/GT16 в `device-common-base` | 4 |
| 2026-11-25_multicam-observability | закрыть, в архив; остаток = W2-* в `device-common-base` | 8 |
| lifecycle-graceful-stop | закрыть: отметить 1.1 выполненной, в архив | 0 |
| observability-unified-routing | закрыть шапкой DONE, в архив | 0 |
| observability-review-remediation | закрыть шапкой DONE, в архив | 0 |
| observability-f1-hardening | закрыть (уже SUPERSEDED), в архив | 0 |
| observation-port | закрыть шапкой DONE (шапка «черновик» врёт), в архив | 0 |
| telemetry-stage6 | закрыть шапкой DONE; задача 1.2 → `observability-signal-contracts` 3.9 | 1 |
| telemetry-coherence-remediation | закрыть, в архив | 0 |
| telemetry-delivery-simplification | закрыть (SUPERSEDED), в архив; 2.1 проверить | 0 (+1 неясно) |
| truth-holes-closure | закрыть, в архив; 1.3 снять | 0 |
| backend-ctl-proof-discipline | закрыть, в архив | 0 |
| 2026-06-05_sql-insert-many-atomic | слить в `storage-stack-embedded-first` (его Task 1.2), сам план закрыть SUPERSEDED | 5 |
| 2026-05-29_constructor-maturity | закрыть (SUPERSEDED), в архив | 0 |
| proto-frontend-carve | закрыть; оставить файлом-справочником (так сказано в его шапке) | 0 |
| line-sim-belt-look | закрыть, в архив (слияние `c5168660d`) | 0 |
| letter-robot-cycle | оставить замороженным или архив-справочник (решение владельца 25); остаток переписать под v2 | 0 (+1 неясно) |

## 3. Живые задачи (двойники уже есть, переносить в план не нужно, кроме последнего столбца)

| id | План-источник | Что это | 1.0/2.0 | Где уже лежит | Доказательство |
|---|---|---|---|---|---|
| 0.5 | camera-device-service | остаток М1: набор реальных кадров дисков | 1.0 | `device-common-base` C0.5 (ORDER 0.1) | `mapping.md`; сделано `15e3687a6`, `d0a990f6f`, оба в main |
| 6.3 | camera-device-service | MVS на ядре (М2), две MVS по serial (М3) | 1.0 / 2.0 | `device-common-base` C6.3 и C6.3-m3 (ORDER 0.1) | `mapping.md`; в коде прибора нет |
| 4.6a-d | camera-device-service | зеркало камер в хабе: контракт, `CameraMirrorDriver`, подписка, `camera_list_devices` | 2.0 | `device-common-base` C4.6a-d (ORDER 29) | `mapping.md`; статус pending в плане |
| 4.5 | camera-device-service | бэкенд `camera_service` `hikvision` на ядре | 2.0 | `device-common-base` C4.5 | `mapping.md` |
| 5.2 | camera-device-service | драйвер `opencv` | 2.0 | `device-common-base` 2.1 | `mapping.md` («заменена -> 2.1») |
| 5.3, 5.4, 3.4 | camera-device-service | контрактный тест по драйверам; README «как добавить вендора»; копии кадра, замер `get_frame_ms` | 2.0 | `device-common-base` C5.3, C5.4, C3.4 | `mapping.md` |
| 1.2, 1.3, 1.4, 1.7 | camera-device-service | фабрика форм `enabled_if`/`apply`; контракты команд; `introspect.registers` с `meta`; `shutdown()` детей до `kill_tree` | 2.0 | `device-common-base` C1.2, C1.3, C1.4, C1.7 (ORDER 22) | `mapping.md`; `FieldMeta.enabled_if` в коде есть (`field_meta.py:110`), значит C1.2 частично закрыта 4.2d/4.2e: сверить |
| 6.5, 6.6 | camera-device-service | приёмка наблюдаемости камер; документы и статусы | 2.0 | `device-common-base` C6.5, C6.6 | `mapping.md` |
| T11, T12, T14, T16 | gui-frame-path | схема рецепта записи; запись на диск с предзаписью; рецепт `rec_overload_synth`; архив mp4v | 2.0 | `device-common-base` GT11, GT12, GT14, GT16 (фаза 6, вопрос В3: 2.0) | `plan.md` dcb:117-122; кода `rec_overload` в `git ls-files` нет, ветка `feat/gfp-t14-rec-overload-recipe` без своих коммитов |
| W2-a2 | multicam-observability | порт `mvs`: событие `0x8001`, потерянные пакеты | 2.0 | `device-common-base` W2-a2 | `git log --grep W2-a2` пуст; `mapping.md` |
| W2-d, W2-e, W2-g, W2-h | multicam-observability | `run_fault`/`source_lost` в обзоре; ручной перезапуск ≠ супервизор; `device_select ip/index`; рецепт quad | 2.0 | `device-common-base` W2-d, e, g, h | `git grep source_lost run_fault device_host_ip` в коде — пусто |
| W2-i, W2-j, W2-k | multicam-observability | `set_config` будит подписчиков; `FieldMeta.run_locked`; авторизация команды | 2.0 | `device-common-base` W2-i, j, k (стоят «blocked» на решения CTO Р-W2-4…8) | `git grep run_locked` по `FieldMeta`: нет (есть только `run_locked_commands` — другое) |
| 1.2 | telemetry-stage6 | `ServiceContext` — разъём наблюдаемости для авторов сервисов | 2.0 | `observability-signal-contracts` 3.9 (ORDER 44) | `observability-closure` 4.5 SUPERSEDED: «класса `ServiceContext` в дереве нет»; `git grep` подтверждает |
| 1.1, 1.2, 1.3, 2.1, 3.1 | sql-insert-many-atomic | `insert_many` одной транзакцией (executemany, откат построчного обхода, тесты, приёмка) | 2.0 | `storage-stack-embedded-first` Task 1.2 (план `waiting`; в ORDER §4.2 «ждёт») | `Services/sql/core/base_repository.py:82-94` всё ещё `execute` в цикле; дефект жив |

## 4. Решения за владельцем

1. Закрыть и убрать из `plans/` 15-16 планов пачкой (все, кроме `proto-frontend-carve` и `letter-robot-cycle`). Отдельного решения не требуют: ORDER §4.3 уже называет их «кандидаты в `_archive/`» (решение О-8).
2. `letter-robot-cycle` (задачи 1.1-1.5, 2.1): оставить замороженным как справочник или в архив. Без решения владельца не двигаю.
3. `sql-insert-many-atomic`: дефект «вставка без транзакции» жив. Оставить в 2.0 (план `storage-stack` в ожидании) или поднять в 1.0, если ретенция телеметрии/журнала упрётся в него.
4. `GT14` (рецепт `rec_overload_synth`): в `device-common-base` стоит «код готов, закоммитить сейчас» (вопрос В3), но в `main` и в ветке `feat/gfp-t14-rec-overload-recipe` его нет. Файлы лежат вне git (`gfp-t14-dev`). Решить: коммитить или отпустить.
5. Блокеры `W2-i/j/k` (Р-W2-4…8) висят на решениях CTO; в 1.0 не входят.

## 5. Что я оставил открытым / ненадёжно

- Проверка по каждой задаче на разной глубине. Жёстко (хэш в `main` + чтение кода): `camera-device-service` 2.3a-2.4, 6.1; `gui-frame-path` T1-T13; `lifecycle-graceful-stop` 1.1; `observability-unified-routing` (2.3, 2.3b, 2.9, 5.2, 5.4, 5.5, 5.6, 5.7, 5.13, 8.7); `observability-review-remediation` D1-D8, E1-E3, F1; `backend-ctl-proof-discipline`; `observation-port` 0.2.
- `observability-f1-hardening` (16 задач) отмечены выполненными **через `observability-roadmap`**: по его таблице трассировки этапы 1-5 приняты (переприёмка раунд 3, оси 3=8, 5=9, `8fae4034`, `0163f652`, `91b518e4`, `e1396c4f` в main). Каждую из 16 задач по отдельному коммиту я не сверял.
- `observation-port` 2.4: в плане не отмечены чекбоксы «live: поддерево исчезло за ≤3 тиков» и «финальное ревью Fable». Ф1+Ф2 слиты (`cca8ae152`), вердикт ревью есть (`44cb7065f`, `ab38cea8a`), но самих чисел «живой стенд» я не видел. `observation-port` 0.2 отнесена к `6e1a5bec7` по сообщению коммита, не по диффу.
- `observability-review-remediation` C1 («стат-разъём») — перенесена в `telemetry-stage6` (1.1). Что 1.1 закрыта, взято из текста плана («1.1 закрыта раньше») и счётчика 11/13, отдельно её коммит не искал.
- `telemetry-coherence-remediation` 3.2: шаг 3 (watcher фанит правку) roadmap называет устаревшим («закрыт 5.11.f»). Сам шаг 5.11.f я не нашёл отдельным коммитом: нашёл только `eca161a10` (5.11.a-c,g) и `76704d051`.
- `telemetry-delivery-simplification`: 1.2, 3.2 подтверждены кодом (нет `_state_multiplexer`; `process_monitor.py:721-750`), 3.1 косвенно (`avg_fps` читает `processes.{p}.state.fps`). **2.1 (fail-loud IO→Qt) не проверена** → «неясно».
- `proto-frontend-carve`: 6 задач засчитаны по `frontend-constructor` Ф2 (`d6faaa80`, `presentation.yaml`, `frontend/run.py` есть). Инвариант `backend→frontend` в `.sentrux/rules.toml` нашёл по комментарию (строки 294-295), правило целиком не читал. Задачу 3.1 (STATUS/README) не проверял.
- `letter-robot-cycle`: 1.1 — по наличию `use_linear` в `pixel_to_robot` (коммит `5eba0b8b8`, «checkpoint»), а не по приёмке с мм-точками. **1.3 (энкодер в момент триггера линии) — не нашёл, куда она делась в v2: «неясно».** 1.2, 1.4, 1.5, 2.1 — «устарели» по решению владельца 25 и ORDER (в v2 возврат и смена инструмента — программы на ПК), не по коду.
- `truth-holes-closure` 1.3: `FW_GUI_STATE_BATCH` в коде нет; задача «опциональная, по замеру», замера нет. Это «отброшена» по умолчанию.
- `camera-device-service` 1.7 (`shutdown()` детей до `kill_tree`): `mapping.md` сам пишет «не сверено»; `INSPECTOR_LOG_DIR` закрыл `4b8da041c` (в main), про `shutdown()` не выяснял.
- Первая попытка поиска `grep -r` по всему дереву запустилась в фоне и осталась без результата (нарушил правило «только `git grep`»; на выводы не повлияла; процесс уже завершился).
- Тесты, стенд, плагины `reviewer` не запускались; все «выполнено» — по git и чтению, не по прогону.
