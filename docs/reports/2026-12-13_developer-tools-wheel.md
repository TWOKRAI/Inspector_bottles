# Пробный wheel Developer Tools

13.12.2026 · [Задача 1.2](../../plans/2026-12-13_developer-tools/plan.md#task-12-собрать-и-проверить-отдельный-wheel-developer-tools)

На Windows с CPython 3.12.12, Git 2.50.0 и uv 0.9.4 wheel собран из снимка Inspector `941322916` и установлен в отдельную venv с обычным разрешением зависимостей. В ней два дистрибутива, `innotech-klubok-trial==0.0.1` и `PyYAML==6.0.4`. `uv pip check` прошёл. Модули загружались из `site-packages`. В этой среде отсутствовали `scripts`, PySide6, OpenCV, NumPy, framework и прототип Inspector.

Две сборки в разных временных каталогах дали один и тот же `innotech_klubok_trial-0.0.1-py3-none-any.whl`, 271 560 байт, SHA-256 `86fa30410f34da92cd370d3f0e4b2d20bbea2ff8de87ac4539d213729464e98f`. Это опытный артефакт с тремя точками входа для проверенных сценариев. Исходная реализация в репозитории и установка Inspector сохранены.

## Результаты

| Проверка | Результат |
|---|---|
| Новый временный Git-проект с `src/demo/core.py` | `atlas ref`, `atlas map`, JSON планов и `ledger status --check` вернули 0. Запрос отсутствующего файла в `atlas map` вернул 2 |
| Сравнение со старыми CLI | У всех пяти команд совпали коды возврата и stderr. stdout совпал после нормализации поля `scanner` в двух ответах Atlas. Поле хеширует байты `scan.py`, которые изменились при переносе импорта в пространство имён `klubok` |
| Рабочее дерево цели | Побайтовый снимок фикстуры до и после команд установленного CLI совпал, включая состав каталогов. В отдельном `atlas.sqlite` появились записи `scan_cache`. Для запуска старого Atlas на Windows в этом сравнении явно передан `-X utf8` |
| Парсер планов из wheel | Подложенный в целевой проект тестовый парсер с аварийным выходом не был вызван. `ledger status --check` дал прежний результат, используя поставляемый парсер |
| Сводка Inspector | Из wheel построены HTML и JSON. Карточка Developer Tools содержала тот же якорь и счётчик, что и scoped ledger в момент проверки |
| Чтение трёх ревизий | `map` для `app_module/builder.py` в Inspector `941322916`, `ref LocalFolderBackend` в specification `3fe73cf` и `map svnhelper/shell/spec.py` в SVN `8175a8b` прошли. Git status и локальные файлы кэша целей сохранились |

## Что входило в пробную сборку

1. Временное дерево `build/src/klubok/` получило 32 Python-файла из Git. В него вошли нетестовые модули `scripts/atlas/`, `plans_ledger.py`, `plans_progress/plans_progress.py`, `s2_gate.py`, `validate_commit/__init__.py` и `validate_commit/validate_commit.py`. Для сборки добавлены пустые `__init__.py` в корень пакета и в `plans_progress/`. Импорты из `scripts` заменены в этой выгрузке на импорты из `klubok`.
2. Оба места открытия SQLite в `atlas/__main__.py` и `atlas/passport.py` используют путь `$env:KLUBOK_CACHE_DIR/<sha256 нормализованного корня Git>/atlas.sqlite`. Хеш корня разделяет кэши разных репозиториев и рабочих деревьев. Кэш фактов сохраняет свою существующую схему ключей.
3. Временный ledger загружает `plans_progress.py` из установленного пакета. Для CLI plans_progress пробный корень по умолчанию берётся из cwd. В проверках цель указана явно через `--root`. Для постоянной поставки нужны согласованные правила выбора корней и совместимость прежних входов.

Манифест `build/pyproject.toml` во временном каталоге

```toml
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "innotech-klubok-trial"
version = "0.0.1"
requires-python = ">=3.12"
dependencies = ["PyYAML>=6,<7"]

[project.scripts]
klubok-atlas = "klubok.atlas.__main__:main"
klubok-plans = "klubok.plans_progress.plans_progress:main"
klubok-ledger = "klubok.plans_ledger:main"

[tool.hatch.build.targets.wheel]
packages = ["src/klubok"]
```

Сборка, установка и проверка из чужого cwd. `$trial` указывает на корень временного опыта, `$sourcePython` — на абсолютный путь к Python 3.12, `$target` — на исследуемый Git-проект.

```powershell
uv build --wheel --python $sourcePython --out-dir "$trial/dist" "$trial/build"
uv venv --python $sourcePython "$trial/venv"
$bin = "$trial/venv/Scripts"
$wheel = "$trial/dist/innotech_klubok_trial-0.0.1-py3-none-any.whl"
uv pip install --python "$bin/python.exe" $wheel
uv pip check --python "$bin/python.exe"

$env:PYTHONPATH = $null
$env:PYTHONUTF8 = '1'
$env:KLUBOK_CACHE_DIR = "$trial/cache"
Set-Location -LiteralPath "$trial/outside"
& "$bin/klubok-atlas.exe" map src/demo/core.py --format json --root $target
& "$bin/klubok-atlas.exe" ref src/demo/core.py::Widget --format json --root $target
& "$bin/klubok-plans.exe" --json --root $target
& "$bin/klubok-ledger.exe" status --check --root $target --plan 2026-12-13_fixture.md
```

## Решения для постоянной поставки

| Что осталось в опыте | Что проверить при переносе |
|---|---|
| Частная копия исходников в TEMP | Переместить выбранные механизмы в единственный пакет и сохранить старые входы. Прогнать их паритет на том же коде, включая отпечаток сканера |
| Адреса `src/` | Карта и паспорт уже возвращают физический Git-путь. Задача 1.3 добавляет отдельное разрешение Python-имени от корня импорта и проверяет потребителя `LocalFolderBackend` |
| Кэш и корень | Разделить выбор корня проекта, корня Git и каталога кэша. При добавлении профилей включить их в ключи и проверить вложенные проекты |
| Остальные режимы старых CLI | Квалифицировать отдельно графы с grimp/griffe, `card/check`, replay и изменение реестра. Доступность подкоманды в пробном wheel сама по себе не подтверждает её переносимость |
