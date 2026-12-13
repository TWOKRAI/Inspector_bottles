# Что уже можно отделить от Inspector Vision

13 декабря 2026 · [Генеральный план](../design/platform-roadmap.md) · [Интеграционные проверки](../../plans/2026-12-13_platform-unification.md)

**Два опыта удались.** Небольшой комплект скриптов читает чужие репозитории. Из временного wheel фреймворка запустились два процесса и передали сообщение без GUI и оборудования. До штатной поставки остаются проверка состава пакетов, обязательный NumPy и связь отдельных инструментов с прототипом. Готовность GUI как самостоятельной библиотеки пока не доказана.

Срез исходников по Git HEAD на Windows, CPython 3.12.12. Inspector `3abad3296`, specification `3fe73cf`, SVN `8175a8b`. Планы, ADR-0002, очередь и workspace прочитаны с диска, включая правки вне коммитов. Карточка HEAD не видит этих правок. Опыты с установкой выполнены в новых каталогах TEMP. В рабочие окружения пакеты не устанавливались. Промышленное приложение, оборудование, рабочие книги и операции SVN не запускались.

## 1. Developer Tools и Klubok · результат 1.0

Из Inspector в отдельный каталог выгружены `scripts/__init__.py`, `atlas/`, `plans_ledger.py`, `plans_progress/`, `validate_commit/`, `s2_gate.py` из `scripts/`. В новой среде установлен только PyYAML 6.0.4. Нужен также Git. Из этого каталога с `python -I -B` отработали оба запроса паспортов ниже, проверка плана Inspector через ledger и JSON планов обоих проектов. Это достаточный комплект для проверенных команд. У других режимов есть дополнительные зависимости, например отложенные импорты grimp и griffe в [codemap.py](../../scripts/atlas/codemap.py).

Почему нельзя просто скопировать папку Atlas

| Точка входа | Связь с остальным деревом | Как отделять |
|---|---|---|
| [CLI](../../scripts/atlas/__main__.py) | При старте загружает в том числе старые команды. [brief.py](../../scripts/atlas/brief.py) берёт приватную функцию из ledger, [views.py](../../scripts/atlas/views.py) берёт `TASK_ID_PATTERN` из validate_commit, [адаптер кода](../../scripts/atlas/adapters/code.py) вызывает `contract_gaps` из s2_gate | Сначала поставить проверенный комплект целиком. Затем загружать необязательные команды по запросу, оставить одну реализацию разбора идентификаторов и контрактов |
| [Карта](../../scripts/atlas/adapters/modules.py) | Читает `modules.yaml` из выбранной ревизии. Без файла получает пустой список. В [parse.py](../../scripts/atlas/adapters/parse.py) набор слоёв ограничен framework, services и plugins | Профиль проекта задаёт карту и правила. Поддержка `ref` для чужого проекта ещё не гарантирует полный охват интерфейсов в `card` |
| [Карточка](../../scripts/atlas/views.py) | `_open_plans` находит планы через коммиты с touches и refs/implements, затем берёт открытые задачи всего плана | На карточке различать прямую связь задачи с файлом и связь плана через историю. Для задачи без коммита проверить явные пути из её описания. Отсутствие связи не доказывает отсутствие работы |
| [Сводка](../../scripts/plans_progress/plans_progress.py) | Рабочий Markdown, собственные правила поиска каталогов и уникальные `anchor` в JSON. В specification есть отдельный `scripts/plan_page.py` для чтения одного плана и ADR | Оставить рендеры для разных сценариев. Для переходов брать готовый `anchor` из JSON, хранить проект и путь источника |

У Inspector и specification совпадают шесть путей Python-файлов внутри `scripts/` на HEAD. По Git blob одинаков только `validate_commit/__init__.py`. Различаются clean_cache, два файла code_stats, test_ratio и validate_commit. У последнего разница порядка тысячи строк. Перед заменой сверить команды, настройки, коды возврата и тесты каждого проекта. Первыми переносить операции чтения. Автоочистку и хуки коммитов пока оставить локальными.

### Три контрольных примера

Из корня Inspector в PowerShell. На другой ревизии задать `--ref` явно. Для сверки считать импорты отдельно от вызовов и определений.

```powershell
$py = '.venv/Scripts/python.exe'
& $py -B -X utf8 scripts/atlas ref RouterManager --format passport --all used_by
& $py -B -X utf8 scripts/atlas ref 'src/specs/application/workspace_service.py::LocalFolderBackend' --format passport --root ../../specification
& $py -B -X utf8 scripts/atlas ref 'svnhelper/shell/spec.py::ColumnSpec' --format passport --full --root ../../SVN
git grep -n 'import .*RouterManager' 3abad3296 -- '*process_managers.py' '*frame_router_setup.py' '*preview_manager.py' '*preview_window.py'
git -C ../../specification grep -n 'import .*LocalFolderBackend' 3fe73cf -- '*.py'
git -C ../../SVN grep -n 'import .*ColumnSpec' 8175a8b -- svnhelper/gui/columns/__init__.py
```

| Случай | Наблюдение | Приёмка для Atlas |
|---|---|---|
| Inspector, `RouterManager` | Паспорт видит вызов в `process_managers.py:356`. В видимой части продуктовых импортов два фасада. Четыре прямых импорта из пакета есть в Git | В `used_by` определения должны находиться `process_managers.py:345`, `frame_router_setup.py:19`, `preview_manager.py:24`, `preview_window.py:40`. Показывать цепочку через фасад, не удваивать вызовы |
| specification, `LocalFolderBackend` | Ноль связей. Прямой импорт в `src/specs/gui/app.py:108`, вызов на 146. Есть ещё импорты тестов в `test_workspace_flow.py:36` и `test_local_folder_backend.py:11` | [Минимальный пример на двух файлах](../design/platform.md#почему-atlas-пропускает-импорт) должен дать одного потребителя. На всей ревизии проверять отдельно продукт и тесты |
| SVN, `ColumnSpec` | 13 записей used_by и 12 call_sites. Подтверждён относительный импорт `svnhelper/gui/columns/__init__.py:15`, первый вызов на 48 | Сохранить путь, строки и разрешение относительного импорта. Числа относятся к данному SHA, исчерпывающая полнота не проверялась |

**Проверка карт соседей.** Из каждого SHA командой `git archive` выбраны `*.py`, в двух временных Git-репозиториях добавлен свой `modules.yaml` и создан снимок. Повторены запросы к HEAD этих копий. Для specification использована запись ниже, для SVN заменены id на `shell` и путь на `svnhelper/shell/`.

```yaml
version: 1
modules:
  - {id: application, paths: [src/specs/application/], layer: application, tier: null, docs: [], parent: null, purpose: probe}
```

Вместо `other` паспорт показал id `application` и `shell`. У первого по-прежнему 0 связей, у второго 25. Карта группирует файлы. Импорт `specs.*` требует отдельного указания корня Python `src/`. Учитывать его в [ImportIndex](../../scripts/atlas/scan.py), [links](../../scripts/atlas/links.py) и втором построении индекса для карты в [passport.py](../../scripts/atlas/passport.py). Git-путь остаётся полным. Конфликт имён между корнями возвращает неоднозначность. Проверить кэш при переключении профиля.

Уже есть `_follow_reexport` для вызовов и базовых классов, [тесты на циклы и ленивый экспорт](../../scripts/atlas/tests/test_links_reexport.py). В 6.1 расширять обработку `used_by` и счётчиков, сохраняя различие между импортом символа и вызовом. Исправление `src/` проверять отдельным тестом. Оно воспроизводится без фасада.

### Что исказит страницу «Система и планы»

Локальный прогон `python -B -m pytest scripts/atlas/tests -q -p no:cacheprovider --tb=short` с `QT_QPA_PLATFORM=offscreen` без флага ATLAS_SLOW дал **993 passed, 12 failed, 5 skipped**, два предупреждения. Отдельно 36 тестов `test_index_classes.py` и `test_links_reexport.py` прошли. Причины 12 падений распределились по трём группам.

- В [test_modules_map.py](../../scripts/atlas/tests/test_modules_map.py) 10 тестов прошли, два упали. Шесть исходников `multiprocess_prototype/splash/` остались без модуля. При добавлении в память одной записи `id: prototype/splash`, `paths: [multiprocess_prototype/splash/]`, `layer: prototype`, `parent: null` по образцу `prototype/registers` оба упавших теста проходят. Рабочий YAML не менялся.
- Восемь эталонов [4.6a](../../scripts/atlas/tests/test_passport_binding_blind_4_6a.py) чувствительны к окончаниям строк самого сканера. `git ls-files --eol scripts/atlas/scan.py` показал `i/lf w/crlf attr/text eol=lf`. Хешируются байты файла. На диске идентификатор `1-aa42c394135e`, в Git `1-d8b9d44d5b0d`. После замены CRLF на LF в памяти байты равны HEAD. На тестовой ревизии `1e085652f` после подстановки только ожидаемого идентификатора совпали все семь текстов и JSON. Повтор восьми сравнений с кодом из чистого Git-архива с LF прошёл без подстановок. Эталоны менять не нужно.
- Два теста карточек на закреплённых ревизиях, `test_card_on_the_pin_for_config_module` и `test_card_on_origin_main_pin`, ожидали пустой stderr. [codemap._move_into_place](../../scripts/atlas/codemap.py) при временном отказе переименования в Windows вывел предупреждение о повторе. При отдельных повторах оба теста прошли. Для исправления проверить контракт диагностического вывода при повторе и при окончательном отказе. Не подавлять произвольные ошибки.

Дополнительные расхождения вне этих 12 тестов

- `python -B -m scripts.atlas index --check` вернул 1. В [индексе](../atlas/INDEX.md) отсутствует `services/journal`, у `ICommandManager` 9 методов при 14 в свежей генерации. Файл и индекс Git имеют LF. Сравнить новую генерацию, затем отдельной правкой обновить через `index --write` и повторить проверку. В рамках аудита индекс не перезаписывался.
- `python -B -X utf8 scripts/plans_progress/plans_progress.py --root ../../specification --json` дал два объекта `ui-workspace-areas`. Каталог с одним `phase-0-contract.html` получил 0/0 и первый якорь. У настоящего `.md` 1/28 и `plan-ui-workspace-areas-2`. В Inspector повторяются также имена `word-layout`, `lifecycle-stop-ownership`, `code-reader-gui`, `2026-10-13_tooling-machine-gate-hook`. Состав каждой пары проверять отдельно. Удалять все совпадения по имени нельзя.
- В очереди строка 27b добавлена локально. У Atlas в JSON с диска 28/37, в нижнем блоке ORDER на момент проверки 28/34. В карточке честно показывать ревизию кода, источник статуса и дату сборки. Для проверки воспроизводимости фиксировать входные данные и время.
- Отдельная команда `scripts/plans_ledger.py status --check --plan 2026-10-04_atlas` вернула 1. В выводе 70 предупреждений о размерах файлов и оформлении задач, включая отсутствие полей Files, Acceptance и Handoff у 6.0–6.2. По поправке 22 подготовить соответствующие описания перед началом задач. Для `2026-12-13_platform-unification.md` та же проверка прошла, 4/5.

## 2. Независимая поставка · результат 1.1

Корневой [pyproject.toml](../../pyproject.toml) описывает `inspector-bottles` и команду `inspector` через прототип. Он не задаёт отдельный build backend ядра. В корневом наборе присутствуют Qt, камеры, OpenCV, графики и pytest-asyncio. В CI [examples-smoke](../../.github/workflows/ci.yml) уже проверяет обмен сообщениями в окружении проекта. [run.py примера](../../examples/minimal_app/run.py) добавляет корень в `sys.path`, pytest тоже включает `.`. Поэтому дополнительно проверен установленный пакет из другого каталога.

**Воспроизведение на временной копии.** Требуются Git, uv и Python 3.12. Порт 8796 должен быть свободен для существующего теста. Файл упаковки ниже относится только к опыту. Зависимости явно передаются установщику, будущая поставка должна объявить их сама.

```powershell
$d = New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString()))
$py = (Resolve-Path .venv/Scripts/python.exe).Path
$p = "$d/env/Scripts/python.exe"
git archive --format=zip -o "$d/src.zip" 3abad3296 multiprocess_framework
git archive --format=zip -o "$d/case.zip" 3abad3296 examples backend_ctl
& $py -B -m zipfile -e "$d/src.zip" "$d/src"
& $py -B -m zipfile -e "$d/case.zip" "$d/case"
@'
[project]
name = "iv-core-probe"
version = "0.0.0"
[build-system]
requires = ["setuptools>=82"]
build-backend = "setuptools.build_meta"
[tool.setuptools.packages.find]
include = ["multiprocess_framework*"]
exclude = ["*.tests*", "*.frontend_module*", "*.display_module*"]
'@ | Set-Content "$d/src/pyproject.toml" -Encoding ascii
uv build --wheel "$d/src" -o "$d/dist"
uv venv --python $py "$d/env"
$wheel = (Get-ChildItem "$d/dist/*.whl").FullName
uv pip install --python $p $wheel pydantic==2.14.4 psutil==7.2.2 PyYAML==6.0.4 ruamel.yaml==0.19.1 numpy==2.5.5
Push-Location "$d/case"
try {
    & $p -B -I -c "from pathlib import Path; from multiprocess_framework.modules.app_module import build_app; print(type(build_app(Path('examples/minimal_app/app.yaml').resolve())))"
    uv pip install --python $p pytest==9.0.3
    & $p -B -E -s -m pytest examples/minimal_app/tests -m harness_smoke -q -p no:cacheprovider
} finally {
    Pop-Location
}
```

Результат на проверенном наборе

1. Без NumPy падает уже импорт `build_app`. [Корневой фасад](../../multiprocess_framework/__init__.py) загружает SharedResourcesManager и MemoryManager, затем [memory/core/manager.py](../../multiprocess_framework/modules/shared_resources_module/memory/core/manager.py) импортирует NumPy. Простое удаление зависимости сломает импорт. В первом пакете оставить её, затем проверить выделение массивов и кадров в рамках 5.3.
2. С NumPy собран `SystemLauncher`. В окружении не установлены PySide6, OpenCV, камеры, Services, Plugins и прототип. [Штатный тест](../../examples/minimal_app/tests/test_ci_smoke.py) прошёл за 7,52 с. Он проверяет доставку `hello-from-minimal-app` и вызывает остановку через harness. Одно предупреждение о незарегистрированном маркере вне корневого pytest. `backend_ctl` и pytest нужны этому тесту. Проверка не доказывает отсутствие оставшихся дескрипторов или работу всех модулей.
3. Баннер показал 2 процесса, 0 обнаруженных плагинов, 1 маркер сервиса. В [pipeline.yaml](../../examples/minimal_app/pipeline.yaml) два явных пути `plugin_class`. Тест доказывает работу этого способа подключения. Для автоматического поиска установленного плагина нужна своя проверка 5.4. Удаление `display_module` из опыта не определяет его будущее место.

### Документы без GUI

Затем в ту же тестовую среду установлен wheel `specs-0.1.0` из исходного pyproject с диагностическим `--no-deps`, добавлены openpyxl 3.1.5 и watchdog 7.1.1. Следующий блок продолжает предыдущий из корня Inspector.

```powershell
git -C ../../specification archive --format=zip -o "$d/spec.zip" 3fe73cf src tests/specs_tests/e2e/test_workspace_flow.py pyproject.toml README.md
& $py -B -m zipfile -e "$d/spec.zip" "$d/srcspec"
uv build --wheel "$d/srcspec" -o "$d/distspec"
uv pip install --python $p --no-deps (Get-ChildItem "$d/distspec/*.whl").FullName
uv pip install --python $p openpyxl==3.1.5 watchdog==7.1.1
Push-Location $d
try {
@'
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
from multiprocess_framework.modules.app_module import build_app
make = run_path("srcspec/tests/specs_tests/e2e/test_workspace_flow.py")["_make_backend"]
with TemporaryDirectory() as tmp:
    root = Path(tmp)
    for attempt in range(2):
        backend = make(root)
        backend.open_workspace(root)
        try:
            if attempt == 0:
                assert not backend.list_specs()
                backend.create_project("P1")
                backend.create_spec("P1", "sample")
            assert backend.list_specs() == backend.list_specs("P1") == [root/"projects/P1/sample.xlsx"]
        finally:
            backend.close_workspace()
'@ | & $p -I -B -
    uv pip check --python $p
} finally {
    Pop-Location
}
```

После создания и после повторного открытия получен один `projects/P1/sample.xlsx`. **Проверка зависимостей ожидаемо красная**. У `specs` отсутствует обязательный PySide6 ≥ 6.7.0. Для обычной установки без Qt потребуется разделить зависимости в specification и сохранить установку GUI для его настольного запуска. Использовать `--no-deps` в поставке нельзя.

Это локальная фабрика с подставным наблюдателем, разрешающей проверкой прав и пустым аудитом. `LocalFolderBackend.list_specs` возвращает пути, отдельно не вызывает проверку чтения каждого документа. До внешнего доступа нужен обработчик с ограничением рабочей папки, проверкой прав и краткими записями. Команда `specs.documents.list`, интеграция через хост, настоящий watcher, центральная БД и отказ в доступе здесь не проверены.

### Интерфейс отдельно

В существующих окружениях при `QT_QPA_PLATFORM=offscreen` прошли 7 тестов [BaseColumnarTab](../../multiprocess_framework/modules/frontend_module/tests/test_base_columnar_tab.py) на PySide6 6.10.3. В specification создан `CollapsiblePanel(QWidget(), "probe")` на 6.11.1, после двух `toggle()` свойство `is_collapsed` приняло True и False. Диапазоны пакетов пересекаются от 6.8 до 6.11 исключительно по верхней границе. Эти две проверки не подтверждают совместимость на одной версии или установку отдельного frontend wheel.

## 3. Где пройти границам пакетов

Подсчёт по AST отслеживаемых `*.py` на диске. Пропущены пути с каталогом `tests`, файлы `test_*` и `conftest.py`. Учтены абсолютные импорты внутри функций и под условиями, включая TYPE_CHECKING. Не учитываются динамические и относительные импорты. Считаются файлы, не количество инструкций. Это указатель мест для проверки, не доказательство изоляции.

| Участок | Наблюдение | Вывод для разделения |
|---|---|---|
| Framework вне frontend_module и display_module | 591 файл, NumPy в 8, cv2 в 2. Импорты cv2 в process_runner и builtin_commands допускают отсутствие библиотеки | Сначала тест импорта и IPC в wheel. Снятие NumPy потребует проверки shared_resources, chain и кадрового middleware |
| frontend_module | 255 файлов, 38 содержат абсолютные импорты из других частей multiprocess_framework | Разделить примитивы и мост к процессам по проверяемому сценарию. Попытка вынести весь каталог одним переименованием сохранит скрытые зависимости |
| Services и Plugins | 353 и 268 файлов. В 5 файлах Services есть PySide6, например `robot_comm/gui`, `hikvision_camera/sdk_app`. В 14 файлах Plugins есть импорт Services | Выбирать сервисы по составу приложения. Подключать экран отдельно, тестировать импорт серверной части без Qt |
| backend_ctl | 76 файлов, 8 содержат импорты прототипа, в том числе [harness](../../backend_ctl/harness.py) и probes | Уточнить устаревшую предпосылку 5.1 о зависимости только от framework. Вынести общие driver, protocol и harness с `launcher_factory`. Загрузчик Inspector и предметные пробы остаются адаптерами |

**Сервисы.** В Git под Services найдено 10 файлов `service.py` и ни одного `service.yaml`. [Обнаружение метаданных](../../multiprocess_framework/modules/app_module/discovery.py) и [сканер реализаций](../../multiprocess_framework/modules/service_module/scanner.py) отвечают на разные вопросы. [Оркестратор](../../multiprocess_prototype/orchestrator.py) подключает пять команд жизненного цикла. [Локальный каталог](../../multiprocess_prototype/adapters/catalogs/service_catalog.py) тоже создаёт ServiceHost. Для пилота выбрать одного владельца запущенного экземпляра, проверять совпадение ID в каталоге и реальном маршруте. В [host.py](../../multiprocess_framework/modules/service_module/host.py) вызываются `entry.cls()` и `instance.start({})` в потоке. Явно решить передачу конфигурации и владение SQLite до первого подключения.

**Контрольная линия.** Все 50 тестов первой задачи [workspace](../../platform.code-workspace) прошли. И там, и в тестах вкладки есть предупреждение об устаревшем `legacy_sync`. Они используют полную среду Inspector. Результаты сборки выше получены отдельно. Полная регрессия Inspector Vision не проводилась.
