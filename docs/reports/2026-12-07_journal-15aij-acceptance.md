# Приёмка 1.5a, 1.5i, 1.5j и свод 2.6 (2026-12-07)

Код трёх задач в `main` с 2026-12-02 (`f4da4a4a5`). Чек-листы ACCEPTANCE проверил ревьюер на `200551c36`; тесты,
которым не хватило окна, догнаны отдельно на `1e228e618`. Замер — `2026-12-07_journal-15i-contention.md`, стенд —
`2026-12-07_journal-acceptance-stand.md`.

## Прогоны

| Набор | Итог |
|---|---|
| `Services/journal/tests` | 805 passed |
| build_characterization и `test_journal_launch_config*` | 63 passed |
| `Services/documents/tests` | 313 passed |
| проводка уборщика и документов (hazards) | 67 passed |
| тесты пульса | 142 passed |
| шов, симметрия, проводка, `test_store_tap`, `test_journal_tools` | 85 passed |
| 10 REDS 1.5i, страж `queued`, `test_protected_policy.py`, гонка 1.5a | 22 passed |
| batch_drain, loss_summary, otel | 23 passed |
| `Plugins/io/otel_export/tests` / `Services/otel_export/tests` | 78 / 174 passed |
| `logger_module/tests` | 952 passed, 2 skipped, **1 failed** |
| `channel_routing_module/observability/tests` | 49 passed |

Единственный красный — `test_std_logger_guard`: семь голых `getLogger` в чужих файлах (C-106):
`Services/camera_device/plugin_base.py:481`, `:969`, `camera_device/session.py:51`, `code_reader/driver.py:23`,
`hikvision_camera/driver.py:63`, `hikvision_camera/service.py:13`, `frontend/widgets/chrome/run_control.py:32`.
Причины двух пропусков не смотрели.

## 1.5a

Все строки чек-листа — PASS: прежние тесты менялись только по `l1_fallback`, build-снимки только по
`protected_floor`, инъекции — по отчётам задачи.

Открыто:

- Находка F6 объяснена: дыры нет, падает плечо 10г.
- Находка F7 не закрыта: при замене `copy.deepcopy(raw)` на `dict(raw)` в `_section` тест
  `test_resolve_is_pure_with_refusals` остаётся зелёным. Саму гарантию держит
  `test_policy_hazards.py::test_resolve_result_shares_no_objects_with_inputs`.

## 1.5i

PASS: 10 REDS и страж `queued`; прежние литералы не правились; инъекции — по отчётам (59 id: 30 совпали, 23 с лишними
красными, 4 без названного красного, 1 не применена — C-C12, 1 выжила, как и предсказано, — P-10; разбор в
`2026-12-02_journal-15i-findings-fix.md`).

Отступления и пробелы:

- В `test_journal_hazards.py` кроме разрешённого `"sweep_pass"` изменена сигнатура двойника:
  `group_raises(items, deadline=None)`.
- P-10: нет теста настоящего `incremental_vacuum(pages)`.
- Замер не проверил удаление кусками: уборке было нечего удалять.

## 1.5j

PASS: Р1–Р10; прежние тесты менялись только в файлах 3 и 9; `store_tap` и `otel_export` зелёные; `close` из стока не
ждёт; фреймворк не импортирует `Services` (`sentrux check` выходит с 1 только по `no_god_files`).

Отступления и открытое:

- FAIL по букве пункта «`journal.py` — только `_counters`»: добавлены `_QUEUE_THREAD_FAILED`, ветка
  `voice_thread_failure()` и `result.get("thread_failed")`. Это правка по ревью (`40509a57a`). Лид предложил принять и
  записать отступлением.
- Лишние красные инъекций объяснены **по чтению, прогоном не подтверждены**: это следствия самих инъекций,
  предсказание было неполным.
  - И2 (поздний ответ стока после `close` по сроку не считается): поздний успешный ответ есть ещё в Р2, Р4 и Р5.
    Красный Р4 вероятностный.
  - И10 (`reset_current_journal` не обнуляет два счётчика): Р7 и `warns_once` сами зовут сброс и ждут ноль; Р9 ловит
    накопленный счётчик от прежних тестов, то есть зависит от порядка запуска.
  - Точный текст патчей И2 и И10 в отчёте 12-01 не записан, он восстановлен по описанию и набору красных.

## Находки вне этих задач

Для реестра дефектов (реестр правит координатор):

- `Services/code_reader/driver.py:23` — новое место C-106.
- `sentrux`, правило `no_god_files`: `Services/journal/tests/test_command_origin.py`,
  `Services/device_hub/tests/test_r2s1d_hazards.py`, `robot_driver_v2/ops.py`, `robot_driver_v2/driver.py`.

## Свод 2.6 (девять пунктов)

PASS: пункты 4 и 9. PASS с оговоркой: 1, 3, 5, 6, 7, 8. NOT VERIFIED: 2.

| П. | Оговорка |
|---|---|
| 1 | вердикт показан на `inspection_full`, а не на рецепте из буквы пункта; аудит смены уровня лога не показан |
| 2 | кнопка «Дальше» не нажималась; ячейки подтверждены только скриншотом |
| 3 | verdict не сверен с окном |
| 5 | кадры `inspector` стоят всё время замка; 2 с равны `sync_busy_timeout` |
| 6 | две части на разных стендах; `config_reload` дал `unverifiable` |
| 7 | «не позже 2 с» не измерено |
| 8 | ячейка «Приборы» подтверждена только скриншотом |

Единого протокола нет, в `reports/2.6.md` задачи всё ещё `STATUS: PARTIAL`. На текущем HEAD стенд 2.6 не гонялся.
