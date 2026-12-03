# Прогноз красных на мутацию «двойной вызов `_purge_interval` в `wire_document_sink»

Записан ДО прогона с мутацией (check-04, блок Б, п. 3: «прогноз красных на двойном вызове запиши до прогона»).

Мутация: в `multiprocess_framework/modules/process_module/managers/observability_wiring.py` в
`wire_document_sink` после строки `setattr(svc, _PURGE_INTERVAL_ATTR, _purge_interval(config))` добавляется
второй вызов `_purge_interval(config)` с отброшенным результатом (читатель чист, побочный эффект — строка
WARNING на негодном ключе).

Прогон: `python -m pytest process_module/tests/test_purge_interval_wiring_hazards.py
process_module/tests/test_purge_interval_warning.py process_module/tests/test_journal_seam.py
process_module/tests/test_observability_document_wiring.py
process_module/tests/test_document_sweeper_hazards.py process_module/tests/test_document_sweeper_thread.py
process_module/tests/test_sweeper_unwire_real_journal.py -q` из каталога `multiprocess_framework/modules`.

Прогноз:

- Красным станет ровно ОДИН тест — `test_bad_key_at_wiring_gives_exactly_one_line` нового файла:
  строк с ключом `purge_interval_sec` станет две (`[_LINE, _LINE]`) вместо одной (`[_LINE]`).
- `test_good_key_at_wiring_gives_no_line` и `test_bad_key_with_config_check_off_gives_no_line` останутся
  зелёными: «ни одной строки» не зависит от числа вызовов читателя (годный ключ и режим `off` молчат
  при любом числе вызовов).
- В остальных шести файлах красных не будет: `test_purge_interval_warning.py` зовёт `_purge_interval` /
  `_sane_interval` напрямую (двойной вызов в сшивке его не касается); файлы сшивки и уборки подают
  `config` без негодного ключа (строк нет при любом числе вызовов).

Дата записи: 2026-12-03, до применения мутации. Чистый прогон нового файла до мутации: 3 passed
(лог `04b_wiring_clean.log`).
