# Живой прогон JIW перед слиянием — наблюдения

Дерево: `fix/journal-purge-interval-warn`, HEAD `5ac5b8603`. Дата 2026-12-03. Прогнозы — `07-live-predictions.md`.

**Вердикт по условию слияния: PASS** (P0, P1, P3, P5 сбылись; P2 и P4 расхождения не дали). Оговорки к силе P3 и P4 — внизу.

## Важно: рецепт по умолчанию не синтетический

`region_pipeline.yaml`, процесс `camera_0`: `Plugins.sources.capture.plugin.CapturePlugin`, `device_id: 0`, `auto_start: true`.
`Plugins/sources/capture/plugin.py:273`: `self._cap = cv2.VideoCapture(self._device_id, cv2.CAP_DSHOW)`. Это открытие настоящей камеры.
Докстринг `backend_ctl/harness.py` («синтетический, без реального железа») этому противоречит. Рецепт как есть я **не запускал**.
Запускал копию во временном каталоге: у `camera_0` плагин заменён на `SyntheticFrameSourcePlugin`, имя в `wires` поправлено.
Остальные процессы без изменений. `with_base=False` (инфра `devices` не поднималась). `run_gate` взят из `system.yaml` (`true`):
линия осталась в `"state": "ready"`, команд run/start не посылалось.

## Команды

Каталог прогона `L` = `C:\Users\INNOTECH\AppData\Local\Temp\claude\65f734dde6ea3dc7\9fc2c84e-5e5c-4909-9274-becf912b5f1b\scratchpad\live`.

```
GATE=D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh
bash "$GATE" request jiw-verify stand 30 "JIW live run"     -> GRANTED until ~15:09
bash "$GATE" heavy jiw-verify bash "$L/go.sh" A             -> rc=0
bash "$GATE" heavy jiw-verify bash "$L/go.sh" B             -> rc=0
bash "$GATE" release jiw-verify                             -> RELEASED
```

`go.sh`: cwd = `L/<A|B>`, `PYTHONPATH=L/probe;<worktree>`, `JIW_PROBE_FILE`, `timeout 330 <main>/.venv/Scripts/python.exe L/run_live.py <A|B>`.
`run_live.py`: копия `system.yaml` (все три пути БД и `log_dir` — в `L/<режим>/`, плюс два ключа опыта), `BackendHarness(launcher_factory=…, port=8791)`.
Фабрика: `build_headless_launcher(recipe=<копия>, run_gate=None)`, затем `multiprocess_prototype.main._publish_journal_policy(launcher)`
(так делает настоящий запуск; сам harness политику не публикует). После старта 100 с работы, потом `h.stop()`.
`probe/sitecustomize.py` оборачивает `wire_document_sink`, `make_journal_storage`, `publish_policy` и только пишет факты в `probe.jsonl`.
Отслеживаемые файлы не менялись.

## Значения доехали, импорт из worktree

- `[run] framework: D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.claude\worktrees\jiw\multiprocess_framework\__init__.py`
- Зонд в 9 дочерних процессах: A — `purge_raw 120 sync_raw 2.0 eff 120.0`; B — `purge_raw '60' sync_raw -1 eff 3600.0`;
  файл `observability_wiring.py` у всех из worktree `jiw`.
- Хранилища: по одному открытию `documents.db` и `journal_hot.db` на каждый из 9 процессов и на запускатель, все пути в `L`.
  В B у `documents.db`: вход `-1`, действующее `2.0`.
- `publish_policy`: один вызов в каждом прогоне, `{'published': ['hot', 'main'], 'failed': {}, 'bad_routes': []}`.

## Прогнозы

| № | Наблюдалось | Итог |
|---|---|---|
| P0 | A: сшивок 9 (`sink Journal`), строк «негоден» 0 и в логах, и в консоли. N = 9 | сбылся |
| P1 | B: у каждого из 9 ровно 1 строка purge | сбылся |
| P2 | B: строк sync 10 = 9 сшивок + 1 в `logs/launcher/system.log` (`publish_policy`) | сбылся |
| P3 | Процессов без документной плоскости на стенде нет: сшили все 9. Запускатель (плоскость не сшивает) строки purge не писал | сбылся пусто, см. ниже |
| P4 | B: счётчики на +5 с, +101 с и после остановки одинаковы; последняя строка с меткой времени в консоли — 14:41:50 | сбылся (слабо) |
| P5 | `[ERROR]` / `[CRITICAL]` / `Traceback`: A 0, B 0. Прочие WARNING совпадают (31 и 31, разности пусты). Все 9 отвечают `success: true`. Остановка чистая | сбылся |
| P6 | Текст строк: `строка, нужно число; взято 3600.0` и `не больше 0; взято 2.0`; ни `"60"`, ни `-1` нет | сбылся |

Строки копией:

```
logs/launcher/system.log:  #5 2026-12-03 14:41:45,311 [WARNING] [-] S.documents.wiring: documents: sync_busy_timeout_sec негоден — не больше 0; взято 2.0
logs/camera_0/system.log:  #9 2026-12-03 14:41:49,075 [WARNING] [-] S.documents.wiring: documents: sync_busy_timeout_sec негоден — не больше 0; взято 2.0
logs/camera_0/system.log:  #10 2026-12-03 14:41:49,101 [WARNING] [-] m.m.p.m.observability_wiring: documents: purge_interval_sec негоден — строка, нужно число; взято 3600.0
```

## По процессам (инкарнация у каждого одна, перезапусков нет: 9 записей `wire`, 9 разных pid)

| Процесс | pid A | A: purge / sync | pid B | B: purge / sync |
|---|---|---|---|---|
| ProcessManager | 1460 | 0 / 0 | 2688 | 1 / 1 |
| gui (headless) | 34740 | 0 / 0 | 33676 | 1 / 1 |
| camera_0 | 26464 | 0 / 0 | 35268 | 1 / 1 |
| preprocessor | 29604 | 0 / 0 | 35836 | 1 / 1 |
| region_splitter | 10868 | 0 / 0 | 30424 | 1 / 1 |
| process_negative | 32888 | 0 / 0 | 24684 | 1 / 1 |
| process_grayscale | 12748 | 0 / 0 | 33868 | 1 / 1 |
| process_flip | 14744 | 0 / 0 | 27204 | 1 / 1 |
| stitcher | 32456 | 0 / 0 | 31276 | 1 / 1 |
| launcher (родитель, `publish_policy`) | 33368 | 0 / 0 | 31028 | 0 / 1 |

Счёт — по файлам `logs/<процесс>/system.log`. В консоли те же строки повторены (20 в B): у запускателя строка sync видна дважды,
один раз без метки времени (`documents: sync_busy_timeout_sec негоден — не больше 0; взято 2.0`) и один раз с меткой. В файле она одна.

## Подъём и остановка

- A: `[run] up in 17.6s`, `[run] stop took 1.6s`, `[run] alive after stop: [] of 9`.
- B: `[run] up in 12.8s`, `[run] stop took 1.5s`, `[run] alive after stop: [] of 9`.
- Строк harness о принудительном снятии или таймауте остановки нет. Итоговые строки «приёмники не приняли ни одной записи за прогон»
  есть от всех 9 процессов и запускателя (по две: `error_*` и `logger_*`). Порт 8791 после прогонов не слушается.

## Логи

`L\A\logs\`, `L\A\console.txt`, `L\A\probe.jsonl`; то же в `L\B\`. Конфиги: `L\<режим>\system.yaml`, `region_pipeline_synth.yaml`.
Базы: `L\<режим>\db\`.

## Не проверялось

- Рецепт `region_pipeline` с настоящим `CapturePlugin`; `base.yaml` и приборы; GUI.
- Работа линии (кадры, записи в журналы от конвейера): гейт не открывался.
- Точка входа `run.py`: запуск шёл через harness с фабрикой, повторяющей публикацию политики.
- Смена топологии на ходу (`apply_topology`), путь рецепта L2, `config_check: off`, перезапуск процесса (вторая инкарнация).
- Коды выхода дочерних процессов; содержимое баз.

## Что осталось открытым / ненадёжно

1. **P3 на этом стенде ничего не доказывает:** все 9 дочерних процессов имеют документную плоскость. Процесса без неё нет.
2. **P4 слабый:** 100 с короче периода уборки в обоих прогонах (120 с и 3600 с), второго прохода уборки не было; был ли первый, зонд
   не фиксировал. Отсутствие строки на повторных проходах здесь не проверено; по `check-04.md` его проверяли 5 проходами вне стенда.
3. Один прогон каждого варианта. Повторов нет.
4. В обрезанном выводе статуса `process_grayscale` видно `"success": true`, поле `"status"` отрезано моим пределом 300 знаков.
5. Зонд через `sitecustomize` оборачивает три функции. Поведение он не меняет, но это не «чистый» процесс.
6. Дефект вне задачи, не чинил: рецепт по умолчанию harness открывает камеру 0 (`auto_start: true`), докстринг называет его синтетическим.
   Гейт запуска harness по умолчанию выключает (`run_gate=False`). Нужна отдельная задача.

## Вердикт проверяющего — прогон принят

Разрешение владельца 2026-12-03: на вопрос «Разрешаете живой прогон и, если он пройдёт, слияние в `main`? Push делать
не буду» ответ — «хорошо».

Проверено по логам `L\A` и `L\B` пересчётом: в A строк «негоден» 0; в B по одной строке purge и sync у каждого из 9
процессов и одна строка sync у запускателя; `[ERROR]`, `[CRITICAL]`, `Traceback` — 0 в обоих прогонах; все БД и `log_dir`
во временном каталоге; плагин источника в копии рецепта — `SyntheticFrameSourcePlugin`. Дерево после прогона: в
`git status` только этот отчёт; `machine.lock` — `stand: free`.

Условие слияния (P0, P1, P3, P5) выполнено. Сила двух пунктов ограничена: P3 не на чем проверить (все 9 процессов имеют
документную плоскость), P4 не видел повторного прохода уборки.
