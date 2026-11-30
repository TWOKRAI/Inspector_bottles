# Малая задача перед днём №1: результат поломок

Дерево `day1-traps-i`, `015591cbf`. Предсказания: `2026-11-30_day1-capture-traps_injections.md` (не менялись).

## Прогон

- Набор один для всех поломок, без `-k`: `Plugins/io/frame_saver/tests` и четыре файла `scripts/tests`
  (`test_letters_baseline.py`, `test_letters_baseline_guards.py`, `test_letters_baseline_guards_hazards.py`,
  `test_day1_capture_check.py`).
- Два процесса pytest на каждую поломку: общий запуск по двум каталогам gate относит к `heavy`. Первый процесс gate
  отнёс к `medium`, второй прошёл как `light`. Кода 75 не было.
- `PYTHONPATH` = корень `day1-traps-i`; импорт `multiprocess_framework` и `frame_saver.plugin` — из этого дерева.
  `PYTHONDONTWRITEBYTECODE=1`.
- Поломка — точная замена строк с ожидаемым числом совпадений; откат из сохранённых байтов.

| Базовый прогон | collected | passed | skipped | failed |
|---|---|---|---|---|
| до поломок | 96 | 95 | 1 | 0 |
| после последнего отката | 96 | 95 | 1 | 0 |

Пропуск — тест на данных сима (в worktree нет `data/`). После отката `git status` был чистым.

## Наблюдение

«S» = `test_frame_saver_overwrite_hazards.py`, «G» = `test_letters_baseline_guards_hazards.py`.

| № | Предсказано | Наблюдалось (красные) | Совпадение |
|---|---|---|---|
| I1 | только hazard a045_000005 | S `prefix_change_rescans_beyond_first_free_number` | да |
| I2 | F7 | F7 | да |
| I3 | F3, F6, hazard A045 | F3, F6, S `taken_name_is_checked_on_disk`, S `save_now_flush_concurrent` | частично: лишний тест двух потоков |
| I4 | F8 | F8 | да |
| I5 | F6 | F6 | да |
| I6 | F4 | F4 | да |
| I7 | hazard A045 | S `taken_name_is_checked_on_disk`, S `failing_name_check_is_reported` | частично: лишний тест отказа |
| I7b | (вариант I7) | F3, F6, F8, S `taken_name…`, S `save_now_flush…`, S `failing_name_check…` | нет |
| I8 | L1, hazard 513/none | L1, G `none_rejects_side_513` (513×100, 100×513) | да |
| I9 | L2, hazard 512/pipeline | L2, G `pipeline_rejects_side_512` (512×400, 400×512) | да |
| I10 | hazard 512 (обе стороны) | G `none_accepts_side_512`, G `pipeline_rejects_side_512` (2) | да |
| I11 | L3 | L3, G `pipeline_takes_side_513_as_full_frame` | частично: лишний тест границы |
| I12 | L4 | L4 | да |
| I13 | L5 | L5 | да |
| I14 | L6 `--help` | L6 `--help` | да |
| I15 | L6 `day1_capture_check` | L6 `day1_capture_check` | да |

Гарантий с нулём красных среди I1–I15 нет.

## Расхождения

- **I3.** Тест двух потоков заранее кладёт чужие `frame_000002/005/040.png`. Без проверки картинки они затираются.
- **I7.** Мутант берёт свежий листинг папки и сравнивает имена строками. Он больше не зовёт `Path.exists`, а
  `failing_name_check` вызывает отказ именно через `Path.exists`. Этот красный — связь теста с реализацией, а не
  гарантия про регистр имён. Гарантию регистра держит один тест: `taken_name…`.
- **I7b.** Буквальное чтение «по набору имён из скана»: снимок на момент скана. Он теряет сразу три свойства: семантику
  ФС, свежесть и `.json`. Отсюда F3, F6, F8. Это шире одной гарантии, поэтому основной вариант — I7.
- **I11.** Тест 513/pipeline ждёт именно сообщение «круг не найден».

## Открыто

- Тест гарантии регистра (`taken_name…`) пропускается на файловой системе, различающей регистр: там I7 даст по этой
  гарантии ноль красных.
- В матрице нет поломок для двух гарантий: `self._lock` вокруг сохранения и одно чтение префикса и расширения за
  сохранение (А2).
- Снятие `self._lock` охраняется: `test_write_sidecar_runs_under_lock` и
  `test_two_flushers_never_overlap_in_save_frame` (`test_frame_saver_sidecar_hazards.py`) краснеют
  (воспроизведено один раз вне матрицы, `Plugins/io/frame_saver/tests`: 2 failed, 63 passed). Мой тест двух
  потоков без lock остаётся зелёным.
- Для А2 теста нет: нужен тест, который меняет регистр между сканом и составлением имени.
