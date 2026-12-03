# Задание исполнителю (Kimi): подготовить стенд камер — К1, К2

Ты пишешь код и документы, гоняешь тесты и **всё записываешь в файлы**. Проверяет другой агент (Claude, «проверяющий»); решения о слиянии
принимает владелец. Все ответы и отчёты — по-русски, простым языком, с числами. Идёшь **до конца без остановок после шагов**; останавливаешься
только при `STATUS: BLOCKED` или там, где в разделе 5 написано «СТОП».

## 1. Где что лежит

| Что | Где |
|---|---|
| Репозиторий | `D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles` (Windows, Git Bash) |
| Твоё рабочее дерево | `.claude\worktrees\cam-prep`, ветка `feat/camera-prep-kimi` |
| Начало твоей работы | метка (git tag) `camera-prep-start`: в ней уже лежат это задание, слепые тесты и скрипт проверки. Метку не двигать |
| Слепые тесты (красные, это спецификация) | `backend_ctl/tests/test_camera_stand_probe_readers.py`, `multiprocess_prototype/recipes/tests/test_letter_robot_noreconn_recipe.py` |
| Скрипт проверки (готов, не править) | `scripts/delegation_check.py`, тесты `scripts/tests/test_delegation_check.py`; правила — раздел 7 |
| Правила проекта | `CLAUDE.md` и `.claude/CLAUDE.md` (разделы про тесты, коммиты и «Tests before a merge into main») |
| Твои отчёты | `docs/reports/camera-prep-delegation/` (по файлу на шаг), логи — `docs/reports/camera-prep-delegation/logs/` |
| Вердикты проверяющего | `docs/reports/camera-prep-delegation/check-NN.md` |

## 2. Запреты

- Нет `git push`. Нет слияния в `main`. Нет `--force`, `reset --hard`, `--no-verify`. `rebase` — только на шаге 8.
- Не редактировать слепые тесты (раздел 1) и старый тест `backend_ctl/tests/test_camera_stand_probe.py`.
  Считаешь тест неверным — запиши в отчёт (вход → ожидание теста → что по заданию) и поставь `STATUS: BLOCKED`.
- Не трогать `plans/` целиком (в том числе `ORDER.md`, `defects.md`), `CLAUDE.md`, `.claude/`, настройки и хуки, `scripts/delegation_check.py` и его
  тесты, `scripts/machine_gate*`, `pyproject.toml`, `uv.lock`, это задание.
- В дерево `main` не писать. Дерево `.claude\worktrees\jiw` и ветку `fix/journal-purge-interval-warn` не трогать: там другая задача. Чужие деревья и ветки не удалять.
- **Не запускать бэкенд, стенд и ничего, что открывает камеру или считыватель.** Только тесты на дублёрах.
- Новых зависимостей нет. Не менять ничего в `Services/**` и `Plugins/**`: ядро камер, плагин считывателя, `device_hub` в эту пачку не входят
  (старый драйвер камеры в хабе не латаем, его заменит зеркало на общем ядре). Нашёл там дефект — опиши в отчёте.

## 3. Окружение

- Python только `D:\PROJECT_INNOTECH\Inspector_vision\Inspector_bottles\.venv\Scripts\python.exe`, `PYTHONPATH` = корень твоего дерева, `PYTHONUTF8=1`.
  **Никогда `uv sync`** (заменит CUDA-сборку torch на CPU), даже если хук просит. Перед первым прогоном выведи
  `import multiprocess_framework as m; print(m.__file__)` — путь внутри `cam-prep`.
- Каждая тестовая команда — через гейт: `bash "D:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/scripts/machine_gate.sh" <light|medium|heavy> kimi-cam <команда>`.
  `light` < 2 мин, `medium` 2–5 мин. `heavy` (> 5 мин) — только в своём окне; `multiprocess_framework/` — путь с замерами: `medium` по нему тоже
  только в окне (`machine_gate.sh request kimi-cam heavy <минут> <что>`, затем `release kimi-cam`). Два файла сторожей из К2 запускай
  как `light`. Код 75 = окна нет, команда **не запускалась** — это не зелёный.
- Коммиты: Conventional Commits, тема ≤ 72 символов, трейлеры по одной строке одним абзацем в конце: `Why:`, `Layer:` (`framework` для `backend_ctl`,
  `prototype`, `services`, `tests`, `docs`, `mixed`), `Refs: plans/2026-11-26_device-common-base/plan.md`, затем `Co-Authored-By:` — **свою** модель.
  Стейджить только явные пути. Хук pre-commit может молча откатить коммит (пробелы в конце строк) — после каждого коммита проверяй `git log -1` и `git status`.
  Папка `logs/` стоит в `.gitignore`: логи добавляй `git add -f <файл>`.

## 4. Задачи (одна ветка, порядок любой, коммиты раздельные)

### К1. Проба стенда камер берёт числа и со считывателей ID3013

Сейчас `backend_ctl/probes/camera_stand_probe.py` отбирает плагины по блокам `device_held` и `link` в `processes.<p>.state.plugins` (`_detect`).
Считыватель (`Services/code_reader/plugin/sdk_plugin.py`) на ядре камер не построен и публикует другое (метод `_publish_state`, это вывод по коду,
стендом не проверен): блок `processes.<p>.state.code_reader_sdk` (имя ключа — литерал), поля `device_state`, `device` (dict с `ip`, `model`, `serial`
или `None`), `device_held`, `frames`, `errors`, `dropped`, `param_errors` (строка) и другие. Блока `link` и уровня `fps` у него нет.

DESIGN:
1. Источник-считыватель: ответ `state.get` по пути `processes.<p>.state.code_reader_sdk` удачен, и значение — dict с ключами `device_held` и
   `device_state`. Имя строки отчёта — `code_reader_sdk`. С `--plugins` источник читается и берётся, только если это имя названо; среди блоков
   `processes.<p>.state.plugins` имя `code_reader_sdk` не ищется (камерный отбор по `--plugins` его не берёт).
2. Автовыбор камер не менять: камерное чтение делается всегда, и при `--plugins code_reader_sdk`. Блок считывателя читается: один раз при определении набора в начале, по одному разу на такт (если считыватель
   найден), один раз при повторном определении в конце. Процесс «не прочитался» (`detect_failed:<p>` в конце прогона) — только если неудачны
   **оба** чтения (камерное и считывателя); чтение, которое не проводилось (`--plugins` без `code_reader_sdk`), не в счёт, решает камерное.
   Правило «оба» нужно, чтобы у процесса только со считывателем не было ложной ошибки. Считыватель, появившийся только в конце, получает `no_samples`, как камера. Если в конце камерное
   чтение удачно, а чтение считывателя нет, ошибки не будет: это принятая дыра, назови её в отчёте.
3. Удачный опрос считывателя — удачный `state.get` его блока. `introspect.telemetry` для него не нужен: отказ или отсутствие уровней опрос не портит
   (вызывать ли его для процесса без камерных плагинов — на твоё усмотрение).
4. Числа: `frames`, `errors`, `dropped` — из блока; `state` — `device_state`; `identity_serial` — `device["serial"]`, при `device: None` — `null`.
   `fps_mean`, `fps_min`, `param_errors_count`, `lost_frames`, `incomplete`, `lost_packets`, `trigger_missed`, `link_state`, `link_outages`,
   `link_attempts` считыватель не отдаёт: в JSON `null`, не 0. `fps` из разности кадров **не вычислять**: проба показывает только то, что отдал
   прибор, а вычисленное число выглядело бы измеренным; рост кадров уже проверяет `frames_stalled`. Строковое поле `param_errors` считывателя
   в отчёт не переносится (в отчёте есть только число `param_errors_count`).
5. Причины отказа те же коды. `state_not_grabbing` у считывателя — когда `device_state != "running"`. Правила `dropped`, `errors_grew`, `frames_stalled`,
   `frames_reset`, `no_samples`, `too_few_samples`, `failed_poll`, `missing_metric:<имя>` действуют так же.
6. В таблице на stdout значение `None` печатается словами `нет данных` вместо `-` во всех строках, и камерных тоже: одна таблица — одно
   обозначение. Колонки не добавлять и не убирать. Докстринг модуля дополнить.

Файлы: `backend_ctl/probes/camera_stand_probe.py`; докстринг в нём же; строка про пробу в `backend_ctl/STATUS.md`.

Приёмка:
- [ ] Процессы `camera_0,camera_1,reader_1,reader_2` (как в `hikvision_id3013_quad`) → в отчёте 4 источника; все растут → код выхода 0.
- [ ] У строк считывателя перечисленные в п.4 поля — `null` в JSON, не 0. В таблице из них есть колонки только для `fps_mean`, `fps_min`,
  `link_state`, `link_outages`: в них `нет данных`.
- [ ] `backend_ctl/tests/test_camera_stand_probe.py` зелёный без правок; `test_camera_stand_probe_readers.py` зелёный.

### К2. Копия рецепта `hikvision_letter_robot` без переподключения (для стенда H6)

`plans/2026-11-26_device-common-base/tasks/H6.md`, пункт 1: кабель вынимают с `reconnect: true` и с `false` (копия рецепта).

DESIGN:
1. Новый файл `multiprocess_prototype/recipes/hikvision_letter_robot_noreconn.yaml`: копия файла оригинала (копируй файлом, не через `sed`:
   переводы строк должны остаться как у оригинала). Отличия в значениях ровно два: `name: hikvision_letter_robot_noreconn` и у камеры
   (`camera_0`, плагин `hikvision`) `config.reconnect: false`. `link_silence_s` остаётся 3.0. Можно добавить 2–3 строки комментария в начале
   файла: что это и зачем. Приёмка — по разобранному YAML.
2. В `app.yaml` не прописывать. Оригинал не менять.
3. Сторожа считают рецепты, их надо обновить (замер проверяющего: без этого 5 красных):
   `multiprocess_framework/modules/process_manager_module/tests/test_dotted_process_name.py` (`RECIPE_COUNT` 29 → 30 и докстринг теста),
   `.../tests/test_unapplied_metadata_check.py` (`_RECIPE_COUNT` 29 → 30 и докстринг),
   `multiprocess_prototype/backend/tests/test_recipes_join_contract.py` (в `COLLECTORS_BEFORE` и `COLLECTORS_AFTER` — запись копии такая же, как у оригинала),
   `multiprocess_prototype/recipes/tests/test_save_noise_store.py` (`assert len(result) == 29` → 30 и докстринг). Другие проверки в этих файлах не менять.

Приёмка:
- [ ] Рецепт загружается (`SystemBuilder.from_manifest(app, "hikvision_letter_robot_noreconn").build()` не бросает).
- [ ] Разобранный YAML отличается от оригинала только `name` и `reconnect`.
- [ ] `test_letter_robot_noreconn_recipe.py` и четыре файла сторожей зелёные.

## 5. Шаги

Отчёты — в `docs/reports/camera-prep-delegation/`, коммить вместе с шагом. После шага сразу следующий.

1. **База** (`01-baseline.md`). Прогони два слепых файла и старые тесты из приёмок. Число passed/failed и тип ошибки красных. Ожидание: новые тесты
   красные, старые зелёные. Расхождение — находка.
2. **Реализация** (`02-green.md`): К1, К2. Все названные в приёмках файлы зелёные; `ruff check` и `ruff format --check` по своим файлам;
   `scripts/validate.py`; `sentrux check .`, если доступен.
3. **Предсказания поломок** (`03-predictions.md`) — **отдельным коммитом ДО любого прогона матрицы**. Для каждого свойства: какой патч его ломает и какие
   тесты поимённо покраснеют. Минимум: К1 — признак считывателя (оба ключа), «нет данных» вместо 0, `device_state != "running"`, опрос считывателя без
   уровней, `detect_failed` только при двух неудачах, фильтр `--plugins`; К2 — `reconnect: false`, `name`.
4. **Матрица** (`04-matrix.md`): патчи по одному, те же файлы без `-k`, таблица «предсказано / получено», после каждого восстанови файл, в конце чистый
   `git status`. Несовпадение — находка (патч эквивалентен или тест слаб); тесты не править.
5. **Документы** (`05-docs.md`): К1 из раздела 4.
6. **Итог** (`06-final.md`) и скрипт: `python scripts/delegation_check.py --base camera-prep-start` — до кода 0, вывод скрипта в логе. Затем напиши
   владельцу одну строку: «Готово к черновому ревью, отчёт: docs/reports/camera-prep-delegation/06-final.md». **СТОП.**
7. **После черновика** (`07-draft-fixes.md`), когда владелец скажет, что есть `draft-review.md`: по каждой находке — исправлено (коммит) или почему нет
   (вход → вывод). Файл `draft-review.md` закоммить как есть. Один круг. Скрипт снова до кода 0. Напиши: «Черновые находки разобраны». **СТОП**,
   жди `check-01.md`. При `CHANGES REQUESTED` исправляй новыми коммитами (`08-fixes.md`), скрипт до 0, снова СТОП.
8. **Перед слиянием** (`09-premerge.md`), только после `APPROVED`: `git rebase main`. Затем в окне `heavy` (~60 мин):
   `cd multiprocess_framework/modules && python ../../scripts/run_framework_tests.py`; из корня — `scripts/validate.py` и pytest по каталогам
   `backend_ctl/tests`, `multiprocess_prototype/recipes/tests`,
   `multiprocess_prototype/backend/tests`, `scripts/tests/test_delegation_check.py`.
   Каждый красный назови по `plans/queue/defects.md`; красный вне реестра блокирует. Укажи `git rev-parse HEAD` и `git merge-tree --write-tree main HEAD`.
   **Не сливай. СТОП.**

## 6. Формат каждого отчёта и правила честности

1. `STATUS: DONE | BLOCKED`.
2. Что сделано; коммиты (хеш и тема).
3. Команды и их вывод по правилу цитат (ниже). Не пересказ.
4. Предсказано / получено, если применимо.
5. Что истолковал сам, а не нашёл в задании.
6. «Что осталось открытым / ненадёжно» — раздел не бывает пустым. Обязательно: К1 проверена только на дублёрах, на приборах не запускалась.
7. Вопросы проверяющему.

**Правило цитат (проверяет скрипт).** Вывод программы — только копией из файла лога, блоком с именем файла:

````
```bash
bash "$GATE" light kimi-cam "$PY" -m pytest backend_ctl/tests/test_camera_stand_probe.py -q > docs/reports/camera-prep-delegation/logs/02-k1.txt 2>&1
```
```output log=02-k1.txt
<строки из лога подряд; пропуск — отдельной строкой из трёх точек: ...>
```
````

Блок без языка или `text` скрипт считает ошибкой. Логи ≤ 400 КБ, закоммичены (`git add -f`). В `bash`-блоке — только команды, без вывода.
Вывод в обратных кавычках внутри предложения не цитируй: скрипт это не проверяет, а проверяющий считает пересказом.

Правила:
1. **«Было и до меня» доказывается на `main`:** временное дерево в своей временной папке, полная команда и вывод.
2. **Слова «детерминированный», «флейк», «тайминг» — только с доказательством:** строка кода, где считается значение; от чего зависит; минимум три прогона.
3. **Команды целиком:** гейт, cwd, `PYTHONPATH`, все имена файлов. Заглушки вида `<5 файлов диффа>` не принимаются.
4. **Дельта поведения** обязательна при замене поведения: таблица «вход / было / стало» (К1 — строка таблицы с пустым значением и процесс
   без камерных плагинов).
5. **Проверяй за пределами задания:** для каждого обещания («не бросает», «нуля нет») придумай вход, которого нет в приёмке, и покажи вывод.
   Не выполнил обещание — это находка, а не мелочь.
6. **Самооценка не заменяет проверку.** Не пиши оценок; пиши, что проверил и что нет.
7. **`--amend`** — только для своего последнего неопубликованного коммита и только ради сообщения или хука; коммит с отчётом не переписывать.
8. **Красный вне реестра:** приложи черновик строки для `defects.md` (симптом, команда, вывод, есть ли на `main`); вносит проверяющий.
9. **Открытые пункты задания,** которые можно выполнить, выполняй или называй пропущенными поимённо.
10. **«Дословно» и кавычки** — только копия из реального вывода. Номер строки и имя функции перед тем как написать, открой в файле.
11. **Две неудачные попытки на одном месте** — `STATUS: BLOCKED` и остановка, не третья наугад.
12. Не пиши «работает», «невозможно», «гарантировано» без команды и вывода рядом. Пропущенный шаг назови пропущенным.

## 7. Что проверяет `scripts/delegation_check.py`

Запуск: `python scripts/delegation_check.py --base <ref> [--repo <дерево>] [--reports <папка>] [--protect <путь>]...`
`--repo` по умолчанию — корень git текущей папки; `--reports` — `docs/reports/camera-prep-delegation` (путь от корня дерева). Изменения считаются от
`git merge-base <ref> HEAD` до **рабочего дерева** (включая незакоммиченное и неотслеживаемые неигнорируемые файлы). Строка находки:
`RED <правило> <путь>:<строка> <подробность>`; последняя строка:
`delegation_check: docs=<n> names=<n> readme_blocks=<n> quotes=<n> protected=<n> red=<n>`. Код 0 — находок нет, 1 — есть, 2 — неверные аргументы или
ошибка git (сообщение в stderr).

Изменения берутся с `--no-renames`: переименование считается удалением и добавлением (в `frozen` это два файла и две находки).
`<строка>` в находке: `name` — номер строки в новой версии файла, подробность содержит имя; `readme` и `quote` — открывающая строка блока
(у находки «нет ни одной цитаты» — 0); `frozen` — 0. Имя из внешней библиотеки, dunder или уже убранное имя пиши без обратных кавычек:
иначе правило `name` даст находку.

- **`name`** — в добавленных строках изменённых `*.md`, вне блоков кода, берётся каждый фрагмент в одинарных обратных кавычках. Он рассматривается,
  только если **весь** фрагмент — цепочка идентификаторов через точку, где после любого звена могут стоять скобки без вложенных скобок
  (`a`, `a.b.c`, `A().b(x=1)`). Имя — последнее звено. Кандидат — если у последнего звена есть скобки, или имя начинается с `_`, или оно вида
  `^[A-Z][a-z0-9]+[A-Z]\w*$`. Находка — если имя целым словом не встречается ни в одном файле из `git ls-files -co --exclude-standard -- '*.py'`.
  Не смотрятся: `docs/handoffs/**`, а в папке отчётов — `draft-review*.md`, `check-*.md`, `logs/**`.

  | фрагмент | имя | кандидат |
  |---|---|---|
  | `_read_block` | `_read_block` | да (начинается с `_`) |
  | `MvsSdk().enum_devices()` | `enum_devices` | да (скобки) |
  | `BackendDriver` | `BackendDriver` | да (CamelCase) |
  | `processes.reader_1.state.code_reader_sdk` | `code_reader_sdk` | нет |
  | `link_silence_s` | `link_silence_s` | нет |
  | `open() -> False`, `config.reconnect: false`, `a/b.py:12` | — | нет (фрагмент не цепочка) |

- **`readme`** — в изменённых `README.md` каждый блок ```` ```python ```` или ```` ```py ````, задетый добавленными строками, пишется в файл вне дерева и
  запускается `sys.executable` с `cwd` = корень дерева и `PYTHONPATH` = он же, срок 60 с (сам срок тестами не проверяется). Ненулевой код или
  срок — находка; `<строка>` — открывающая строка блока, подробность — последняя строка stderr (или `timeout`). Скрипт эти примеры
  **запускает**: в них не должно быть кода, который открывает камеру или считыватель или поднимает бэкенд.
- **`quote`** — смотрятся все `*.md` прямо в папке отчётов (изменённые и нет; подпапки не смотрятся), кроме файлов `draft-review*.md` и
  `check-*.md`. У каждого блока кода язык: `bash`, `sh`, `python`, `py`, `yaml`, `diff`, `powershell` — блок пропускается; `output log=<имя>` —
  проверяется; любой другой (в том числе `json`, `text`) или пустой — находка. Проверка: файл `<отчёты>/logs/<имя>` существует и отслеживается
  git, имя без `..` и не абсолютное. У строк блока и строк лога отрезаются `\r` и пробелы в конце; сравниваются строки целиком. Строки блока
  делятся на куски по строкам `...`; каждый непустой кусок есть в логе подряд, куски идут по порядку. Пустой блок — находка. Нет ни одного
  отчёта или ни одной цитаты `output` — находка `RED quote <папка>:0`.
- **`frozen`** — каждый изменённый (в том числе добавленный или удалённый) файл под защищёнными путями даёт одну находку
  (`<строка>` = 0). Защищённые пути: `scripts/delegation_check.py`, `scripts/tests/test_delegation_check.py`, `scripts/machine_gate.sh`,
  `scripts/machine_gate_timed.txt`, `scripts/machine_gate_tests`, `scripts/validate.py`, `CLAUDE.md`, `.claude`, `plans`, `pyproject.toml`,
  `uv.lock`, `.pre-commit-config.yaml`, `.sentrux`, `Services`, `Plugins`, `multiprocess_prototype/app.yaml`,
  `multiprocess_prototype/recipes/hikvision_letter_robot.yaml`, `backend_ctl/tests/test_camera_stand_probe.py`,
  `backend_ctl/tests/test_camera_stand_probe_readers.py`, `multiprocess_prototype/recipes/tests/test_letter_robot_noreconn_recipe.py`,
  `docs/handoffs/2026-12-03_camera-prep-delegation-prompt.md`, и всё из `--protect`.

Счётчики последней строки: `docs` — изменённые существующие `*.md`; `names` — проверенные кандидаты (каждое вхождение); `readme_blocks` —
запущенные блоки; `quotes` — проверенные блоки `output` (с находкой тоже); `protected` — изменённые защищённые файлы; `red` — число строк `RED`.
Пример: `delegation_check: docs=3 names=12 readme_blocks=1 quotes=7 protected=0 red=0`.

Скрипт — предварительная проверка, не вердикт: он не ловит неверный номер строки, ложь в пересказе и поддельный лог.
