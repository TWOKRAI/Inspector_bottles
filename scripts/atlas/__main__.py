"""CLI atlas: `build`, `check`, `card`, `pack`, `log`, `ref`, `map`, `trace`, `requirement`, `impact`, `index`,
`lint-result`, `lint-brief`, `brief`, `metrics`, `--json` (Tasks 1.2, 1.6, 1.6b, 1.9a, 1.9b, 1.9c, 1.9f, 4.2a,
4.2b-2, 6.1c, 6.3, 6.4).

Запуск: `python -m scripts.atlas`.

Purpose: разбор argv, проводка видов card/pack/log (views.py) и ref/index (reference.py);
    корень репозитория = git toplevel (не cwd),
    база `data/atlas.sqlite` в корне.
    Коды выхода: 0 — успех, 1 — check нашёл новую blocking-находку,
    1 — `index --check`: INDEX.md отстал, 1 — `lint-result`: итог не по форме 0.7, 1 — `brief --check`: блок FACTS
    отстал от своего маркера, 2 — ошибка окружения или ввода (у `brief` и `--write` вместе с `--check`, нет файла
    или маркеров, метка FACTS без маркеров, нет DESIGN, задача или символ не найдены), 1 — `lint-brief`: в брифе есть
    ошибка (предупреждения кода не меняют), 2 — `lint-brief`: нет файла, имя не по форме, файл вне репозитория.
    `metrics`: 0 — все ячейки посчитаны, 1 — есть `?` (нарушение формы отчёта или хеш DONE вне репозитория), 2 — нет
    плана или задачи, неверный spec, usage; читает рабочее дерево, реестр не строит.
    `lint-result <файл>` не знает git и базу: ветка стоит до определения корня репозитория.
    `ref <id>... --format passport|json` (Task 4.2a): паспорт символа (`passport.py`); без `--format` ровно один id и
    прежний вывод. Код 2 по вводу: без `--format` больше одного id, `--symbol` с `--format`, `--budget`/`--all`/
    `--full` без `--format`, `--format` не `passport`/`json`, `--all` не из списка; код 2 и у ошибочного id
    (`not found`, `ambiguous`) — остальные паспорта печатаются. `--root <путь>` — корень берётся от этого пути, не от
    cwd; `--exclude <путь>` (повторяемый) — префиксы, которые паспорт не читает; без `--format` он тоже код 2.
    Task 4.5c: `--budget` < 1 у `ref` и `map` — код 2 (`atlas: --budget принимает целое >= 1`); `./`, `\\`, `..`
    и абсолютный путь внутри корня в id, цели `map` и `--exclude` приводит `modules.norm_path`, пустой путь,
    `..` выше корня и абсолютный путь вне корня — код 2 (stderr `atlas: ...`); блок `ambiguous` режется по бюджету.
    `map <юнит|файл> [--format passport|json] [--budget N] [--all <раздел>] [--full] [--ref] [--root] [--exclude]`
    (Task 4.2b-2): паспорт юнита или файла (`passport.build_map`); цель одна; `--format` по умолчанию `passport`,
    `--budget` 60; `--all` — из `passport.MAP_SHOW_ALL`. Код 2: нет цели, цель не найдена (stderr `atlas map: not
    found`), `--format` не `passport`/`json`, `--all` не из списка. `ref --all members` остаётся кодом 2.
    `trace TARGET [TARGET ...]` (Task 6.1c) выдаёт связи одного снимка Git в JSON. Неоднозначные имена дают
    варианты в `candidates`. Код 2 означает ошибку запроса, ревизии или курсора.
    `requirement` (Task 6.3) выдаёт цепочку по ID требования или адресу символа в JSON. `--requirements` задаёт
    документы из снимка Git для `requirement` и включает проверку ссылок в `check`. `--runs` читает локальный файл.
    `impact --base REF --ref REF` (Task 6.4) показывает влияние изменения и основания для выбора проверок.
    `pack TASK --format brief|json` (Task 6.5) выбирает поля брифа. `--section` оставляет один раздел.
Public API: main.
Stability: lite
"""

from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path

if not __package__:  # запуск путём `python <repo>/scripts/atlas`: кодовый корень в sys.path (DESIGN 7), не --root
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.atlas import brief, lint_brief, metrics, passport, reference, result_form, store, views  # noqa: E402
from scripts.atlas.adapters.plans import live_plans  # noqa: E402
from scripts.atlas.build import build, to_json  # noqa: E402
from scripts.atlas.check import check, legacy_before  # noqa: E402
from scripts.atlas.tree import AtlasError, git, resolve, run_git  # noqa: E402

__all__ = ["main"]


def _parser() -> argparse.ArgumentParser:
    from scripts.atlas.workspace import configure

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--main-ref", default=argparse.SUPPRESS, help="ref main-правил (по умолчанию main, иначе origin/main)"
    )
    with_ref = argparse.ArgumentParser(add_help=False)
    with_ref.add_argument("--ref", default=argparse.SUPPRESS, help="ревизия сборки (по умолчанию HEAD)")
    # SUPPRESS и никаких set_defaults: общий Action с default=None затирал бы флаг, данный до подкоманды
    top = argparse.ArgumentParser(
        prog="atlas",
        parents=[common, with_ref],
        description="Рабочая копия: context SYMBOL [--task PLAN#ID], focus, read, workspace, doctor. "
        "История Git: card, ref, map, trace, impact. См. docs/atlas/WORKSPACE.md",
    )
    top.add_argument("--json", action="store_true", help="напечатать реестр --ref (по умолчанию HEAD) как JSON")
    sub = top.add_subparsers(dest="command")
    configure(sub.add_parser("workspace", help="модули, планы, документация и тесты рабочей копии"))
    doctor = sub.add_parser("doctor", help="проверить снимок, ветку, целостность HTML, JSON и индекс focus")
    doctor.add_argument("--root", type=Path)
    doctor.add_argument("--repair", action="store_true", help="восстановить снимок и повреждённый индекс focus")
    doctor.add_argument("--format", choices=("brief", "json"), default="brief")
    read = sub.add_parser("read", help="короткая выдержка по адресу или имени в рабочей копии")
    read.add_argument("target", help="path:line, path:start-end, адрес@версия, path.py:Class.method или path с --find")
    read.add_argument("--find", help="точная подстрока в выбранном файле")
    read.add_argument("--root", type=Path)
    read.add_argument("--expect", help="версия из предыдущего ответа read")
    read.add_argument("--around", type=int, help="строк по обе стороны адреса (0..40, по умолчанию 4)")
    read.add_argument("--budget", type=int, default=2000, help="верхняя граница ответа в байтах UTF-8")
    read.add_argument("--format", choices=("brief", "json"), default="brief")
    focus = argparse.ArgumentParser(add_help=False)
    focus.add_argument("--file", help="уточнить путь определения")
    focus.add_argument("--hint", help="дополнительный термин для выбора документа и теста")
    focus.add_argument("--engine", choices=("auto", "git", "fts"), default="auto", help="поиск кандидатов для focus")
    focus.add_argument("--root", type=Path)
    focus.add_argument("--budget", type=int, default=None, help="лимит выдачи UTF-8 в байтах")
    focus.add_argument("--format", choices=("brief", "json"), default="brief")
    short = sub.add_parser("focus", parents=[focus], help="быстро найти определение Python, реализации, планы и тесты")
    short.add_argument("symbol", help="имя Python или Class.method")
    short.add_argument("--no-refresh", action="store_true", help="поиск без пересборки планов")
    context = sub.add_parser(
        "context",
        parents=[focus],
        help="начать правку с символа, контракта, проверок и плана",
        description="Контекст рабочей копии по символу, --file ПУТЬ или --changed.",
    )
    target = context.add_mutually_exclusive_group()
    target.add_argument("symbol", nargs="?", help="имя Python или Class.method")
    target.add_argument("--changed", action="store_true", help="собрать задачи и тесты по правкам от HEAD")
    context.add_argument("--task", help="добавить бриф рабочей копии, с --changed ограничиться его FILES")
    context.add_argument("--runs", action="append", help="отчёт record-pytest --trace-lines, можно повторить")
    context.add_argument("--project", help="ожидаемое имя проекта для --runs")
    context.add_argument("--line", type=int, help="для --runs оставить наблюдения конкретной строки тела")
    context.add_argument("--journal-config", help="YAML системы или секции documents для IJournalStorage")
    context.add_argument(
        "--journal-resolution",
        nargs=2,
        metavar=("RECIPE", "REPORT"),
        help="YAML рецепта и локальный JSON разрешения поверх --journal-config",
    )
    context.add_argument("--observation", type=Path, help="локальный JSON наблюдения хранилища для --journal-config")
    sub.add_parser("build", parents=[common, with_ref], help="собрать реестр")
    check_parser = sub.add_parser("check", parents=[common], help="гейт против merge-base")
    check_parser.add_argument("--base", default=None)
    check_parser.add_argument(
        "--requirements", action="append", metavar="DOC", help="документ требований (повторяемый)"
    )
    requirement_parser = sub.add_parser(
        "requirement", parents=[common, with_ref], help="проследить требование и результаты проверок (JSON)"
    )
    requirement_parser.add_argument("--project", required=True, metavar="NAME", help="имя проекта")
    requirement_parser.add_argument(
        "--requirements", action="append", metavar="DOC", help="документ требований Git (повторяемый)"
    )
    requirement_target = requirement_parser.add_mutually_exclusive_group(required=True)
    requirement_target.add_argument("--id", dest="req_id", metavar="ID", help="идентификатор требования")
    requirement_target.add_argument("--symbol", metavar="path.py::name", help="адрес символа реализации")
    requirement_target.add_argument("--worktree", action="store_true", help="сверить отчёт pytest с рабочими файлами")
    requirement_parser.add_argument("--test", help="точный nodeid либо путь.py::Класс.метод при --worktree")
    requirement_parser.add_argument("--runs", metavar="FILE", help="локальный JSON-файл с результатами проверок")
    requirement_parser.add_argument(
        "--root", metavar="DIR", help="путь для поиска корня репозитория (по умолчанию cwd)"
    )
    recorder = sub.add_parser("record-pytest", help="запустить указанные тесты и записать новый локальный отчёт")
    recorder.add_argument("--project", required=True)
    recorder.add_argument("--trace-lines", action="store_true", help="измерить строки Python во время каждого call")
    recorder.add_argument("--output", type=Path, required=True, help="новый файл JSON")
    recorder.add_argument("pytest_args", nargs=argparse.REMAINDER, help="-- test_file.py [test_file.py ...] [-k ...]")
    sub.add_parser("card", parents=[common, with_ref], help="карточка модуля").add_argument("module")
    pack = sub.add_parser("pack", parents=[common, with_ref], help="бриф задачи <slug|путь плана>#<id>")
    pack.add_argument("task")
    pack.add_argument("--module", action="append", default=[], help="модуль задачи (повторяемый)")
    pack.add_argument("--format", choices=("brief", "json"), help="источники и критерии одной задачи")
    pack.add_argument("--worktree", action="store_true", help="взять локальные планы и сравнить изменения с HEAD")
    pack.add_argument("--base", help="сравнить FILES с изменениями от заданной ревизии")
    pack.add_argument(
        "--section",
        choices=("task", "acceptance", "contract", "tests", "literals", "reds", "out-of-scope", "files"),
        help="показать только один раздел с источником",
    )
    ref = sub.add_parser(
        "ref", parents=[common, with_ref], help="справочник интерфейсов и кода модуля, паспорт символа"
    )
    ref.add_argument("module", nargs="+", metavar="id", help="модуль (или id символа с --format); id идут до опций")
    ref.add_argument("--symbol", default=None, help="сузить вывод до одного символа")
    ref.add_argument("--format", default=None, help="паспорт символа: passport (текст) или json; id можно несколько")
    ref.add_argument("--budget", type=int, default=None, help="строк на паспорт (по умолчанию 40); нужен --format")
    ref.add_argument(
        "--all", action="append", default=[], help="не резать раздел паспорта (повторяемый); нужен --format"
    )
    ref.add_argument("--full", action="store_true", help="паспорт без среза; нужен --format")
    ref.add_argument("--root", default=None, help="корень репозитория берётся от этого пути (по умолчанию cwd)")
    ref.add_argument("--exclude", action="append", default=[], help="префикс пути, который паспорт не читает")
    ref.add_argument("--import-root", action="append", help="корень импорта Python в ревизии Git (повторяемый)")
    mp = sub.add_parser("map", parents=[common, with_ref], help="паспорт юнита (id реестра) или файла (путь .py)")
    mp.add_argument("target", metavar="юнит|файл", help="id юнита реестра или путь .py от корня репозитория")
    mp.add_argument("--format", default="passport", help="passport (текст, по умолчанию) или json")
    mp.add_argument("--budget", type=int, default=60, help="строк на цель (по умолчанию 60)")
    mp.add_argument(
        "--all", action="append", default=[], help="не резать раздел (повторяемый): " + ", ".join(passport.MAP_SHOW_ALL)
    )
    mp.add_argument("--full", action="store_true", help="паспорт без среза")
    mp.add_argument("--root", default=None, help="корень репозитория берётся от этого пути (по умолчанию cwd)")
    mp.add_argument("--exclude", action="append", default=[], help="префикс пути, который паспорт не читает")
    mp.add_argument("--import-root", action="append", help="корень импорта Python в ревизии Git (повторяемый)")
    trace_parser = sub.add_parser(
        "trace",
        parents=[with_ref],
        help="проследить статические связи в одном снимке Git (JSON или brief)",
        description="Показывает связи, места использования и адреса объявлений в одном снимке Git.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Примеры:\n"
            "  atlas trace src/app.py --kind import --direction out --format brief\n"
            "  atlas trace src/app.py::run --kind call --direction in --depth 2\n"
            "  atlas trace src/app.py src/model.py --within\n"
            "  atlas trace recipe.yaml::out:process.plugin.port --kind wire\n"
            "\nДля следующего шага передайте адрес из edges[].source или edges[].target.\n"
            "Для следующей страницы повторите запрос с --cursor из page.next_cursor.\n"
            "При смене снимка или запроса начните с первой страницы.\n"
            "Если имя неоднозначно, выберите точный адрес из candidates[].id.\n"
            "Неверная цель, ревизия, глубина, лимит или курсор дают код 2 и сообщение в stderr.\n"
            "Рабочие отличия в stale. Динамические вызовы и доставка не доказаны. См. docs/atlas/TRACE.md."
        ),
    )
    trace_parser.add_argument(
        "targets",
        nargs="+",
        metavar="TARGET",
        help="путь .py, путь.py::имя, имя объявления, ID модуля, путь .yaml или путь.yaml::out:процесс.плагин.порт",
    )
    trace_parser.add_argument(
        "--direction",
        choices=("in", "out", "both"),
        default="both",
        help="in — к источникам, out — к целям, both — в обе стороны (по умолчанию both)",
    )
    trace_parser.add_argument("--depth", type=int, default=1, help="число шагов от 1 до 5 (по умолчанию 1)")
    trace_parser.add_argument("--limit", type=int, default=10, help="связей на страницу от 1 до 100 (по умолчанию 10)")
    trace_parser.add_argument("--cursor", help="курсор следующей страницы того же запроса на том же снимке")
    trace_parser.add_argument(
        "--within", action="store_true", help="показать связи только между указанными целями (не менее двух)"
    )
    trace_parser.add_argument(
        "--kind", choices=("import", "call", "reexport", "wire"), action="append", help="вид связи (повторяемый)"
    )
    trace_parser.add_argument(
        "--format",
        choices=("json", "brief"),
        default="json",
        help="JSON (по умолчанию) или brief с пронумерованными адресами для агента",
    )
    trace_parser.add_argument("--root", help="путь для поиска корня репозитория (по умолчанию cwd)")
    trace_parser.add_argument("--import-root", action="append", help="корень импорта Python в снимке Git (повторяемый)")
    impact_parser = sub.add_parser("impact", help="оценить влияние изменения между двумя снимками Git")
    impact_parser.add_argument("--base", required=True, metavar="REF", help="исходная ревизия")
    impact_parser.add_argument("--ref", default=argparse.SUPPRESS, metavar="REF", help="новая ревизия (обязательна)")
    impact_parser.add_argument("--root", metavar="DIR", help="путь для поиска корня репозитория (по умолчанию cwd)")
    impact_parser.add_argument("--import-root", action="append", metavar="PATH", help="корень импорта (повторяемый)")
    impact_parser.add_argument("--exclude-tests", action="store_true", help="исключить тесты из графа")
    impact_parser.add_argument("--format", choices=("brief", "json"), default="json", help="формат вывода")
    index = sub.add_parser("index", parents=[common, with_ref], help="индекс проекта (docs/atlas/INDEX.md)")
    index.add_argument("--write", action="store_true", help="записать docs/atlas/INDEX.md")
    index.add_argument("--check", action="store_true", help="сверить docs/atlas/INDEX.md с индексом (код 1 — отстал)")
    log = sub.add_parser("log", parents=[common], help="first-parent лог модуля по main-ref")
    log.add_argument("module")
    log.add_argument("-n", type=int, default=30)
    blk = sub.add_parser("brief", parents=[common, with_ref], help="блок FACTS брифа задачи <slug>#<id>")
    blk.add_argument("task")
    blk.add_argument("--module", action="append", default=[], help="модуль задачи (повторяемый)")
    blk.add_argument("--symbol", default=None, help="объект задачи (по умолчанию из текста задачи)")
    blk.add_argument("--write", action="store_true", help="записать блок в tasks/<id>.md плана")
    blk.add_argument("--check", action="store_true", help="сверить рабочее дерево с маркером (код 1 — отстал)")
    sub.add_parser("lint-result", help="проверить итог задачи по форме 0.7 (без git и базы)").add_argument("file")
    lb = sub.add_parser("lint-brief", help="проверить бриф tasks/<id>[.<роль>].md (форма, повтор команд, REDS)")
    lb.add_argument("file")
    lb.add_argument("--no-replay", action="store_true", help="не запускать команды строк факта и сбор тестов")
    lb.add_argument("--no-fresh", action="store_true", help="не сверять FACTS со свежестью маркера")
    mt = sub.add_parser("metrics", help="таблица M1-M4 по брифам плана: <spec>... [--base <spec>]...")
    mt.add_argument("specs", nargs="*", help="<slug> (все задачи плана) или <slug>#<id>")
    mt.add_argument("--base", action="append", default=[], help="колонка-основа для сравнения (повторяемый)")
    return top


def _default_main_ref(root: Path) -> str:
    return "main" if run_git(root, "rev-parse", "--verify", "-q", "main").returncode == 0 else "origin/main"


_FORMATS = ("passport", "json")
_BUDGET_ERROR = "atlas: --budget принимает целое >= 1"
_MORE_HINT = "уточните путь::имя"


def _ref_usage_error(args: argparse.Namespace) -> str | None:
    """Текст ошибки ввода подкоманды `ref` (код 2) или None; тексты постоянные, значения флагов в них не входят."""
    if args.format is None:
        if len(args.module) > 1:
            return "atlas ref: без --format нужен ровно один id"
        if args.budget is not None or args.all or args.full:
            return "atlas ref: --budget, --all и --full требуют --format"
        if args.exclude:
            return "atlas ref: --exclude требует --format"
        if args.import_root:
            return "atlas ref: --import-root требует --format"
        return None
    if args.format not in _FORMATS:
        return "atlas ref: --format принимает passport или json"
    if args.symbol is not None:
        return "atlas ref: --symbol несовместим с --format"
    if any(name not in passport.SHOW_ALL_SECTIONS for name in args.all):
        return "atlas ref: --all принимает used_by, call_sites, subclasses, structural, tests"
    return _BUDGET_ERROR if args.budget is not None and args.budget < 1 else None


def _map_usage_error(args: argparse.Namespace) -> str | None:
    """Текст ошибки ввода подкоманды `map` (код 2) или None; тексты постоянные, значения флагов в них не входят.

    Цель обязательна на уровне argparse (нет цели -> код 2 из `parse_args`)."""
    if args.format not in _FORMATS:
        return "atlas map: --format принимает passport или json"
    if any(name not in passport.MAP_SHOW_ALL for name in args.all):
        return "atlas map: --all принимает " + ", ".join(passport.MAP_SHOW_ALL)
    return _BUDGET_ERROR if args.budget < 1 else None


def _map_passport(root: Path, ref: str, args: argparse.Namespace) -> int:
    """`map <цель>`: паспорт юнита или файла (JSON — список из одного объекта, как у `ref`; текст — `render_text`).

    Pre: ввод прошёл `_map_usage_error`. Post: 0 — паспорт напечатан; 2 — цель не найдена (`AtlasError("not found")`
    из `passport.build_map` -> stderr `atlas map: not found`, без значения цели) или ревизия `--ref` не разрешается
    (`AtlasError` с текстом `resolve` уходит в общий обработчик `main`, код 2). stdout при коде 2 пуст.
    """
    try:
        record = passport.build_map(
            root, ref, args.target, exclude=tuple(args.exclude), import_roots=tuple(args.import_root or ["."])
        )
    except AtlasError as exc:
        if str(exc) != "not found":
            raise
        print("atlas map: not found", file=sys.stderr)
        return 2
    if args.format == "json":
        print(json.dumps([record], ensure_ascii=False, indent=2))
    else:
        print(passport.render_text(record, budget=args.budget, show_all=frozenset(args.all), full=args.full))
    return 0


def _trace(root: Path, ref: str, args: argparse.Namespace) -> int:
    from scripts.atlas.trace import render_brief, trace

    record = trace(
        root,
        ref,
        args.targets,
        direction=args.direction,
        depth=args.depth,
        limit=args.limit,
        cursor=args.cursor,
        within=args.within,
        kinds=tuple(args.kind or ()),
        import_roots=tuple(args.import_root or (".",)),
    )
    print(
        render_brief(record)
        if args.format == "brief"
        else json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    )
    return 0


def _impact_usage_error(args: argparse.Namespace) -> str | None:
    if not getattr(args, "ref", None):
        return "atlas impact: укажите --ref REF"
    if hasattr(args, "main_ref"):
        return "atlas impact: параметр --main-ref не поддерживается"
    return None


def _impact(root: Path, ref: str, args: argparse.Namespace) -> int:
    from scripts.atlas.impact import impact, render_brief

    record = impact(
        root,
        args.base,
        ref,
        import_roots=tuple(args.import_root or (".",)),
        exclude_tests=args.exclude_tests,
    )
    print(render_brief(record) if args.format == "brief" else json.dumps(record, ensure_ascii=False))
    return 0


def _error_block(record: dict, budget: int) -> str:
    """Блок текста ошибочного id: `== id ==`, ошибка, кандидаты. Блок не длиннее `budget` строк, но не короче трёх:
    кандидаты, что не влезли, заменяет `ещё N; уточните путь::имя` (кандидатов `max(budget - 3, 0)`). Влезли все
    (`2 + N <= budget`) — хвоста нет: `ещё 1` стоил бы строку, как сам кандидат. Хвост — только если что-то скрыто:
    `not found` (кандидатов нет) при любом бюджете — две строки."""
    head = [f"== {record['id']} ==", record["error"]]
    candidates = record.get("candidates", [])
    if len(head) + len(candidates) <= budget:
        return "\n".join([*head, *candidates])
    keep = max(budget - 3, 0)
    hidden = len(candidates) - keep
    return "\n".join([*head, *candidates[:keep], *([f"ещё {hidden}; {_MORE_HINT}"] if hidden > 0 else [])])


def _ref_passport(root: Path, ref: str, args: argparse.Namespace) -> int:
    """`ref <id>... --format`: паспорта в порядке id; ошибочный id -> строка в stderr и код 2, остальные печатаются."""
    records = passport.passports_for(
        root, ref, list(args.module), exclude=tuple(args.exclude), import_roots=tuple(args.import_root or ["."])
    )
    failed = False
    for number, record in enumerate(records, 1):
        if "error" in record:
            failed = True
            print(f"atlas ref: id {number}: {record['error']}", file=sys.stderr)
    if args.format == "json":
        print(json.dumps(records, ensure_ascii=False, indent=2))
        return 2 if failed else 0
    budget = 40 if args.budget is None else args.budget
    blocks = []
    for record in records:
        if "error" in record:
            blocks.append(_error_block(record, budget))
        else:
            blocks.append(passport.render_text(record, budget=budget, show_all=frozenset(args.all), full=args.full))
    print("\n\n".join(blocks))
    return 2 if failed else 0


def _lint_result(file: str) -> int:
    """Строки `result_form.lint` и итог `lint-result: нарушений N`; нет файла или не читается -> 2."""
    try:
        text = Path(file).read_bytes().decode("utf-8-sig", "replace")  # байты как есть: CRLF разбирает парсер
    except OSError:
        print(f"lint-result: нет файла {file}", file=sys.stderr)
        return 2
    found = result_form.lint(text)
    print("\n".join([*(f"  {line}" for line in found), f"lint-result: нарушений {len(found)}"]))
    return 1 if found else 0


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 2
    ref = getattr(args, "ref", None) or "HEAD"
    if args.command == "requirement":
        if args.worktree:
            if not args.runs or args.requirements or hasattr(args, "ref") or hasattr(args, "main_ref"):
                print("atlas requirement: --worktree requires --runs and no Git options", file=sys.stderr)
                return 2
        elif not args.requirements or args.test is not None:
            print("atlas requirement: --requirements with --id or --symbol, --test with --worktree", file=sys.stderr)
            return 2
    # верна ровно одна форма: --json без подкоманды либо подкоманда без --json; `check` не знает --ref
    both = getattr(args, "write", False) and getattr(args, "check", False)  # только у `index` и `brief`
    if (
        args.json == (args.command is not None)
        or both
        or (args.command in ("check", "log", "lint-result", "lint-brief", "metrics") and hasattr(args, "ref"))
    ):
        parser.print_usage(sys.stderr)
        print(
            "atlas: нужна ровно одна форма: build, check, card, pack, log, ref, map, trace, requirement, impact, "
            "workspace, read, focus, index, lint-result, lint-brief, brief, metrics или --json",
            file=sys.stderr,
        )
        return 2
    if args.command == "workspace":
        from scripts.atlas.workspace import run

        if hasattr(args, "ref") or hasattr(args, "main_ref"):
            print("atlas workspace: --ref and --main-ref are not valid for the worktree", file=sys.stderr)
            return 2
        return run(args)
    if args.command == "metrics" and not (args.specs or args.base):
        parser.print_usage(sys.stderr)
        print("atlas metrics: нужен хотя бы один <spec> или --base <spec>", file=sys.stderr)
        return 2
    if args.command == "lint-result":  # до корня репозитория: работает и вне git-репо
        return _lint_result(args.file)
    usage_check = {"ref": _ref_usage_error, "map": _map_usage_error, "impact": _impact_usage_error}.get(args.command)
    if usage_check is not None and (usage_error := usage_check(args)) is not None:  # до git: ввод не зависит от репо
        parser.print_usage(sys.stderr)
        print(usage_error, file=sys.stderr)
        return 2
    try:
        root_arg = getattr(args, "root", None)
        start = Path(root_arg) if root_arg is not None else Path.cwd()
        root = Path(git(start, "rev-parse", "--show-toplevel"))
        if args.command == "record-pytest":
            from scripts.atlas.pytest_runs import record

            if hasattr(args, "ref") or hasattr(args, "main_ref") or root.resolve() != Path.cwd().resolve():
                raise AtlasError("atlas record-pytest: run at worktree root without Git options")
            return record(root.resolve(), args.project, args.output, args.pytest_args, trace_lines=args.trace_lines)
        if args.command == "requirement" and args.worktree:
            from scripts.atlas.pytest_runs import load_runs
            from scripts.atlas.requirements import worktree_observations

            report = worktree_observations(root.resolve(), args.project, load_runs(args.runs), args.test)
            print(json.dumps(report, ensure_ascii=False))
            return 0
        if args.command == "doctor":
            from scripts.atlas.workspace import doctor
            from scripts.atlas.reading import verify_root

            verify_root(root.resolve(), args.root)
            if hasattr(args, "ref") or hasattr(args, "main_ref"):
                raise AtlasError("atlas doctor: worktree only")
            return doctor(root.resolve(), args)
        if args.command in ("focus", "context"):
            if args.budget is None:
                args.budget = 12000 if args.command == "context" else 3200
            from scripts.atlas.focus import render

            if hasattr(args, "ref") or hasattr(args, "main_ref"):
                raise AtlasError("atlas focus: worktree only, omit --ref and --main-ref")
            from scripts.atlas.reading import verify_root

            verify_root(root.resolve(), args.root)
            if args.command == "context" and bool(args.runs) != bool(args.project and args.project.strip()):
                raise AtlasError("atlas context: use --project and --runs together")
            if args.command == "context" and args.symbol is None:
                from scripts.atlas.changed_context import render_changed

                print(render_changed(root.resolve(), args))
                return 0
            if args.command == "context" and args.line is not None and not args.runs:
                raise AtlasError("atlas context: --line requires --runs")
            print(render(root, args))
            return 0
        if args.command == "read":
            from scripts.atlas.reading import render

            if hasattr(args, "ref") or hasattr(args, "main_ref"):
                raise AtlasError("atlas read: worktree only, omit --ref and --main-ref")
            print(render(root, args))
            return 0
        if args.command == "trace":
            return _trace(root, ref, args)
        if args.command == "impact":
            return _impact(root, ref, args)
        if args.command == "pack" and (args.format or args.worktree or args.base is not None or args.section):
            from scripts.atlas.task_context import render_brief, section_view, task_context

            if args.module or hasattr(args, "main_ref") or (args.worktree and hasattr(args, "ref")):
                raise AtlasError("atlas pack: omit --module and --main-ref, use --worktree or --ref separately")
            data = task_context(root, args.task, ref, worktree=args.worktree, base=args.base)
            if args.section:
                data = section_view(data, args.section)
            print(json.dumps(data, ensure_ascii=False) if args.format == "json" else render_brief(data))
            return 0
        main_ref = getattr(args, "main_ref", None) or _default_main_ref(root)
        if args.command == "lint-brief":  # реестр не читает и не строит: соединения нет
            code, lines = lint_brief.run(root, args.file, replay=not args.no_replay, fresh=not args.no_fresh)
            print("\n".join(lines))
            return code
        if args.command == "metrics":  # реестр не читает и не строит: соединения нет
            code, lines = metrics.run(root, args.specs, args.base)
            print("\n".join(lines))
            return code
        if args.command == "log":  # реестр не читает и не строит: соединения нет
            if args.n < 1:
                raise AtlasError("atlas: -n must be a positive integer")
            print("\n".join(views.log(root, main_ref, args.module, args.n)))
            return 0
        if args.command == "brief" and args.check:  # без сборки и SQLite
            code, lines = brief.check(root, brief.task_file(root, args.task))
            print("\n".join(lines))
            return code
        if args.command == "ref" and args.format is not None:  # паспорт читает ревизию, соединения нет
            return _ref_passport(root, ref, args)
        if args.command == "map":  # то же: ревизия, без соединения
            return _map_passport(root, ref, args)
        runs = ()
        if args.command == "requirement" and args.runs is not None:
            from scripts.atlas.pytest_runs import load_runs

            runs = load_runs(args.runs)
        con = store.connect(root / "data" / "atlas.sqlite")
        try:
            if args.command == "check":
                options = {"documents": tuple(args.requirements)} if args.requirements else {}
                code, lines = check(con, root, main_ref, args.base, **options)
                print("\n".join(lines))
                return code
            if args.command == "requirement":
                from scripts.atlas.requirements import requirement

                record = requirement(
                    con,
                    root,
                    ref,
                    main_ref,
                    project=args.project,
                    documents=tuple(args.requirements),
                    req_id=args.req_id,
                    symbol=args.symbol,
                    runs=runs,
                )
                print(json.dumps(record, ensure_ascii=False))
                return 0
            if args.command in ("card", "pack"):
                lines = (
                    views.card(con, root, ref, main_ref, args.module)
                    if args.command == "card"
                    else views.pack(con, root, ref, main_ref, args.task, args.module)
                )
                print("\n".join(lines))
                return 0
            if args.command == "ref":
                print("\n".join(reference.ref(con, root, ref, main_ref, args.module[0], args.symbol)))
                return 0
            if args.command == "brief":
                path = brief.task_file(root, args.task) if args.write else None  # плохой путь — до сборки
                block = brief.brief(con, root, ref, main_ref, args.task, args.module, args.symbol, "main_ref" in args)
                print(brief.write(root, path, block) if path else "\n".join(block))
                return 0
            if args.command == "index":
                lines = reference.index(con, root, ref, main_ref)
                if args.write or args.check:
                    return reference.index_file(root, lines, args.write)
                print("\n".join(lines))
                return 0
            if args.command == "build":
                build_id = build(con, root, ref, main_ref)
                print(f"atlas build: {store.build_row(con, build_id)[0]} main_ref={main_ref} build_id={build_id}")
                return 0
            legacy = legacy_before(root, main_ref)  # только --json; build и check его не считают
            build_id = build(con, root, ref, main_ref)
            # живое значение описывает checkout: только для HEAD и только если в корне есть plans/
            is_head = resolve(root, ref) == resolve(root, "HEAD")
            live = live_plans(root) if is_head and (root / "plans").is_dir() else None
            print(to_json(con, build_id, legacy, live))
            return 0
        finally:
            con.close()
    except AtlasError as exc:
        print(exc, file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001 - любой сбой окружения -> 2, код 1 только у находки check
        if args.command in ("focus", "doctor", "context"):
            print(f"atlas {args.command}: cannot verify worktree ({type(exc).__name__}): {exc}", file=sys.stderr)
            return 2
        print(f"atlas: internal error: {type(exc).__name__}: {exc}", file=sys.stderr)
        if args.command not in ("requirement", "impact"):
            traceback.print_exc()
        return 2


if __name__ == "__main__":
    try:
        # LF и UTF-8 и на Windows: без encoding вывод в канал идёт в cp1251, читатели UTF-8 получают мусор
        sys.stdout.reconfigure(newline="\n", encoding="utf-8")  # type: ignore[union-attr]
    except AttributeError:  # поток без reconfigure (подмена stdout)
        pass
    sys.exit(main())
