# Ревью журнала (Fable): воспроизведения

Снимок кода: 808a5ce19, дерево .claude/worktrees/journal-fable. Дата: 2026-11-28.
Запуск: cd в дерево; PYTHONUTF8=1 PYTHONPATH=<корень дерева> QT_QPA_PLATFORM=offscreen;
bash scripts/machine_gate.sh medium inspector-bottles-f9-journal .venv/Scripts/python.exe <файл>.
Файлы проб рядом: pc.py (общее), pa.py (S1, S2), pb.py (S3-S6), pd.py (S7-S10). Базы: db/. Логи stderr: pa.err, pb.err, pd.err.
SQL-хранилище везде настоящее (Services.documents.wiring:make_journal_storage), журнал настоящий (make_journal_sink).

## Наблюдения (вход -> выход)

S1 необъявленное имя журнала. 300 записей в known (срок 1 с, потолок 10) и 300 в typo_jornal, ts=1000.0; purge_expired().
- память: removed=300 known_left=0 typo_left=300 unknown_journal_writes=300 typo_delivery=sync
- SQL (политика опубликована): removed=50 known_rows=0 typo_rows=50

S2 часы и ts писателя. Журнал verdict: retention_sec 30 суток, protected true; 100 записей.
- обычная уборка removed=0; record(ts=0) принят seq=101; следующая уборка removed=1; bad_field_values=0
- purge_expired(now=сейчас+400 суток): removed=100, строк осталось 0 (защищённый журнал)
- в stats нет счётчика удалённых уборкой и нет последней ошибки (ключи журнала: accepted, collapsed, delivery, disabled,
  dropped_queue, lost_sink, queue_depth, rejected_closed, retried, written)

S3 файл заперт соседом (BEGIN IMMEDIATE), busy_timeout_sec=1.0 (умолчание 5.0).
- sync record -> seq=0 за 1.18 с; второй -> seq=0 за 1.16 с
- purge_expired() при 4 журналах со сроком -> removed=0 за 4.74 с
- read -> 1 запись, error=None, 0.004 с; stats 0.003 с; verdict accepted=3 written=1 lost_sink=2
- queued: 50 записей, close(2.0) -> written 0, lost 50, pending 0 за 2.01 с
- через 6 с после снятия замка: строк q в файле 50; счётчики q: written 0, lost_sink 50, retried 1
- лог: журнал verdict: запись не удалась: RuntimeError (класс причины OperationalError в строку не попал)

S4 файл повреждён.
- на старте: make_journal_sink бросил DatabaseError: file is not a database
- дальше journal_of(services) отдаёт NullJournal: 5 record -> NullJournal.dropped=5;
  document_plane_report -> declared False, without_sink 0, dropped 0; status_report: не пишет: журнал процесса не сшит
- на ходу (первые байты файла затёрты): record -> seq=0; read -> error code storage_error, detail RuntimeError; lost_sink=1

S5 рестарт. 5 записей, close, новый журнал, 5 записей, чтение после старого курсора:
- записей 5, lost False, seq 1..5, pos 6..10, boot сменился
S6 после close() и одного read() файл удаляется без отказа.

S7 процессы. 4 процесса по 200 sync-записей в один файл: 8.1 с; у каждого принято 200, lost_sink 0;
строк 800, разных pos 800, pos 1..800.
- процесс записал 1000 queued-записей и убит os._exit: строк в файле 0 из 1000
- процесс записал 100 sync-записей и убит: в файле 100 из 100

S8 цена. Выключенный журнал 2383 нс на record; NullJournal 368 нс; память sync 29.6 мкс; память queued 27.5 мкс;
SQL sync 7.59 мс на record на потоке писателя.
- SQL queued, queue=50, всплеск 3000: accepted 3000, written 50, dropped_queue 2950, lost_sink 0; строк в файле 50; read.dropped 2950

S9 память без потолка, 50000 записей: read по pos 1.5 мс; read order ts desc 232 мс.
- 5000 разных необъявленных имён: журналов в stats 5001, stats JSON 897 КБ

S10 два уборщика сразу, 40000 строк, потолок 30000: a removed=10000 за 0.28 с; b removed=0 за 0.22 с; осталось 30000.

## Прочее

- pytest Services/journal/tests: 507 passed за 52.87 с. pytest Services/documents/tests: 248 passed за 92.13 с.
- sentrux check . (дерево journal-fable): 43 rules checked, All rules pass.
- атлас: grep -c -F services/journal docs/atlas/INDEX.md -> 0; card services/journal: потребители вне модуля -
  только Services/documents/store.py и тесты (шов process_module по getattr и строке фабрики карточке не виден).
- Bash-обёртка обрезает команду длиннее примерно 8 тыс. символов (ошибка unexpected EOF): пробы поэтому в четырёх файлах.

## Не запускалось

Живой стенд и приложение; MCP backend_ctl на живом бэкенде; диск полон; PostgreSQL; инъекции поломок в тесты;
шов wire_document_sink и такт heartbeat с настоящим процессом (прочитано, не запущено).
