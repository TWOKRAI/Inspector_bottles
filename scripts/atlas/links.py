"""Индекс связей над фактами v2: кто использует символ, кто его вызывает, кто наследует, кто тестирует (Task 4.1).

Purpose: из `dict[str, FileFacts]` (ровно то, что отдаёт `scan(...).facts`: ключ — posix-путь файла от корня
    репозитория, значение — факты файла, включая поля v2 `defs`, `calls`, `test_defs`) строит индекс, который
    отвечает на вопрос «что известно о символе `путь::qualname`». Индекс считается заново при каждом вызове
    `build_links`, кэша нет (кэш `links` вне Task 4.1). Паспорт (Task 4.2a) читает только `Links.of`.
Public API: Links, build_links, BY_NAME_MAX.
Stability: lite

Pre: `facts` — отображение путь -> `FileFacts`; файлы с `error` или `v2_error` вкладывают пустые списки и не мешают
    остальным. Пустой `facts` допустим. Модуль не читает диск и git, не импортирует `multiprocess_framework`,
    `Services`, `Plugins` (сторож R1) и не бросает на пустых или неполных фактах.
Post: `build_links(facts)` детерминирован: тот же `facts` -> тот же ответ `of`, порядок записей в разделах —
    по `(where, line)`. `Links.of(ident)` не меняет индекс.

Идентификатор `ident` = `"<путь>::<qualname>"`: `scripts/x.py::Cls.method`, `scripts/x.py::func`.
Символ без записи в `defs` файла -> `of(...) is None`.

Ответ `of(ident)` — словарь; ключи-разделы (пустой раздел — `[]`, не отсутствующий ключ, кроме `structural`):

  - `used_by` — импорты символа: файлы, чей `from <модуль> import <имя>` (или `import <модуль>` при
    обращении `m.<имя>`) указывает на файл символа. Запись: `{"where": "путь:строка", "how": "import",
    "scope": .., "enclosing": ..}`; `where` — файл-импортёр и строка импорта (`ImportRec.line`); `enclosing` у импорта —
    `"<module>"`. У импорта через фасад дополнительно `via` (путь первого фасада) и `import_kind`.
  - `reexports` — места статического реэкспорта с `how: "reexport"`, отдельно от потребителей.
  - `call_sites` — разрешённые вызовы (name-call) из `CallFact`: голое имя в своём файле; голое имя по
    from-импорту символа, в том числе через реэкспорт `__init__.py` (до 5 звеньев, Task 4.5a); `m.f()` по импорту
    модуля `m`; `self.m()` внутри класса символа. Запись:
    `{"where": "путь:строка", "how": "name-call", "scope": .., "enclosing": qualname, "same_file": bool}`;
    `same_file` — вызов в файле самого символа (F2). `enclosing` — ближайший def/class вызова.
  - `call_sites_unresolved` — число (int) вызовов с совпавшим именем, которые не отнесены ни к одному символу:
    `x.m()` по произвольному получателю; голый вызов или `m.f()`, где имя (у `m.f()` — первый сегмент
    получателя) затенено; голый вызов двусмысленного from-импорта; голый вызов через фасад `__init__.py`, не
    давший адреса. Счётчик «не видно», а не список; ключ — имя, общий для всех одноимённых символов.
  - `call_sites_by_name` (Task 4.5b) — только у метода: `{"count": N, "items": [...] | None}`; у класса и функции
    ключа нет (паспорт пишет `null`).
    N — неотнесённые вызовы `x.<имя метода>(...)` из prod-файлов, где `x` не `self` (голый вызов, в том числе
    затенённый, и вызовы из тестов — нет); тип `x` не проверен, ключ — имя (общий для одноимённых методов).
    `items` — записи формы `call_sites` с `how: "by-name"` (`same_file` — вызов в файле метода) при
    N <= `BY_NAME_MAX` (10), иначе None.
  - `subclasses` — наследники: классы, чей `DefFact.bases` называет символ-класс. `how: "import"` — файл
    наследника импортирует основу; `how: "same-file"` — основа и наследник в одном файле (иерархии исключений и
    интерфейсов: без импорта; основа — класс верхнего уровня файла, имя без точки). Запись как у `used_by`, но
    `where` — `"путь:строка"` строки `class` наследника (`DefFact.line`), `enclosing` = qualname наследника.
  - `structural` — структурные двойники протокола/ABC: `{"required": [имена], "twins": [qualname с путём]}`
    или `None`. Обязательные имена — все неприватные (без `_` в начале) не-dunder методы класса-основы;
    меньше двух таких -> `None` (в ответе строка «слишком общий протокол» в ключе `note`). Двойник — класс
    с неприватным именем, имеющий все обязательные методы и НЕ наследующий основу. Раздел только у классов.
  - `tests` — тесты символа (`how: "test-body"`): функции из `test_defs`, в чьём теле символ назван
    (`CallFact.name` == имя символа) и чей файл импортирует файл символа. Запись:
    `{"where": "путь:строка", "how": "test-body", "scope": "test", "enclosing": qualname_теста}`; счёт тестов —
    `len(...)`.

Поле `scope` у каждой записи (кроме счётчика): `"test"`, если путь `where` совпал с `(^|/)tests/` или имя файла
`test_*.py`, `*_test.py`, `conftest.py` (шире `_TEST_FILE` A1: помощники внутри `tests/` тоже тест); иначе
`"prod"` (каталог `testing/` — поставляемые двойники, не тесты).

Реэкспорт (Task 4.5a). Голое имя по `from pkg import X`, где `pkg/__init__.py` имя не определяет, идёт по записям
`ImportRec` на уровне модуля или с явным возвратом имени в `__getattr__` по PEP 562. До определения не более
пяти файлов `__init__.py`. Отсутствие единственного адреса оставляет вызов в `call_sites_unresolved`.
Импорты потребителей относятся к определению в `used_by`. `m.X()` по `import pkg` через фасад не разрешается.

Затенение (Task 4.5a). Голый вызов `f()` (и `m.f()` по первому сегменту получателя) не относится к символу, если
имя — параметр `def` цепочки охватывающих вызова или `def`/`class`, вложенный в функцию или метод этой цепочки;
одноимённый метод охватывающего класса не затеняет. Сигнатура, которая не разбирается, затеняет любое имя. Без
анализа потока: порядок объявлений, ветки `if`, присваивания, `lambda` и переменные включений не учитываются.

Двусмысленность (Task 4.5a). Различных определений `(путь, имя)` у from-импортов имени в файле (после реэкспорта)
>= 2 -> голые вызовы имени в файле не относятся никому. `from pkg import X` + `from pkg.core import X` к одному
определению — не двусмысленны. Своё определение файла побеждает from-импорт без проверки двусмысленности.

Что НЕ разрешается (граница «не видно» паспорта): реэкспорт сверх 5 звеньев, через `*` или `importlib`;
динамические вызовы (`getattr`, строки); вызовы по алиасу. В `call_sites` такие вызовы не попадают; считаются ли
они в `call_sites_unresolved`, зависит от формы алиаса:
  - `import m as x; x.f()` — вызов с получателем `x`, не разрешённый в символ: СЧИТАЕТСЯ в `call_sites_unresolved`
    (как любой `x.m()` по произвольному получателю);
  - `from a import f as g; g()` — голое имя `g` без определения и без from-импорта под этим именем: нигде НЕ
    считается ни в `call_sites`, ни в `call_sites_unresolved`; сам импорт при этом попадает в `used_by` символа `f`.

Ещё неточности затенения (Task 4.5a, ревью stage 5):
  - `" -> "` внутри значения по умолчанию ломает разбор сигнатуры: затенено любое имя (на дереве 0 из 57 669 def);
  - не учитываются присваивание, `lambda`, переменные включений и тело класса (`class A: def helper(): ...;
    x = helper()` — вызов в теле класса относится к верхнему `helper`, если такой есть);
  - у `@property` + `@x.setter` берётся первый `DefFact` qualname: параметры сеттера не видны (на дереве 0 вызовов).

  - `bases` (Task 4.1b) — основы класса в порядке `DefFact.bases`, по одной записи на основу (разрешённую или нет):
    `{"name": .., "where": "путь:строка", "how": .., "scope": ..}`. `name` — сырой текст основы (`m.Base`, `Base[T]`),
    не лист; `where` — строка `class` ОСНОВЫ (не строка импорта); `how` — `"same-file"` (основа из своего файла) или
    `"import"`; `scope` — по файлу основы (не наследника). Разрешение то же, что у `subclasses`: имя класса своего
    файла; from-импорт; `m.Base` по импорту модуля `m`; у `Base[T]` — имя до `[`; импорт из `__init__.py` — по
    реэкспорту до файла определения (Task 4.5a, те же 5 звеньев). Основа без адреса (`abc.ABC`, `object`,
    `Protocol`, реэкспорт сверх 5 звеньев, алиас `as`, вызов `Base(1)`) — запись есть, `where`, `how`, `scope`
    равны None: `where: None` значит «адрес не разрешён», а не «не искали». Счётчика неразрешённых нет. У класса без
    основ — `[]`; у функции и метода — `None`. Глубина — один уровень: цепочки основ нет.

Не входит: `inherited_members` и цепочка основ глубже одного уровня; `command_specs` (Task 4.2a).
"""

from __future__ import annotations

import ast
import builtins
import functools
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, NamedTuple

from scripts.atlas.scan import CallFact, DefFact, FileFacts, ImportIndex, ImportRec, is_type_checking

if TYPE_CHECKING:
    from scripts.atlas.tree import Tree

__all__ = ["BY_NAME_MAX", "Links", "build_links", "filter_trace_calls"]

TOO_GENERIC = "слишком общий протокол: меньше двух обязательных методов"
_TEST_PATH = re.compile(r"(^|/)tests/|(^|/)(test_[^/]*|[^/]*_test|conftest)\.py$")
_REEXPORT_HOPS = 5  # звено — один `__init__.py`, через который идёт реэкспорт (Task 4.5a, решение лида а)
# `call_sites_by_name.items` — адреса при N <= 10, иначе None: у 74% prod public методов на HEAD <= 10 (Task 4.5b)
BY_NAME_MAX = 10

type _Sym = tuple[str, str]  # (путь, qualname)
type _TraceCall = tuple[int, str, _Sym]
type _ImportSyntax = tuple[int, str | None, str | None]
type _FacadeBinding = tuple[str, _ImportSyntax, int, str]
type _FacadeHop = tuple[str, str, tuple[_FacadeBinding, ...]]
type _PackageBinding = tuple[str, str, str]


class _TraceImport(NamedTuple):
    record: ImportRec
    origin: str | None
    symbol: _Sym | None
    facades: tuple[_FacadeHop, ...] = ()
    package: _PackageBinding | None = None


@functools.cache  # путь -> scope: ~108 тыс. записей на дереве, ~4,4 тыс. путей (Task 4.5a, бюджет Kill-2)
def _scope(path: str) -> str:
    return "test" if _TEST_PATH.search(path) else "prod"


def _is_init(path: str) -> bool:
    return path == "__init__.py" or path.endswith("/__init__.py")


def _base_leaf(base: str) -> str:
    """`pkg.mod.Base[T]` -> `Base`: листовое имя основы без параметров."""
    return base.split("[", 1)[0].rsplit(".", 1)[-1].strip()


def _entry(path: str, line: int, how: str, enclosing: str) -> dict:
    return {"where": f"{path}:{line}", "how": how, "scope": _scope(path), "enclosing": enclosing}


def _sorted(entries: list[tuple[str, int, dict]]) -> list[dict]:
    return [dict(e) for _, _, e in sorted(entries, key=lambda x: (x[0], x[1]))]


def _exports(rec: ImportRec) -> tuple[tuple[str, str], ...]:
    return rec.exports if rec.exports is not None else tuple((name, name) for name in rec.names if name != "*")


def _trace_id(path: str, qualname: str = "<module>") -> str:
    return path if qualname == "<module>" else f"{path}::{qualname}"


def _trace_gap(path: str, line: int, owner: str, name: str, reason: str, relation: str) -> dict:
    return {
        "kind": "gap",
        "source": _trace_id(path, owner),
        "site": {"path": path, "line": line},
        "name": name,
        "reason": reason,
        "relation": relation,
    }


def _trace_import_provenance(edge: dict, proof: _TraceImport) -> None:
    if proof.facades:
        edge["via"] = proof.facades[0][0]
        edge["_via_bindings"] = proof.facades
        if len(proof.facades) > 1:
            edge["via_chain"] = [path for path, _, _ in proof.facades]
    if proof.package is not None:
        edge["_package_binding"] = proof.package


class Links:
    """Индекс связей; создаётся `build_links`. Ответы `of` — свежие словари: правка ответа индекс не меняет."""

    def __init__(self, facts: dict[str, FileFacts] | None = None, *, index: ImportIndex | None = None) -> None:
        self._facts: dict[str, FileFacts] = dict(facts or {})
        self._defs: dict[str, dict[str, DefFact]] = {}  # путь -> qualname -> первый DefFact
        self._used_by: dict[_Sym, list[tuple[str, int, dict]]] = defaultdict(list)
        self._facade_sites: dict[_Sym, list[tuple[str, int, dict]]] = defaultdict(list)
        self._calls: dict[_Sym, list[tuple[str, int, dict]]] = defaultdict(list)
        self._unresolved: dict[str, int] = defaultdict(int)  # имя -> число неотнесённых `x.m()`
        # имя -> (путь, строка, enclosing) неотнесённых prod-вызовов `x.m()`, `x` не None и не `self` (Task 4.5b)
        self._by_name: dict[str, list[tuple[str, int, str]]] = defaultdict(list)
        self._subclasses: dict[_Sym, list[tuple[str, int, dict]]] = defaultdict(list)
        self._bases: dict[_Sym, list[dict]] = {}  # класс -> основы в порядке `DefFact.bases`, с адресом или None
        self._importers: dict[str, set[str]] = defaultdict(set)  # путь -> файлы, чьи импорты указывают на него
        self._tests_by_name: dict[str, dict[str, list[tuple[str, int]]]] = {}  # файл -> имя -> тесты, его вызвавшие
        self._methods_of: dict[_Sym, list[str]] = {}  # класс -> имена прямых методов в порядке определения
        self._classes_with: dict[str, set[_Sym]] = defaultdict(set)  # неприватный метод -> классы с ним
        self._params: dict[str, frozenset[str] | None] = {}  # сигнатура -> имена параметров; None — не разобрана
        self._reexports: dict[tuple[str, str], _Sym | None] = {}  # (`__init__.py`, имя) -> определение или None
        self._locals: dict[tuple[str, str], frozenset[str] | None] = {}  # (путь, enclosing) -> локальные имена
        self._children: dict[str, dict[str, set[str]]] = {}  # путь -> qualname -> имена вложенных def/class
        self._build(index if index is not None else ImportIndex(self._facts))

    # ------------------------------------------------------------------ построение

    def _build(self, index: ImportIndex) -> None:
        for path, facts in self._facts.items():
            table: dict[str, DefFact] = {}
            for d in facts.defs:
                table.setdefault(d.qualname, d)
            self._defs[path] = table
            for d in table.values():
                if d.kind != "class":
                    continue
                sym = (path, d.qualname)
                prefix = d.qualname + "."
                names = [q[len(prefix) :] for q, x in table.items() if x.kind == "method" and q.startswith(prefix)]
                self._methods_of[sym] = [n for n in names if "." not in n]
                for name in self._methods_of[sym]:
                    if not name.startswith("_"):
                        self._classes_with[name].add(sym)
        for path, facts in self._facts.items():
            from_names, modules, from_targets = self._imports(index, path, facts)
            self._index_calls(path, facts, self._from_definitions(index, from_targets), modules)
            self._index_subclasses(index, path, facts, from_names, modules)
            self._index_tests(path, facts)

    def _imports(
        self, index: ImportIndex, path: str, facts: FileFacts
    ) -> tuple[dict[str, tuple[str, int]], dict[str, tuple[str, int]], dict[str, list[str]]]:
        """Импорты файла: имена `from m import f` и модули (`import m`, `from pkg import mod`) -> (цель, строка);
        третий словарь — все различные цели from-импортов имени в порядке записей (для двусмысленности)."""
        from_names: dict[str, tuple[str, int]] = {}
        modules: dict[str, tuple[str, int]] = {}
        from_targets: dict[str, list[str]] = {}
        for rec in facts.imports:
            resolved = index.resolve(path, rec)
            if resolved.status != "internal":
                continue
            base = index.import_base(path, rec)
            unaliased = (
                {name for name, local in zip(rec.names, rec.bound, strict=True) if name == local}
                if rec.bound is not None
                else set(rec.names)
            )
            for target, names in resolved.targets:
                if target != path:
                    self._importers[target].add(path)
                if not rec.is_from:
                    modules.setdefault(rec.module or "", (target, rec.line))
                    continue
                for name in names:
                    if name == "*":
                        continue
                    if index.module_name(target) == f"{base}.{name}":  # `from pkg import mod`: имя — модуль
                        if name in unaliased:
                            modules.setdefault(name, (target, rec.line))
                    else:
                        if name in unaliased:
                            from_names.setdefault(name, (target, rec.line))
                            targets = from_targets.setdefault(name, [])
                            if target not in targets:
                                targets.append(target)
                        if target != path:
                            self._index_symbol_import(index, path, rec, target, name)
        return from_names, modules, from_targets

    def _index_symbol_import(self, index: ImportIndex, path: str, rec: ImportRec, target: str, name: str) -> None:
        """Записывает место импорта у определения и отделяет статический реэкспорт."""
        origin = (target, name)
        definition = origin if self._top(*origin) else self._follow_reexport(index, *origin)
        entry = _entry(path, rec.line, "import", "<module>")
        if definition is None:
            self._used_by[origin].append((path, rec.line, entry))  # импорт константы, привязки или неизвестного имени
            return
        if definition[0] == path:
            return
        if definition != origin:
            entry.update(via=target, import_kind=rec.kind)
        if _is_init(path) and any(
            name == source
            and not self._top(path, exported)
            and self._follow_reexport(index, path, exported) == definition
            for source, exported in _exports(rec)
        ):
            entry.update(how="reexport", import_kind=rec.kind)
            self._facade_sites[definition].append((path, rec.line, entry))
        else:
            self._used_by[definition].append((path, rec.line, entry))

    def _reexport_targets(
        self, index: ImportIndex, path: str, name: str, bindings: list[_FacadeBinding] | None = None
    ) -> set[_Sym]:
        """Возможные пары «файл, имя» для статически реэкспортированного имени."""
        facts = self._facts.get(path)
        targets: set[_Sym] = set()
        if facts is None:
            return targets
        for rec in facts.imports:
            sources = {source for source, exported in _exports(rec) if exported == name}
            if not rec.is_from or not sources:
                continue
            resolved = index.resolve(path, rec)
            if resolved.status != "internal":
                return set()
            base = index.import_base(path, rec)
            for target, names in resolved.targets:
                for source in sources.intersection(names):
                    if index.module_name(target) == f"{base}.{source}":  # `from . import mod` — импорт модуля
                        return set()
                    targets.add((target, source))
                    if bindings is not None:
                        syntax = (rec.level, rec.module, source)
                        bindings.extend(
                            (rec.kind, syntax, rec.line, local)
                            for imported, local in zip(rec.names, rec.bound or rec.names, strict=True)
                            if imported == source
                        )
                    sources.discard(source)
            if sources:  # часть имён могла оказаться неоднозначной в ImportIndex
                return set()
        return targets

    def _follow_reexport(self, index: ImportIndex, init_path: str, name: str) -> tuple[str, str] | None:
        """Реэкспорт `name` фасадом `init_path` -> `(файл определения, name)` или None, если адреса нет.

        Звено — один `__init__.py`. Ищется открытая привязка импорта, в том числе с псевдонимом или из
        статически видимого `return` в `__getattr__`. Определение — имя верхнего уровня цели.
        None: записи нет; цели записей различны; цель — не `__init__.py` и имя не определяет; звено сверх
        `_REEXPORT_HOPS` (так же кончается цикл фасадов). Ответ запоминается по `(init_path, name)`."""
        if not _is_init(init_path):
            return None
        key = (init_path, name)
        if key in self._reexports:
            return self._reexports[key]
        found: _Sym | None = None
        path = init_path
        for _ in range(_REEXPORT_HOPS):  # цикл фасадов обрывает тот же предел
            if not _is_init(path):
                break  # тупик: не фасад и имя не определяет
            targets = self._reexport_targets(index, path, name)
            if len(targets) != 1:
                break  # записи нет или цели различны
            path, name = next(iter(targets))
            if self._top(path, name):
                found = (path, name)
                break
        self._reexports[key] = found
        return found

    def _from_definitions(self, index: ImportIndex, from_targets: dict[str, list[str]]) -> dict[str, _Sym | None]:
        """Имя from-импорта файла -> определение `(путь, имя)` после реэкспорта `__init__.py`.

        None — голый вызов имени не относится никому и считается в `call_sites_unresolved`: различных определений
        >= 2 (двусмысленность) или фасад `__init__.py` адреса не дал. Имени нет в ответе — ни одна цель имя не
        определяет и не фасад: вызов не считается нигде (как до Task 4.5a)."""
        out: dict[str, _Sym | None] = {}
        for name, targets in from_targets.items():
            found: list[_Sym] = []
            lost = False
            for target in targets:
                if self._top(target, name):
                    sym: _Sym | None = (target, name)
                elif _is_init(target):
                    sym = self._follow_reexport(index, target, name)
                    lost = lost or sym is None
                else:
                    sym = None
                if sym is not None and sym not in found:
                    found.append(sym)
            if len(found) == 1:
                out[name] = found[0]
            elif found or lost:
                out[name] = None
        return out

    def _params_of(self, d: DefFact) -> frozenset[str] | None:
        """Имена всех параметров `def` по `DefFact.signature`; None — сигнатура не разбирается. Разбор — раз на
        сигнатуру."""
        sig = d.signature
        if sig not in self._params:
            names: frozenset[str] | None = None
            try:
                node = ast.parse(f"def _({sig.split(' -> ')[0]}): pass").body[0]
            except (SyntaxError, ValueError):  # ValueError: нулевой байт в тексте
                node = None
            if isinstance(node, ast.FunctionDef):
                a = node.args
                every = [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg]
                names = frozenset(x.arg for x in every if x is not None)
            self._params[sig] = names
        return self._params[sig]

    def _local_names(self, path: str, enclosing: str) -> frozenset[str] | None:
        """Локальные имена в `enclosing`: параметры `def` цепочки охватывающих и имена `def`/`class`, вложенных в
        функцию или метод цепочки (метод охватывающего класса — нет). None — у `def` цепочки сигнатура не
        разобрана: локальным считается любое имя. Ответ запоминается по `(path, enclosing)`."""
        key = (path, enclosing)
        if key in self._locals:
            return self._locals[key]
        table = self._defs.get(path, {})
        kids = self._children.get(path)
        if kids is None:
            kids = defaultdict(set)
            for q in table:
                parent, _, leaf = q.rpartition(".")
                if parent:
                    kids[parent].add(leaf)
            self._children[path] = kids
        names: set[str] | None = set()
        parts = enclosing.split(".")
        for i in range(len(parts), 0, -1):
            q = ".".join(parts[:i])
            d = table.get(q)
            if d is None or d.kind == "class":
                continue
            params = self._params_of(d)
            if params is None:
                names = None
                break
            names |= params
            names |= kids.get(q, set())
        self._locals[key] = None if names is None else frozenset(names)
        return self._locals[key]

    def _shadowed(self, path: str, enclosing: str, name: str) -> bool:
        """`name` внутри `enclosing` — локальное имя (`_local_names`). Без анализа потока: порядок объявления и
        ветки `if` не учитываются."""
        local = self._local_names(path, enclosing)
        return local is None or name in local

    def _top(self, path: str, name: str) -> bool:
        d = self._defs.get(path, {}).get(name)
        return d is not None and d.kind != "method"

    def _top_class(self, path: str, name: str) -> bool:
        d = self._defs.get(path, {}).get(name)
        return d is not None and d.kind == "class"

    def _class_of(self, path: str, enclosing: str) -> str | None:
        parts = enclosing.split(".")
        table = self._defs.get(path, {})
        for i in range(len(parts), 0, -1):
            d = table.get(".".join(parts[:i]))
            if d is not None and d.kind == "class":
                return d.qualname
        return None

    def _index_calls(
        self, path: str, facts: FileFacts, from_defs: dict[str, _Sym | None], modules: dict[str, tuple[str, int]]
    ) -> None:
        seen_module_use: set[tuple[str, str, int]] = set()
        for call in facts.calls:
            target: _Sym | None = None
            if call.receiver is None:
                if self._top(path, call.name):
                    target = (path, call.name)
                elif call.name in from_defs:
                    target = from_defs[call.name]  # None: двусмысленно или фасад без адреса -> unresolved
                else:
                    continue  # голое имя без определения и from-импорта: не видно, не считается
                if target is not None and self._shadowed(path, call.enclosing, call.name):
                    target = None  # параметр или вложенный def/class: вызов локального имени
            elif call.receiver == "self":
                cls = self._class_of(path, call.enclosing)
                if cls is not None and f"{cls}.{call.name}" in self._defs[path]:
                    target = (path, f"{cls}.{call.name}")
            elif call.receiver in modules:
                where, line = modules[call.receiver]
                if self._top(where, call.name) and not self._shadowed(
                    path, call.enclosing, call.receiver.split(".", 1)[0]
                ):
                    target = (where, call.name)
                    if where != path and (where, call.name, line) not in seen_module_use:
                        seen_module_use.add((where, call.name, line))
                        self._used_by[target].append((path, line, _entry(path, line, "import", "<module>")))
            if target is None:
                self._unresolved[call.name] += 1
                # голый затенённый вызов (4.5a, receiver None) и `self.m()` — не сюда; только prod
                if call.receiver is not None and call.receiver != "self" and _scope(path) == "prod":
                    self._by_name[call.name].append((path, call.line, call.enclosing))
                continue
            entry = _entry(path, call.line, "name-call", call.enclosing)
            entry["same_file"] = target[0] == path
            self._calls[target].append((path, call.line, entry))

    def _resolve_base(
        self,
        index: ImportIndex,
        path: str,
        base: str,
        from_names: dict[str, tuple[str, int]],
        modules: dict[str, tuple[str, int]],
    ) -> tuple[str, str, str] | None:
        """Основа `base` класса из файла `path` -> `(файл основы, имя в нём, how)` или None, если адрес не разрешён.

        `Base[T]` берётся по имени до `[`; `m.Base` — по импорту модуля `m`; голое имя — по from-импорту либо как класс
        своего файла (`how: "same-file"`, импорта нет). Имя должно быть объявлено в файле основы; импорт из
        `__init__.py`, где имени нет, идёт по реэкспорту (`_follow_reexport`) — файл основы тогда файл определения."""
        core = base.split("[", 1)[0].strip()
        head, _, leaf = core.rpartition(".")
        hit = modules.get(head) if head else from_names.get(leaf)
        if hit is not None and hit[0] != path:
            target, how = hit[0], "import"
        elif not head and self._top_class(path, leaf):
            target, how = path, "same-file"  # основа из своего файла: импорта нет
        else:
            return None
        if self._defs.get(target, {}).get(leaf) is None:
            followed = self._follow_reexport(index, target, leaf) if how == "import" else None
            if followed is None:
                return None
            target, leaf = followed
        return target, leaf, how

    def _index_subclasses(
        self,
        index: ImportIndex,
        path: str,
        facts: FileFacts,
        from_names: dict[str, tuple[str, int]],
        modules: dict[str, tuple[str, int]],
    ) -> None:
        for d in self._defs[path].values():
            if d.kind != "class":
                continue
            bases: list[dict] = []
            for base in d.bases:
                resolved = self._resolve_base(index, path, base, from_names, modules)
                entry = {"name": base, "where": None, "how": None, "scope": None}  # None: адрес не разрешён
                if resolved is not None:
                    target, leaf, how = resolved
                    self._subclasses[(target, leaf)].append((path, d.line, _entry(path, d.line, how, d.qualname)))
                    base_def = self._defs[target][leaf]
                    if base_def.kind == "class":  # `where` — строка `class` основы; функция-«основа» адреса не даёт
                        entry.update(where=f"{target}:{base_def.line}", how=how, scope=_scope(target))
                bases.append(entry)
            self._bases[(path, d.qualname)] = bases

    def _index_tests(self, path: str, facts: FileFacts) -> None:
        if not facts.test_defs:
            return
        lines = dict(facts.test_defs)
        by_name: dict[str, list[tuple[str, int]]] = defaultdict(list)
        named: set[tuple[str, str]] = set()
        for call in facts.calls:
            parts = call.enclosing.split(".")
            for i in range(len(parts), 0, -1):  # тест — объемлющая функция или её предок (вложенный def в тесте)
                owner = ".".join(parts[:i])
                if owner in lines:
                    if (owner, call.name) not in named:
                        named.add((owner, call.name))
                        by_name[call.name].append((owner, lines[owner]))
                    break
        self._tests_by_name[path] = dict(by_name)

    # ------------------------------------------------------------------ запрос

    def trace_edges(self, index: ImportIndex, *, sources: set[str] | None = None) -> Iterable[dict]:
        """Перебирает связи из Links и факты об импортах модулей, выделяя пробелы.

        Выбранные рёбра проверяет `filter_trace_calls` по исходникам того же снимка.
        """
        duplicate: set[_Sym] = set()
        for path, facts in self._facts.items():
            seen = set()
            for definition in facts.defs:
                if definition.qualname in seen:
                    duplicate.add((path, definition.qualname))
                seen.add(definition.qualname)

        calls_by_path: dict[str, set[_TraceCall]] = defaultdict(set)
        for symbol, sites in self._calls.items():
            for path, line, site in sites:
                if sources is None or path in sources:
                    calls_by_path[path].add((line, site["enclosing"], symbol))

        facade_chains: dict[_Sym, tuple[_FacadeHop, ...]] = {}
        for path, facts in self._facts.items():
            if sources is not None and path not in sources:
                continue
            bindings: dict[str, list[_TraceImport]] = defaultdict(list)
            yield from self._trace_imports(index, path, facts, bindings, duplicate, facade_chains)
            sites = calls_by_path.pop(path, set())
            seen_calls = set()
            for call in facts.calls:
                if call in seen_calls:
                    continue
                seen_calls.add(call)
                edge = self._trace_call(path, call, sites, bindings, duplicate)
                if edge is not None:
                    yield edge

    def _trace_imports(
        self,
        index: ImportIndex,
        path: str,
        facts: FileFacts,
        bindings: dict[str, list[_TraceImport]],
        duplicate: set[_Sym],
        facade_chains: dict[_Sym, tuple[_FacadeHop, ...]],
    ) -> Iterable[dict]:
        seen: set[tuple[str, int, str, str | None, str]] = set()
        for rec in facts.imports:
            resolved = index.resolve(path, rec)
            base = index.import_base(path, rec)
            names = rec.names if rec.is_from else (rec.module or "",)
            local = dict(zip(names, rec.bound or names, strict=True))
            targets = {name: target for target, found in resolved.targets for name in (found if rec.is_from else names)}
            for name in names:
                target = targets.get(name)
                module = (rec.module or "") if not rec.is_from else local[name]
                bound = module.split(".", 1)[0]
                symbol = None
                submodule = target is not None and base is not None and index.module_name(target) == f"{base}.{name}"
                symbol_import = target is not None and rec.is_from and name != "*" and not submodule
                facades: tuple[_FacadeHop, ...] = ()
                package = None
                if symbol_import:
                    origin = (target, name)
                    symbol = origin if self._top(*origin) else self._reexports.get(origin)
                    # Отдельные записи импорта символа и реэкспорта уже есть в Links.
                    if symbol not in self._used_by and symbol not in self._facade_sites:
                        symbol = None
                    if symbol is not None and symbol != origin:
                        facades = self._trace_facades(index, origin, symbol, facade_chains)
                        if not facades:
                            symbol = None
                elif name != "*" and target is not None:
                    symbol = (target, "<module>")
                    if submodule:
                        parent = index.resolve(path, replace(rec, is_from=False)).targets
                        if len(parent) == 1 and _is_init(parent[0][0]):
                            package = (parent[0][0], name, base)
                proof = _TraceImport(rec, target, symbol, facades, package)
                bindings[bound].append(proof)
                if target is None:
                    if resolved.status != "external":
                        reason = "unresolved_import" if resolved.status == "unresolved" else "ambiguous_import"
                        yield _trace_gap(path, rec.line, "<module>", name, reason, "import")
                    continue
                kind = "import"
                if symbol_import:
                    if symbol is None or symbol in duplicate:
                        if symbol in duplicate:
                            reason = "ambiguous_definition"
                        else:
                            reason = "unresolved_reexport" if _is_init(target) else "unresolved_binding"
                        gap = _trace_gap(path, rec.line, "<module>", name, reason, "import")
                        if symbol in duplicate:
                            gap["candidate"] = _trace_id(*symbol)
                        yield gap
                        continue
                    if any(
                        source == path and line == rec.line for source, line, _ in self._facade_sites.get(symbol, ())
                    ):
                        kind = "reexport"
                    target_id = _trace_id(*symbol)
                else:
                    target_id = target
                key = (kind, rec.line, target_id, facades[0][0] if facades else None, rec.kind)
                if key in seen or target == path:
                    continue
                seen.add(key)
                edge = {
                    "kind": kind,
                    "source": path,
                    "target": target_id,
                    "site": {"path": path, "line": rec.line},
                    "import_kind": rec.kind,
                    "name": name,
                }
                if rec.guarded:
                    edge["guarded"] = True
                _trace_import_provenance(edge, proof)
                if kind == "reexport":
                    exports = [exported for source, exported in _exports(rec) if source == name]
                    checks = [
                        chain[0]
                        for exported in exports
                        if (chain := self._trace_facades(index, (path, exported), symbol, facade_chains))
                    ]
                    edge["_reexport_bindings"] = checks
                    edge["exported_as"] = exports
                yield edge

    def _trace_facades(
        self, index: ImportIndex, origin: _Sym, target: _Sym, cache: dict[_Sym, tuple[_FacadeHop, ...]]
    ) -> tuple[_FacadeHop, ...]:
        if origin in cache:
            return cache[origin]
        hops: list[_FacadeHop] = []
        current = origin
        for _ in range(_REEXPORT_HOPS):
            path, exported = current
            if not _is_init(path):
                break
            bindings: list[_FacadeBinding] = []
            choices = self._reexport_targets(index, path, exported, bindings)
            if len(choices) != 1 or not bindings:
                break
            hops.append((path, exported, tuple(bindings)))
            current = next(iter(choices))
            if current == target:
                cache[origin] = tuple(hops)
                return cache[origin]
            if self._top(*current):
                break
        cache[origin] = ()
        return ()

    def _trace_call(
        self,
        path: str,
        call: CallFact,
        known: set[_TraceCall],
        bindings: dict[str, list[_TraceImport]],
        duplicate: set[_Sym],
    ) -> dict | None:
        owner, name, receiver = call.enclosing, call.name, call.receiver
        root = name if receiver is None else receiver.split(".", 1)[0]
        imports = bindings.get(root, ())
        target: _Sym | None = None
        proof: _TraceImport | None = None
        candidates: set[_Sym] = set()
        reason = "unknown_receiver" if receiver is not None else "unresolved_binding"
        if receiver == "self":
            cls = self._class_of(path, owner)
            if cls:
                target = (path, f"{cls}.{name}")
        elif receiver is None and self._top(path, name):
            target = (path, name)
            if imports or "*" in bindings:
                candidates.add(target)
                candidates.update(entry.symbol for entry in imports if entry.symbol and entry.symbol[1] != "<module>")
                reason, target = "ambiguous_binding", None
        elif imports:
            # Привязка проверяется целиком, включая альтернативы, которые старый индекс не видел.
            eligible = [
                entry
                for entry in imports
                if receiver is None or entry.record.is_from or entry.record.module == receiver
            ]
            choices = {(entry.origin, entry.symbol) for entry in eligible}
            if len(choices) > 1 or "*" in bindings or (receiver is not None and self._top(path, root)):
                reason = "ambiguous_binding"
                for _, symbol in choices:
                    if symbol is not None:
                        candidate = (symbol[0], name) if receiver is not None and symbol[1] == "<module>" else symbol
                        if candidate[1] in self._defs.get(candidate[0], {}):
                            candidates.add(candidate)
            elif choices:
                where, symbol = next(iter(choices))
                if symbol is not None:
                    if receiver is None and symbol[1] != "<module>":
                        target = symbol
                    elif receiver is not None and symbol[1] == "<module>":
                        target = (symbol[0], name)
                    if target is not None:
                        proof = next(entry for entry in eligible if (entry.origin, entry.symbol) == (where, symbol))
                elif where is not None and _is_init(where):
                    reason = "unresolved_reexport"
        elif receiver is None:
            if "*" in bindings:
                reason = "wildcard_binding"
            elif root in vars(builtins) and not self._shadowed(path, owner, root):
                return None

        if target is not None:
            candidate = target
            owner_parts = owner.split(".")
            if target in duplicate or any(
                (path, ".".join(owner_parts[:i])) in duplicate for i in range(1, len(owner_parts) + 1)
            ):
                reason, target = "ambiguous_definition", None
            elif receiver != "self" and (
                self._shadowed(path, owner, root)
                or (
                    (d := self._defs[path].get(owner)) is not None
                    and d.kind == "class"
                    and f"{owner}.{root}" in self._defs[path]
                )
            ):
                reason, target = "shadowed_binding", None
            elif proof is not None and proof.record.kind == "tc":
                reason, target = "type_checking_import", None
            elif (call.line, owner, target) not in known:
                reason, target = "unresolved_call", None
        else:
            candidate = None
        if target is None:
            gap = _trace_gap(path, call.line, owner, name, reason, "call")
            if candidate is not None and candidate[1] in self._defs.get(candidate[0], {}):
                gap["candidate"] = _trace_id(*candidate)
            if candidates:
                gap["candidates"] = sorted(_trace_id(*symbol) for symbol in candidates)
            return gap
        edge = {
            "kind": "call",
            "source": _trace_id(path, owner),
            "target": _trace_id(*target),
            "site": {"path": path, "line": call.line},
            "name": name,
        }
        if receiver is not None:
            edge["receiver"] = receiver
        if proof is not None:
            rec = proof.record
            edge["import_kind"] = rec.kind
            edge["import_line"] = rec.line
            edge["import_syntax"] = (rec.level, rec.module, root if rec.is_from else None)
            if rec.guarded:
                edge["guarded"] = True
            _trace_import_provenance(edge, proof)
        return edge

    def _structural(self, sym: _Sym) -> dict | None:
        required = [n for n in self._methods_of.get(sym, []) if not n.startswith("_")]
        if len(required) < 2:
            return None
        name = sym[1].rsplit(".", 1)[-1]
        found = set.intersection(*(self._classes_with.get(n, set()) for n in required))
        twins = []
        for path, qualname in found:
            if (path, qualname) == sym or qualname.rsplit(".", 1)[-1].startswith("_"):
                continue
            if any(_base_leaf(b) == name for b in self._defs[path][qualname].bases):
                continue  # наследник основы — не двойник
            twins.append(f"{path}::{qualname}")
        return {"required": required, "twins": sorted(twins)}

    def _by_name_of(self, path: str, name: str) -> dict:
        """`call_sites_by_name` метода `path::...name`: `count` — все записи `_by_name[name]`; `items` — записи формы
        `call_sites` с `how: "by-name"` при `count <= BY_NAME_MAX`, иначе None (имя частое, адреса не отдаются)."""
        found = self._by_name.get(name, [])
        if len(found) > BY_NAME_MAX:
            return {"count": len(found), "items": None}
        items = []
        for where, line, enclosing in found:
            entry = _entry(where, line, "by-name", enclosing)
            entry["same_file"] = where == path
            items.append((where, line, entry))
        return {"count": len(found), "items": _sorted(items)}

    def imports_of(self, path: str, name: str) -> list[dict]:
        """Записи `used_by` для любого имени файла `path`, не только из `defs` (Task 4.6a: константы, алиасы).

        Pre: `path` — путь файла, `name` — имя, импортированное оператором `from m import name`.
        Post: записи `{where, how: "import", scope, enclosing: "<module>"}` в порядке `(path, line)`.
            Для определений возможны `via` и `import_kind`. Пустой результат — импортов нет."""
        places = {(path, line): entry for path, line, entry in self._used_by.get((path, name), [])}
        return [dict(entry) for _, entry in sorted(places.items())]

    def of(self, ident: str) -> dict | None:
        """Связи символа `"путь::qualname"` (разделы — в докстринге модуля).

        Pre: `ident` — строка вида `путь::qualname`.
        Post: символ найден в `defs` файла -> словарь разделов; не найден, или `ident` неверной формы -> None.
        Не бросает.
        """
        if not isinstance(ident, str):
            return None
        path, sep, qualname = ident.partition("::")
        d = self._defs.get(path, {}).get(qualname) if sep and qualname else None
        if d is None:
            return None
        sym = (path, qualname)
        name = qualname.rsplit(".", 1)[-1]
        tests = []
        for importer in self._importers.get(path, ()):
            for owner, line in self._tests_by_name.get(importer, {}).get(name, ()):
                entry = {"where": f"{importer}:{line}", "how": "test-body", "scope": "test", "enclosing": owner}
                tests.append((importer, line, entry))
        result: dict = {
            "used_by": self.imports_of(*sym),
            "call_sites": _sorted(self._calls.get(sym, [])),
            "call_sites_unresolved": self._unresolved.get(name, 0),
            "subclasses": _sorted(self._subclasses.get(sym, [])),
            "tests": _sorted(tests),
        }
        if facades := self._facade_sites.get(sym):
            result["reexports"] = _sorted(facades)
        result["bases"] = [dict(b) for b in self._bases[sym]] if d.kind == "class" else None
        if d.kind == "method":  # у класса и функции ключа нет: ответ `of` для них прежний (4.5b п. 5)
            result["call_sites_by_name"] = self._by_name_of(path, name)
        if d.kind == "class":
            result["structural"] = self._structural(sym)
            if result["structural"] is None:
                result["note"] = TOO_GENERIC
        return result


def build_links(facts: dict[str, FileFacts], *, index: ImportIndex | None = None) -> Links:
    """Строит индекс связей по фактам файлов (`scan(...).facts`); без кэша, без чтения диска.

    Pre: `facts` — `{путь: FileFacts}`; пустой словарь допустим.
    Post: возвращает `Links`; на любых входных фактах не бросает.
    """
    return Links(facts, index=index)


class _TraceScopes(ast.NodeVisitor):
    """Лексические привязки для файлов уже выбранного шага."""

    def __init__(self) -> None:
        self.owner = "<module>"
        self.bindings: dict[str, dict[str, list[tuple[str, int]]]] = defaultdict(lambda: defaultdict(list))
        self.imports: dict[tuple[str, str, int], set[_ImportSyntax]] = defaultdict(set)
        self.classes: set[str] = set()
        self.methods: dict[str, tuple[str | None, frozenset[str]]] = {}
        self.type_only = False
        self.type_only_definitions: set[str] = set()
        self.computed: set[int] = set()
        self.active_declarations: dict[str, set[str]] = defaultdict(set)
        self.instance_writes: set[str] = set()
        self.attribute_writes: set[str] = set()

    def _bind(self, name: str, kind: str, line: int) -> None:
        self.bindings[self.owner][name].append((kind, line))

    def _body(self, name: str, body: list[ast.stmt]) -> None:
        outer = self.owner
        self.owner = name
        for item in body:
            self.visit(item)
        self.owner = outer

    def _qualname(self, name: str) -> str:
        return name if self.owner == "<module>" else f"{self.owner}.{name}"

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._bind(node.name, "def", node.lineno)
        name = self._qualname(node.name)
        if self.type_only:
            self.type_only_definitions.add(name)
        self.classes.add(name)
        for header in (*node.decorator_list, *node.bases, *node.keywords):
            self.visit(header)
        self._body(name, node.body)

    def visit_FunctionDef(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self._bind(node.name, "def", node.lineno)
        name = self._qualname(node.name)
        if self.type_only:
            self.type_only_definitions.add(name)
        args = node.args
        if self.owner in self.classes:
            first = (args.posonlyargs or args.args or [None])[0]
            decorators = frozenset(ast.unparse(d).rsplit(".", 1)[-1] for d in node.decorator_list)
            self.methods[name] = (first.arg if first is not None else None, decorators)
        for header in (*node.decorator_list, node.args, node.returns):
            if header is not None:
                self.visit(header)
        for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
            if arg is not None:
                self.bindings[name][arg.arg].append(("param", arg.lineno))
        self._body(name, node.body)

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_If(self, node: ast.If) -> None:
        self.visit(node.test)
        outer = self.type_only
        self.type_only = outer or is_type_checking(node.test)
        for stmt in node.body:
            self.visit(stmt)
        self.type_only = outer
        for stmt in node.orelse:
            self.visit(stmt)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            name = alias.asname or alias.name.split(".", 1)[0]
            self._bind(name, "import", node.lineno)
            self.imports[self.owner, name, node.lineno].add((0, alias.name, None))

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            name = alias.asname or alias.name
            self._bind(name, "import", node.lineno)
            self.imports[self.owner, name, node.lineno].add((node.level, node.module, alias.name))

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self._bind(node.id, "write", node.lineno)

    def visit_Attribute(self, node: ast.Attribute) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.attribute_writes.add(ast.unparse(node))
            if isinstance(node.value, ast.Name) and node.value.id == "self":
                parts = self.owner.split(".")
                for i in range(len(parts) - 1, 0, -1):
                    cls = ".".join(parts[:i])
                    if cls in self.classes:
                        self.instance_writes.add(f"{cls}.{node.attr}")
                        break
        self.generic_visit(node)

    def visit_Global(self, node: ast.Global) -> None:
        self.active_declarations[self.owner].update(node.names)

    visit_Nonlocal = visit_Global

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name is not None:
            self._bind(node.name, "write", node.lineno)
        self.generic_visit(node)

    def _match(self, node: ast.MatchAs | ast.MatchStar | ast.MatchMapping) -> None:
        name = node.rest if isinstance(node, ast.MatchMapping) else node.name
        if name is not None:
            self._bind(name, "write", node.lineno)
        self.generic_visit(node)

    visit_MatchAs = _match
    visit_MatchStar = _match
    visit_MatchMapping = _match

    def _computed(self, node: ast.AST) -> None:
        for part in ast.walk(node):
            if isinstance(part, ast.Call):
                self.computed.add(part.lineno)
            elif isinstance(part, ast.NamedExpr):
                self.visit(part.target)

    visit_ListComp = _computed
    visit_SetComp = _computed
    visit_DictComp = _computed
    visit_GeneratorExp = _computed
    visit_Lambda = _computed

    def _lexical(self, owner: str) -> Iterable[str]:
        if owner != "<module>":
            yield owner
            parent = owner.rpartition(".")[0]
            while parent:
                if parent not in self.classes:
                    yield parent
                parent = parent.rpartition(".")[0]
        yield "<module>"

    def definition_is_unique(self, qualname: str) -> bool:
        parts = qualname.split(".")
        for i, leaf in enumerate(parts):
            owner = ".".join(parts[:i]) or "<module>"
            records = self.bindings.get(owner, {}).get(leaf, ())
            if (
                len(records) != 1
                or records[0][0] != "def"
                or self.bindings.get(owner, {}).get("*")
                or ".".join(parts[: i + 1]) in self.attribute_writes
            ):
                return False
        return not self._declaration_writes(parts[0])

    def _declaration_writes(self, name: str) -> bool:
        return any(
            name in names and bool(self.bindings.get(owner, {}).get(name))
            for owner, names in self.active_declarations.items()
        )

    def check_reexport(self, name: str, candidates: tuple[_FacadeBinding, ...], *, runtime: bool) -> str | None:
        module = self.bindings.get("<module>", {})
        if module.get("*") or self._declaration_writes(name):
            return "shadowed_reexport"
        if records := module.get(name):
            if len(records) != 1 or records[0][0] != "import":
                return "shadowed_reexport"
            kinds = {
                kind
                for kind, syntax, line, local in candidates
                if local == name and records[0][1] == line and syntax in self.imports.get(("<module>", local, line), ())
            }
        elif self.definition_is_unique("__getattr__"):
            getter = self.bindings.get("__getattr__", {})
            kinds = set()
            for kind, syntax, line, local in candidates:
                if syntax in self.imports.get(("__getattr__", local, line), ()):
                    if getter.get(local) != [("import", line)] or local in self.active_declarations.get(
                        "__getattr__", ()
                    ):
                        return "shadowed_reexport"
                    kinds.add(kind)
        else:
            kinds = set()
        if not kinds:
            return "shadowed_reexport"
        return "type_checking_import" if runtime and kinds == {"tc"} else None

    def check_submodule(self, name: str, package: str) -> str | None:
        module = self.bindings.get("<module>", {})
        if module.get("*") or self._declaration_writes(name):
            return "shadowed_submodule"
        records = module.get(name)
        if not records:
            return "shadowed_submodule" if module.get("__getattr__") else None
        if len(records) != 1 or records[0][0] != "import":
            return "shadowed_submodule"
        expected = {(1, None, name), (0, package, name), (0, f"{package}.{name}", None)}
        actual = self.imports.get(("<module>", name, records[0][1]), set())
        return None if actual & expected else "shadowed_submodule"

    def check_call(self, edge: dict, owner: str, target: str) -> str | None:
        line = edge["site"]["line"]
        if line in self.computed:
            return "computed_scope"
        receiver = edge.get("receiver")
        if receiver == "self":
            method = self.methods.get(owner)
            if method is None or target in self.instance_writes:
                return "unknown_receiver"
            first, decorators = method
            target_method = self.methods.get(target)
            if (
                first != "self"
                or decorators & {"staticmethod", "classmethod"}
                or len(self.bindings[owner]["self"]) != 1
                or target_method is None
                or "property" in target_method[1]
            ):
                return "unknown_receiver"
            return None

        name = edge["name"]
        binding = name if receiver is None else receiver.split(".", 1)[0]
        if receiver is not None:
            parts = (*receiver.split("."), name)
            if any(".".join(parts[:i]) in self.attribute_writes for i in range(2, len(parts) + 1)):
                return "shadowed_binding"
        line_of_import = edge.get("import_line")
        for lexical in self._lexical(owner):
            records = self.bindings.get(lexical, {})
            if (
                records.get("*")
                or binding in self.active_declarations.get(lexical, ())
                or (lexical == "<module>" and self._declaration_writes(binding))
            ):
                return "shadowed_binding"
            versions = records.get(binding, ())
            if versions:
                if (
                    len(versions) != 1
                    or (
                        line_of_import is not None
                        and (
                            versions[0] != ("import", line_of_import)
                            or tuple(edge["import_syntax"])
                            not in self.imports.get((lexical, binding, line_of_import), ())
                        )
                    )
                    or (line_of_import is None and (lexical != "<module>" or versions[0][0] != "def"))
                    or ((lexical == owner or owner in self.classes) and versions[0][1] > line)
                ):
                    return "shadowed_binding"
                return None
        return "unresolved_binding"


def filter_trace_calls(
    edges: list[dict], tree: Tree, *, cache: dict[tuple[Tree, str], _TraceScopes | None] | None = None
) -> list[dict]:
    """Проверяет лексические привязки выбранных рёбер по блобам того же снимка."""
    cache = {} if cache is None else cache
    paths = set()
    for edge in edges:
        if edge["kind"] not in {"call", "import", "reexport"}:
            continue
        target_path, marker, _ = edge.get("target", "").partition("::")
        if marker:
            paths.add(target_path)
        if edge["kind"] == "call":
            paths.add(edge["site"]["path"])
        if edge["kind"] == "reexport":
            paths.add(edge["source"])
        paths.update(path for path, _, _ in edge.get("_via_bindings", ()))
        if package := edge.get("_package_binding"):
            paths.add(package[0])
    missing = {path for path in paths if (tree, path) not in cache}
    if missing:
        blobs = tree.read_many(sorted(missing))
        for path in missing:
            raw = blobs.get(path)
            cache[tree, path] = None
            if raw is not None:
                try:
                    parsed = ast.parse(raw.decode("utf-8"))
                except (SyntaxError, ValueError):
                    continue
                scopes = _TraceScopes()
                scopes.visit(parsed)
                cache[tree, path] = scopes

    checked = []
    for edge in edges:
        if edge["kind"] not in {"call", "import", "reexport"}:
            checked.append(edge)
            continue
        target = edge.get("target", "")
        target_path, _, target_name = target.partition("::")
        source_path, _, owner = edge["source"].partition("::")
        reason = None
        if target_name:
            target_scopes = cache[tree, target_path]
            if target_scopes is None:
                reason = "source_unavailable"
            elif not target_scopes.definition_is_unique(target_name):
                reason = "shadowed_definition"
            elif target_name in target_scopes.type_only_definitions and (
                edge["kind"] == "call" or edge.get("import_kind") != "tc"
            ):
                reason = "type_checking_definition"
        if reason is None:
            for path, exported, bindings in edge.get("_via_bindings", ()):
                facade = cache[tree, path]
                reason = (
                    "source_unavailable" if facade is None else facade.check_reexport(exported, bindings, runtime=True)
                )
                if reason is not None:
                    break
        if reason is None and (package := edge.get("_package_binding")):
            path, name, module = package
            scopes = cache[tree, path]
            reason = "source_unavailable" if scopes is None else scopes.check_submodule(name, module)
        if reason is None and edge["kind"] == "reexport":
            own_bindings = edge.get("_reexport_bindings", ())
            if not own_bindings:
                reason = "unresolved_reexport"
            for path, exported, bindings in own_bindings:
                facade = cache[tree, path]
                reason = (
                    "source_unavailable" if facade is None else facade.check_reexport(exported, bindings, runtime=False)
                )
                if reason is not None:
                    break
        if reason is None and edge["kind"] == "call":
            scopes = cache[tree, source_path]
            reason = (
                "source_unavailable" if scopes is None else scopes.check_call(edge, owner or "<module>", target_name)
            )
        if reason is None:
            checked.append(edge)
        else:
            gap = _trace_gap(source_path, edge["site"]["line"], owner or "<module>", edge["name"], reason, edge["kind"])
            gap["candidate"] = target
            for field in ("via", "via_chain"):
                if field in edge:
                    gap[field] = edge[field]
            if package := edge.get("_package_binding"):
                gap["package_init"] = package[0]
            checked.append(gap)
    return checked
