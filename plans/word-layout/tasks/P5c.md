# Task P5c — Сверка журнала диска с командой по ключу

**Статус** DONE 14.12.2026 в `96b989368`. Независимое ревью APPROVED.

[План раскладки](../../word-layout.md) · [Результаты испытаний](../../../docs/sessions/2026-12-14_device-outcomes.md) · [Пределы проверки](../../../docs/reports/2026-12-14_device-outcomes.md).

TASK: P5c — Сверка журнала диска с командой по ключу     PLAN: plans/word-layout.md
ROLE: developer
CHAIN: tester(REDS) -> developer -> reviewer

FACTS:
<!-- atlas:facts 91d35a1 -->
- Строка диска — `git grep -l -F 'job=' -- Plugins/processing/word_layout/plugin.py` → `Plugins/processing/word_layout/plugin.py`
- Парсер обмена — `git grep -l -F 'job=' -- scripts/alpha_sim/logic.py` → `scripts/alpha_sim/logic.py`
<!-- /atlas:facts -->

DESIGN:
  После приёмки P5a и R2-A1d запись о взятии диска заканчивается полем `job=<job_id>`.
  Проверка α связывает эту строку с единственной пометкой задания и номером команды в журнале обмена.
  Номер должен совпасть с записью CMD_SEQ перед CVT_JOB.
  При отсутствии ключей во всех строках обоих журналов поддерживаются старые записи.

FILES: `Plugins/processing/word_layout/plugin.py`, `Plugins/processing/word_layout/tests/test_p3_disk_journal.py`, `scripts/alpha_sim/logic.py`, `scripts/alpha_sim/tests/test_alpha_key_pairing.py`

REDS: test_missing_second_disk_does_not_shift_remaining_pairs, test_matching_uses_keys_even_if_exchange_order_differs, test_broken_key_chain_never_falls_back_to_position.

ACCEPTANCE:

Вариант D теряет строку второго диска. Оставшиеся диски должны сохранить связь со своими командами. Повторный ключ или неверная связь дают ошибку сверки. Литералы журнала проверяются в `test_p3_disk_journal.py`, сопоставление проверяется в `scripts/alpha_sim/tests/test_alpha_key_pairing.py`.

TESTS: `python -B -m pytest -m "not harness_smoke" scripts/alpha_sim/tests Plugins/processing/word_layout/tests/test_p3_disk_journal.py`

OUT OF SCOPE: Проверка связывает наблюдаемые записи. Подтверждение фактической укладки выполняется через исход задания. Чтение через backend_ctl остаётся в P9.
