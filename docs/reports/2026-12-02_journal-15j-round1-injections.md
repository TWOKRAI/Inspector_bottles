# 1.5j — инъекции правок круга 1 ревью: наблюдаемое

Дерево прогона: `journal-t15j-inj` (detached, `40509a57a`). Предсказания: `docs/reports/2026-12-02_journal-15j-round1-injection-predictions.md`
(коммит `1b94553fd`). Каждый прогон — один процесс pytest через `machine_gate.sh light inspector-bottles-journal`, python — основной `.venv`,
`PYTHONPATH` — корень `-inj` дерева; `multiprocess_framework.__file__` = `...\worktrees\journal-t15j-inj\multiprocess_framework\__init__.py`.
Патч — точная замена, якорь найден ровно один раз (R4 — две замены, у каждой один якорь). Откат — копией `<файл>.orig` обратно и её удалением;
после каждой поломки `git status --short` пуст и `git diff --quiet` = 0 (`git checkout/restore/stash` не применялись).

Сокращения: `CR` = `test_batch_drain_close_race.py`, `JH` = `Services/journal/tests/test_journal_hazards.py`, `OT` = `test_otel_inflight_on_close.py`.

**Базовый прогон** (без патча, `CR` + `JH` + `OT`): собрано 105, прошло 105, 1 warning, 13.04 с.

| № | Что прогнано (собрано) | Наблюдаемые красные | Предсказано | Итог |
|---|---|---|---|---|
| R1 | `CR` + `JH` (104) | 2: `CR::test_write_without_voice_reports_thread_start_failure_instead_of_voicing`; `JH::test_thread_start_failure_voice_is_not_heard_under_journal_lock` | те же два | совпало |
| R2 | `JH` (92) | 1: `JH::test_thread_start_failure_voice_is_not_heard_under_journal_lock` (`assert [] == [('batch_drai...read', False)]`: голос не прозвучал) | то же, `heard == []` | совпало |
| R3 | `JH` (92) | 1: то же, тот же вид ошибки (`assert [] == [...]`) | то же, что R2 | совпало |
| R4 | `CR` (12) | 2: `CR::test_stdlib_join_race_on_finished_drain_thread_reads_as_gone[RuntimeError]`; `[AssertionError]` | те же два | совпало |
| R5 | `CR` + `JH` (104) | 4: `CR::test_thread_start_failure_keeps_records_queued_and_voices_once`; `CR::test_write_without_voice_reports_thread_start_failure_instead_of_voicing`; `JH::test_queued_record_survives_drain_thread_start_failure`; `JH::test_thread_start_failure_voice_is_not_heard_under_journal_lock` | 2: первый и третий из наблюдаемых | **расхождение: два красных сверх предсказания** |
| R6 | `OT` (1) | 0 (`1 passed`) | 0 красных | совпало: находка предсказана, см. ниже |

## Находки

1. **R5, два красных сверх предсказания.** При `self._thread = thread` до `start()` и без `try/except` исключение `RuntimeError: can't start new thread`
   выходит из `write` (`CR:399`, `CR:539`), поэтому красными стали и тесты голоса (`..._instead_of_voicing`,
   `..._not_heard_under_journal_lock`; у второго `assert 0 > 0` на `JH:421`). Предсказание считало их независимыми от порядка `_thread`/`start()`;
   они зависят от него через то, что `write` не бросает. Это не дефект кода, а неточность предсказания; тесты лишнего не ловят.
2. **R6, свойство не закреплено.** Убран `self._stop_inflight = 0` из `__init__` плагина `otel_export` — набор `OT` зелёный. Предсказание это
   заранее называло находкой, а не ошибкой; по предсказаниям её закрывает тест автора. Здесь не закрыто: тесты в этом дереве не пишутся.
   Какое именно чтение падало бы без инициализации (строка 514 плагина), я не проверял.

## Что осталось открытым или ненадёжным

- Каждая поломка прогнана один раз. R4 (гонка stdlib `join`) в ходе матрицы 12-01 у соседнего свойства (И3) ловилась 1 раз из 3; здесь `R4`
  красный 2 из 2 параметров, но повторов не было — детерминированность не доказана.
- R6: набор `OT` — один тест (`test_otel_stop_names_in_flight`); остальные тесты `Plugins/io/otel_export/tests` не гонялись, так что «0 красных»
  относится только к нему, а не ко всему каталогу плагина.
- R1: патч оставляет `result["thread_failed"] = True` при `voice=False` (голос теперь звучит всегда, метка остаётся). Старое поведение до круга 1,
  вероятно, метки не имело; красные одни и те же в обоих толкованиях не проверялись.
- Причины красных в R1–R4 взяты из строки `assert` в логе (`E   AssertionError: ...`), тела тестов целиком не разбирались.
- Логи прогонов: `C:\Users\INNOTECH\AppData\Local\Temp\claude\65f734dde6ea3dc7\01d6c279-3121-40e7-bca2-ce67f0607cfc\scratchpad\inj15j\round1\*.log`.

## R6 против нового сторожа

Сторож `Plugins/io/otel_export/tests/test_otel_stop_line_hazards.py::test_stop_line_without_drain_on_stop_reads_zero_in_flight`
(скопирован из `journal-t15j` в `-inj` на время прогона, после — удалён). Предсказание: с убранным `self._stop_inflight = 0` из `__init__`
плагина тест красный (`AttributeError` либо пустые строки лога), без патча зелёный. Прогон: `machine_gate.sh light`, по одному процессу pytest.

| Прогон | Результат |
|---|---|
| без патча, 1–3 | 1 passed каждый (2.30 с, 1.51 с, 1.01 с) |
| с патчем, 1–3 | 1 failed каждый: `E   AttributeError: 'OtelExportPlugin' object has no attribute '_stop_inflight'` |

Совпало с предсказанием: красный в 3 из 3, зелёный в 3 из 3. Тест собирает один случай, так что «ничего кроме него» здесь не проверялось.
После прогона `plugin.py` восстановлен из `.orig` (побайтно), `.orig` и копия теста удалены, `git status --short` пуст, кроме этого отчёта.
