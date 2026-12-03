# Скрипт предварительной проверки сдачи: отчёт исполнителя

Ветка `feat/camera-prep-kimi`, база `72ac84c70`. Спецификация: `docs/handoffs/2026-12-03_camera-prep-delegation-prompt.md`,
раздел 7. Сессия гейта `inspector-bottles-49`, класс `light`.

## Что сделано

Добавлен `scripts/delegation_check.py`: только стандартная библиотека, git вызывается списком аргументов. На каждое
правило раздела 7 есть своя функция; разбор markdown один на три правила. Тесты и другие файлы не менялись.

## Проверки

Все команды запускались из корня дерева `cam-prep`, `PYTHONPATH` = он же, `PYTHONUTF8=1`. Импорт
`multiprocess_framework` указывает на `...\worktrees\cam-prep\multiprocess_framework\__init__.py`.

| Проверка | Результат |
|---|---|
| `pytest scripts/tests/test_delegation_check.py` до кода | `100 failed, 1 warning in 16.55s` |
| та же команда после кода | `100 passed, 1 warning in 33.70s` |
| `ruff check scripts/delegation_check.py` | `All checks passed!` |
| `ruff format --check scripts/delegation_check.py` | `1 file already formatted` |
| `scripts/validate.py` | код 0, «Ошибок нет! Предупреждений нет!» |

Спорных тестов нет.

## Ручной прогон на настоящих данных

Копия репозитория (`git clone --shared`) в своей временной папке, `HEAD` = `5b3ce8b5c`, `--base 0584ddc32`.
Перед прогоном просмотрены python-блоки, которые скрипт запустит: один блок,
`multiprocess_framework/modules/data_schema_module/README.md:689-700`. В нём импорт из `data_schema_module` и три вызова
чтения конфига; железа и запуска бэкенда нет. Прогон выполнен: код 1, около 34 с, stderr пуст.

Итоговая строка и три ожидаемые находки, копия вывода:

```output
RED name multiprocess_framework/modules/process_module/DECISIONS.md:4759 _sane_interval_from_config: нет ни в одном *.py
RED name multiprocess_framework/modules/process_module/STATUS.md:9 _sane_interval_from_config: нет ни в одном *.py
RED readme multiprocess_framework/modules/data_schema_module/README.md:689 ModuleNotFoundError: No module named 'data_schema_module'
delegation_check: docs=32 names=391 readme_blocks=1 quotes=0 protected=15 red=28
```

Остальные 25 находок:

| Правило | Что | Сколько |
|---|---|---|
| `name` | `_BAD_LINE` | 2 |
| `name` | `sanitize`, `__subclasses__`, `_PURGE_INTERVAL_RULE`, `_SYNC_WAIT_RULE`, `AliasChoices`, `AliasPath` | по 1 (всего 6) |
| `name` | `_sane_interval_from_config` в `docs/reports/jiw-delegation/05-docs.md:25` | 1 |
| `quote` | `docs/reports/camera-prep-delegation:0`, в том коммите этой папки нет | 1 |
| `frozen` | 4 файла под `Services/documents/`, 11 файлов `plans/queue/inbox/` | 15 |

Для каждого из восьми имён находок `name` команда `git grep -wF -l <имя> -- '*.py'` в копии дала 0 файлов. `quote` и
`frozen` здесь ожидаемы: чужая задача проверяется правилами этой.

## Входы за пределами приёмки

Одноразовый временный репозиторий, `core.autocrlf=true`.

| Вход | Получено |
|---|---|
| имя md с пробелом, `[1]` и кириллицей, строки CRLF | находка на верной строке 3 |
| забор кода с отступом внутри пункта списка | имя внутри не смотрится |
| пример README с `input()` | находка `readme`, подробность `EOFError` |
| пример с русским текстом исключения | текст в находке читается |
| `--repo` нет или это файл; `--base=--octopus`; `--base ""` | код 2, сообщение в stderr, без traceback |
| `--protect` / `--reports` абсолютный или с `..`; сокращение `--bas` | код 2 |
| пример, который спит 30 с и держит дочерний процесс; срок снижен до 3 с | `timeout за 3.0 с` |

## Что истолковал сам

- `draft-review*.md` и `check-*.md` пропускаются только прямо в папке отчётов, не в подпапках.
- «`..` в имени лога» — это звено пути `..`, а не две точки внутри имени файла.
- Абсолютный путь или `..` в `--reports` и `--protect` — неверный аргумент (код 2): иначе защита молча пропала бы.
- Блок цитаты только из пустых строк или строк `...` считается пустым.
- Правило `readme` запускается последним, чтобы код примера не менял файлы до остальных правил.
- Примеру README передаются `PYTHONDONTWRITEBYTECODE=1` и `PYTHONIOENCODING=utf-8`; stdin закрыт.

## Что осталось открытым и ненадёжно

- Фрагмент в обратных кавычках, разорванный переносом строки, не смотрится; он же может сдвинуть пары кавычек на
  следующей строке и скрыть имя.
- Заборы внутри цитаты `>` и блоки кода отступом в 4 пробела блоками не считаются: вывод, вставленный так, правило
  `quote` не увидит.
- Незакрытый забор тянется до конца файла: имена после него не проверяются.
- Имя считается найденным и по комментарию или строке в любом `*.py`, в том числе в тестах самого скрипта.
- Блок README, в котором только удалили строки, не запускается (так в разделе 7).
- Примеры README выполняются с правами пользователя, без изоляции.
- При выключенных длинных путях Windows (на этой машине `LongPathsEnabled=0`) файл с путём длиннее 260 знаков будет
  принят за отсутствующий. В ручном прогоне пути в этот предел укладывались.
- Срок 60 с проверен только пониженным до 3 с значением; тестами он не покрыт.
- Матрицу поломок по скрипту не гонял; независимого ревью не было.
