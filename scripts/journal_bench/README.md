# journal_bench — замер журнала (задача 1.6)

`contention.py` меряет цену вердикта `sync` на `documents.db`, пока горячие журналы `queued` пишут в
`journal_hot.db`. Спека: `plans/2026-11-27_journal-unified-service/tasks/1.6.md` и `contract-v1.md`
(«Дополнения поправки 69»). Журнал настоящий (`make_journal_sink`, секция `observability.documents` из
`system.yaml`), подменяются только `db_path`; писатели — отдельные процессы (`spawn`).

## Запуск замера

Окно `quiet` у сессии полосы, затем из корня дерева:

```bash
bash "$(git rev-parse --path-format=absolute --git-common-dir)/../scripts/machine_gate.sh" request <session> quiet 30 journal-1.6
PYTHONUTF8=1 PYTHONPATH="$(git rev-parse --show-toplevel)" bash "$(git rev-parse --path-format=absolute --git-common-dir)/../scripts/machine_gate.sh" heavy <session> \
  "$(git rev-parse --path-format=absolute --git-common-dir)/../.venv/Scripts/python.exe" scripts/journal_bench/contention.py --dir <каталог> --repeats 5
```

`--dir` — временный каталог на томе боевого `data/` (диск `D:`), вне дерева и вне `data/`. Скрипт создаёт в нём
подкаталог `bench16-*` с новыми файлами на каждый прогон и не удаляет его.

| Ключ | Значение |
|---|---|
| `--arm quiet\|load\|same-file\|storm\|purge-lock` | одно плечо; без ключа — все |
| `--repeats N` | число повторов (по умолчанию 5) |
| `--dir` | обязателен |
| `--inject-lock-ms M` | самопроверка: чужой `BEGIN IMMEDIATE` на `documents.db` в середине счёта |

## Плечи

| Плечо | Прогоны в повторе | Писатели (33 с, первые 3 с не в счёт) |
|---|---|---|
| `quiet` | `quiet-A`, `quiet-B` (A/A) | вердикт 20/с |
| `load` | один | вердикт 20/с; `device_command`: 6 × 50/с и 1 × 200/с |
| `same-file` | один | как `load`, но хранилище `hot` — тот же `documents.db` |
| `storm` | `storm-a` (одна команда), `storm-b` (две по очереди) | вердикт 20/с; `command_observer("refused")` 1000/с |
| `purge-lock` | один, в родительском процессе | журналы `documents.db` со сроком по 1000 записей; чужой замок 2 с; `purge_expired()` |

Порядок прогонов сдвигается по кругу от повтора к повтору. Одно плечо занимает около 35–40 с на прогон.

В `purge-lock` журналов три (`verdict`, `audit`, `auth_audit`): три, а не четыре, как сказано в задаче:
остальные три журнала лежат в `hot`. Засеянные записи свежие, уборка их не удаляет (`удалено 0`): меряется
ожидание замка. Рядом печатается длительность той же уборки без замка.

## Вывод

- `ЦЕЛЬ <плечо>/<имя>: <факт> / <порог> PASS|FAIL` — вердикт p99 ≤ 20 мс и max ≤ 200 мс, вызов `queued` p99 ≤ 0,2 мс,
  потери 0, расхождений оракула 0. Решение задачи принимается по плечу `load`.
- `ВЕЛИЧИНА purge-lock` — длительность уборки под замком; порога нет.
- `НЕГОДЕН` — частота писателя ниже 95 % номинала, меньше 570 вердиктов, писатель упал, уборка не упёрлась в замок.
  Негодный прогон не идёт в пул перцентилей; потери и оракул считаются по всем прогонам.
- `СЕРИЯ НЕГОДНА` — разброс p99 `quiet` больше 10 мс.
- Строка про `same-file` печатается, только если в одном запуске есть годные `quiet`, `load` и `same-file`.
- Код выхода: 0 — все цели PASS; 1 — есть FAIL, негодный прогон или серия; 2 — прогон упал.

## Оракул

Прямой `sqlite3` по файлам после `flush(timeout=10)` и `close()` каждого писателя, по ключу
`(process, boot, journal)`: у `queued` строк = вызовов с `seq > 0` минус `dropped_queue + lost_sink`; у `verdict`
строк = вызовов, вернувших `True`; `queue_depth == 0`; лишних групп строк нет. У `command_refusal` — по две строки
на команду, в сводке `repeats` = числу вызовов минус 1.

## Самопроверка

`--arm quiet --repeats 1 --inject-lock-ms 300`: max вердикта ≥ 300 мс и `ЦЕЛЬ quiet/verdict-max ... FAIL`.
Замок берёт поток того же процесса своим соединением прямо перед очередным `append`, поэтому вызов заведомо
ждёт весь срок.
