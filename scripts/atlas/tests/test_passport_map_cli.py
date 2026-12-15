"""Слепые приёмочные тесты CLI `atlas map <юнит|файл>` (Task 4.2b-2, stage 2, RED до кода): RED 5.

Purpose: разбор цели (id юнита -> `unit`, путь `.py` -> `file`, каталог и неизвестное значение -> `not found`, код 2,
    значение входа в stderr не печатается), `--format` по умолчанию `passport`, `--budget` по умолчанию 60, `--all` из
    списка `MAP_SHOW_ALL`, одна цель, `ref` не принимает `map`-имена среза и юниты. Контракт — файлы
    `plans/2026-11-06_atlas-passport/tasks/4.2b-2.md` и `map-form.md`, докстринги `scripts/atlas/passport.py`;
    флаг `map`
    парсер знает (заглушка INTERFACE), красные идут от заглушки.
Public API: тесты test_*; публичных имён нет.
Stability: lite

Фикстура — репозиторий юнита `u` из `test_passport_map.py` (`_seed`, `_full_text`). Вызовы `main` — через фикстуру
`atlas` из conftest (daemon-поток с дедлайном). Ожидаемые значения — литералы.
"""

from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from scripts.atlas import store
from scripts.atlas.passport import inspect_target, render_text
from scripts.atlas.tests.conftest import GitRepo
from scripts.atlas.tests.test_passport_map import _full_text, _lines, _seed
from scripts.atlas.tree import AtlasError

__all__: list[str] = []


def test_import_root_for_symbol_and_map_uses_git_paths(repo: GitRepo, atlas: Any) -> None:
    target = "src/specs/application/workspace_service.py"
    caller = "src/specs/gui/app.py"
    repo.write(target, "class LocalFolderBackend: pass\n")
    repo.write(caller, "\n" * 107 + "from specs.application.workspace_service import LocalFolderBackend\n")
    relative = "src/specs/gui/relative.py"
    repo.write(relative, "from ..application.workspace_service import LocalFolderBackend\n")
    repo.write("tests/consumer.py", "from specs.application.workspace_service import LocalFolderBackend\n")
    repo.commit("src-layout fixture")

    ref = ("ref", f"{target}::LocalFolderBackend", "--format", "json")
    before = atlas(repo, *ref)
    assert before.code == 0, before.err
    assert [entry["where"] for entry in json.loads(before.out)[0]["links"]["used_by"]] == [f"{relative}:1"]

    profiled = atlas(repo, *ref, "--import-root", "src")
    assert profiled.code == 0, profiled.err
    [symbol] = json.loads(profiled.out)
    assert symbol["path"] == target
    assert [entry["where"] for entry in symbol["links"]["used_by"]] == [
        f"{caller}:108",
        f"{relative}:1",
        "tests/consumer.py:1",
    ]

    result = atlas(repo, "map", target, "--format", "json", "--import-root", "src")
    assert result.code == 0, result.err
    [file] = json.loads(result.out)
    assert file["path"] == target
    assert [entry["where"] for entry in file["links"]["used_by"]] == [f"{caller}:108"]
    assert atlas(repo, *ref).out == before.out


def test_ref_separates_facades_consumers_and_calls_on_cold_and_warm_cache(repo: GitRepo, atlas: Any) -> None:
    from scripts.atlas.passport import render_text

    repo.write("pkg/__init__.py", "from .inner import Public as Item\n")
    repo.write("pkg/inner/__init__.py", "from .core import Item as Public\n")
    repo.write("pkg/inner/core.py", "class Item: pass\n")
    repo.write("actual.py", "from pkg import Item\nfrom pkg import Item as Alias\n\ndef build():\n    Item()\n")
    repo.write("typed.py", "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from pkg import Item\n")
    repo.commit("facade fixture")
    ref = ("ref", "pkg/inner/core.py::Item")

    cold = atlas(repo, *ref, "--format", "json")
    assert cold.code == 0, cold.err
    [symbol] = json.loads(cold.out)
    links = symbol["links"]
    assert links["used_by_counts"] == {"files": 2, "sites": 3}
    assert [(entry["where"], entry["import_kind"], entry["via"]) for entry in links["used_by"]] == [
        ("actual.py:1", "hard", "pkg/__init__.py"),
        ("actual.py:2", "hard", "pkg/__init__.py"),
        ("typed.py:3", "tc", "pkg/__init__.py"),
    ]
    assert [entry["where"] for entry in links["reexports"]] == ["pkg/__init__.py:1", "pkg/inner/__init__.py:1"]
    assert [entry["where"] for entry in links["call_sites"]] == ["actual.py:5"]
    warm = atlas(repo, *ref, "--format", "json")
    assert warm.code == 0 and warm.out == cold.out

    result = atlas(repo, *ref, "--format", "passport", "--full")
    assert result.code == 0, result.err
    imports, _, rest = result.out.partition("  reexports: 2\n")
    facades, _, calls = rest.partition("  call_sites: 1\n")
    assert "used_by: файлов 2, мест 3" in imports
    assert "typed.py:3 (import, TYPE_CHECKING, через pkg/__init__.py)" in imports
    assert "pkg/__init__.py:1" not in imports
    assert all(path in facades for path in ("pkg/__init__.py:1", "pkg/inner/__init__.py:1"))
    assert "actual.py:5 (name-call)" in calls
    legacy = {**symbol, "links": {k: v for k, v in links.items() if k not in {"reexports", "used_by_counts"}}}
    assert "used_by: файлов 2, мест 3" in render_text(legacy, full=True)


def test_import_root_collision_is_reported_without_claiming_an_import(repo: GitRepo, atlas: Any) -> None:
    for path in ("src/demo.py", "extra/demo.py"):
        repo.write(path, "class Widget: pass\n")
    repo.write("consumer.py", "from demo import Widget\n")
    repo.commit("two import roots")
    roots = ("--import-root", "src", "--import-root", "extra")

    result = atlas(repo, "ref", "src/demo.py::Widget", "--format", "json", *roots)
    assert result.code == 0, result.err
    [symbol] = json.loads(result.out)
    assert symbol["links"]["used_by"] == []
    assert symbol["status"]["import_ambiguities"] == {"demo": ["extra/demo.py", "src/demo.py"]}

    as_text = atlas(repo, "map", "src/demo.py", *roots)
    assert as_text.code == 0, as_text.err
    assert "demo" in as_text.out and "extra/demo.py" in as_text.out
    assert atlas(repo, "map", "src/demo.py", "--import-root", "absent").code == 2
    assert atlas(repo, "ref", "src/demo.py::Widget", "--import-root", "src").code == 2


@pytest.mark.parametrize("command", ("ref", "map"))
def test_regular_package_imports_on_warm_cache(repo: GitRepo, atlas: Any, command: str) -> None:
    target = "src/pkg/mod.py"
    repo.write("src/pkg/__init__.py", "")
    repo.write("extra/pkg/__init__.py", "")
    repo.write(target, "class Widget: pass\n")
    repo.write("src/pkg/local.py", "\nfrom .mod import Widget\nWidget()\n")
    repo.write("extra/pkg/consumer.py", "from .mod import Widget\nWidget()\n")
    repo.write("absolute.py", "from pkg.mod import Widget\nWidget()\n")
    repo.commit("regular packages in two roots")

    ident = f"{target}::Widget" if command == "ref" else target
    args = (command, ident, "--format", "json")
    roots = ("--import-root", "src", "--import-root", "extra")
    multi = atlas(repo, *args, *roots)
    assert multi.code == 0, multi.err
    [record] = json.loads(multi.out)
    assert record["path"] == target
    assert [entry["where"] for entry in record["links"]["used_by"]] == ["src/pkg/local.py:2"]
    assert record["status"]["import_ambiguities"]["pkg"] == ["extra/pkg/__init__.py", "src/pkg/__init__.py"]
    if command == "ref":
        assert [entry["where"] for entry in record["links"]["call_sites"]] == ["src/pkg/local.py:3"]
    else:
        assert [entry["count"] for entry in record["links"]["used_by"]] == [1]

    as_text = atlas(repo, command, ident, "--format", "passport", *roots)
    assert as_text.code == 0, as_text.err
    assert "неоднозначные модули: pkg: extra/pkg/__init__.py, src/pkg/__init__.py" in as_text.out

    reversed_roots = atlas(repo, *args, "--import-root", "extra", "--import-root", "src")
    assert reversed_roots.code == 0, reversed_roots.err
    assert reversed_roots.out == multi.out

    single = atlas(repo, *args, "--import-root", "src")
    assert single.code == 0, single.err
    [record] = json.loads(single.out)
    assert "import_ambiguities" not in record["status"]
    if command == "ref":
        assert [entry["where"] for entry in record["links"]["used_by"]] == ["absolute.py:1", "src/pkg/local.py:2"]
    else:
        assert [(entry["where"], entry["count"]) for entry in record["links"]["used_by"]] == [("absolute.py:1", 2)]

    restored = atlas(repo, *args, *roots)
    assert restored.code == 0, restored.err
    assert restored.out == multi.out


@pytest.mark.parametrize("command", ("ref", "map"))
def test_namespace_relative_import_reports_multi_root_limit(repo: GitRepo, atlas: Any, command: str) -> None:
    target = "src/pkg/mod.py"
    repo.write(target, "class Widget: pass\n")
    repo.write("extra/pkg/consumer.py", "from .mod import Widget\n")
    repo.commit("namespace package portions in two roots")

    ident = f"{target}::Widget" if command == "ref" else target
    roots = ("--import-root", "src", "--import-root", "extra")
    result = atlas(repo, command, ident, "--format", "json", *roots)
    assert result.code == 0, result.err
    [record] = json.loads(result.out)
    assert record["links"]["used_by"] == []
    assert record["status"]["import_namespace_limits"] == ["pkg"]

    as_text = atlas(repo, command, ident, "--format", "passport", *roots)
    assert as_text.code == 0, as_text.err
    assert any("namespace" in line and "pkg" in line for line in as_text.out.splitlines())


@pytest.mark.parametrize("statement", ("from . import mod", "from pkg import mod"))
def test_namespace_without_facade_explains_unresolved_import(repo: GitRepo, atlas: Any, statement: str) -> None:
    repo.write("src/pkg/mod.py", "class Widget: pass\n")
    repo.write("src/pkg/consumer.py", statement + "\n")
    repo.write("extra/other.py", "")
    repo.commit("namespace package in just one of two roots")
    result = atlas(repo, "map", "src/pkg/mod.py", "--import-root", "src", "--import-root", "extra")
    assert result.code == 0, result.err
    assert any("namespace" in line and "__init__.py" in line and "pkg" in line for line in result.out.splitlines())


def test_router_snapshot_separates_local_method_and_line_shift(repo: GitRepo, atlas: Any) -> None:
    """6.1b: переходы по снимку сохраняют адрес даже после локальной вставки перед методом."""
    from scripts.atlas.tests.test_passport_map import _registry, _row

    path = "router/core/manager.py"
    cls = f"{path}::RouterManager"
    repo.write("modules.yaml", _registry(_row("router_module", "router/")))
    repo.write(path, "class RouterManager:\n    def receive(self): pass\n")
    sha = repo.commit("router snapshot")
    repo.write(
        path, "class RouterManager:\n    @property\n    def last_input(self): pass\n    def receive(self): pass\n"
    )

    args = ("--ref", sha, "--format", "json")
    for target in ("router_module", path):
        mapped = atlas(repo, "map", target, *args)
        assert mapped.code == 0, mapped.err
        [record] = json.loads(mapped.out)
        assert (record["id"], record["sha"], record["status"]["stale"]) == (target, sha, [path])

    result = atlas(repo, "ref", cls, f"{cls}.receive", f"{cls}.last_input", *args)
    assert result.code == 2, result.err
    symbol, method, local = json.loads(result.out)
    for obj, ident, line in ((symbol, cls, 1), (method, f"{cls}.receive", 2)):
        assert (obj["id"], obj["path"], obj["line"], obj["sha"]) == (ident, path, line, sha)
        assert obj["status"]["stale"] == [path]
    assert local == {"id": f"{cls}.last_input", "error": "not found"}


def test_inspect_target_reuses_caller_cache_and_passports(repo: GitRepo, atlas: Any) -> None:
    from scripts.atlas.tests.test_passport_map import _registry, _row

    path = "src/router/manager.py"
    repo.write("modules.yaml", _registry(_row("router_module", "src/router/")))
    repo.write(path, "class RouterManager:\n    def receive(self): pass\n")
    repo.write("src/commands.py", "from router.manager import RouterManager\n")
    sha = repo.commit("router module and consumer")

    targets = (
        ("map", "router_module", "router_module"),
        ("map", path, path),
        ("ref", "RouterManager", f"{path}::RouterManager"),
        ("ref", "receive", f"{path}::RouterManager.receive"),
        ("ref", f"{path}::RouterManager.receive", f"{path}::RouterManager.receive"),
    )
    with closing(store.connect(":memory:")) as con:
        results = {
            target: inspect_target(con, repo.path, sha, target, import_roots=("src",)) for _, target, _ in targets
        }
        assert con.execute("SELECT COUNT(*) FROM scan_cache").fetchone()[0] == 2
        assert not (repo.path / "data" / "atlas.sqlite").exists()
    for command, target, cli_target in targets:
        cli = atlas(repo, command, cli_target, "--ref", sha, "--format", "json", "--import-root", "src")
        assert cli.code == 0, cli.err
        [record] = json.loads(cli.out)
        assert results[target] == {"record": record, "module": "router_module", "candidates": []}


def test_inspect_target_disambiguates_definitions_without_attributing_shared_links(repo: GitRepo) -> None:
    path = "router.py"
    repo.write(
        path,
        "class Manager:\n    def first(self): pass\n\nclass Manager:\n    def second(self): pass\n",
    )
    repo.write("caller.py", "from router import Manager\n\ndef take(): return Manager()\n")
    repo.write("other.py", "class Manager: pass\n")
    sha = repo.commit("duplicate definitions without a module map")
    same_file = [{"path": path, "qualname": "Manager", "line": line} for line in (1, 4)]
    with closing(store.connect(":memory:")) as con:
        assert inspect_target(con, repo.path, sha, "Manager") == {
            "record": None,
            "module": None,
            "candidates": [{"path": "other.py", "qualname": "Manager", "line": 1}, *same_file],
        }
        assert inspect_target(con, repo.path, sha, "Manager", line=1)["record"] is None
        ident = f"{path}::Manager"
        assert inspect_target(con, repo.path, sha, ident)["candidates"] == same_file
        selected = inspect_target(con, repo.path, sha, ident, line=4)
        assert selected["module"] is None
        assert selected["candidates"] == same_file
        record = selected["record"]
        assert record["line"] == 4
        assert record["interface"]["members"] == [{"name": "second", "signature": "()", "where": "router.py:5"}]
        assert record["status"]["definition_ambiguous"] is True
        assert record["purpose"]["called_from"] is None
        assert all(value is None for value in record["links"].values())
        assert all(value is None for value in record["checks"].values())
        rendered = render_text(record)
        assert f"{path}:4; sha {sha}" in rendered
        assert "индекс не различает одноимённые определения по строке" in rendered
        assert "second()" in rendered
        assert not any(
            evidence in rendered
            for evidence in ("first()", "caller.py", "найдено 0", "зовут из:", "runtime:", "checks:")
        )
        assert inspect_target(con, repo.path, sha, path)["module"] is None
        with pytest.raises(AtlasError, match="target not found"):
            inspect_target(con, repo.path, sha, ident, line=2)
        with pytest.raises(AtlasError, match="target not found"):
            inspect_target(con, repo.path, sha, "Missing")


def test_inspect_target_reads_fields_from_selected_class_body(repo: GitRepo) -> None:
    path = "router.py"
    repo.write(
        path,
        "class Manager:\n"
        "    first_only = 1\n"
        "    def _label(self): pass\n"
        "\n"
        "class Manager:\n"
        "    _label: str = 'second'\n",
    )
    sha = repo.commit("duplicate parents with separate fields")
    with closing(store.connect(":memory:")) as con:
        ident = f"{path}::Manager"
        first = inspect_target(con, repo.path, sha, ident, line=1)["record"]
        second = inspect_target(con, repo.path, sha, ident, line=5)["record"]

    assert first["interface"]["members"] == [{"name": "first_only", "signature": "= 1", "where": "router.py:2"}]
    assert second["interface"]["members"] == [
        {"name": "_label", "signature": ": str = 'second'", "where": "router.py:6"}
    ]
    rendered = render_text(second)
    assert "router.py:5" in rendered
    assert "_label: str = 'second'" in rendered
    assert "first_only" not in rendered


def test_map_target_resolution_and_exit_codes(repo: GitRepo, atlas: Any, tmp_path: Path) -> None:
    """Цель: id юнита -> `kind: unit` (текст без `--format` — `== unit u ==`, при бюджете 60
    образец целиком); путь `.py`
    -> `file`; неизвестное значение, каталог (`u/`, `u/tests`), не-`.py` файл -> код 2, stdout пуст, stderr —
    `atlas map: not found` без значения входа; нет цели и две цели -> код 2; `--all` не из `MAP_SHOW_ALL` -> 2, из
    списка (повторяемый) -> 0; `ref ... --all members` -> 2, `ref u` -> `not found` (код 2: `ref` юнитов не знает);
    `--root` из чужого cwd."""
    sha, _ = _seed(repo)

    js = atlas(repo, "map", "u", "--format", "json")
    assert js.code == 0, js.err
    records = json.loads(js.out)
    assert len(records) == 1
    unit = records[0]
    assert (unit["passport"], unit["kind"], unit["id"], unit["path"], unit["line"], unit["sha"]) == (
        1,
        "unit",
        "u",
        "u/",
        None,
        sha,
    )
    assert list(unit)[7:] == ["purpose", "interface", "links", "runtime", "checks", "status"]

    text = atlas(repo, "map", "u")  # --format по умолчанию: passport; --budget по умолчанию 60
    assert text.code == 0, text.err
    assert text.out.splitlines()[0] == "== unit u =="
    assert _lines(text.out) == _lines(_full_text(sha, unit["scanner"]))

    file = atlas(repo, "map", "u/b.py", "--format", "json")
    assert file.code == 0, file.err
    [fp] = json.loads(file.out)
    assert (fp["kind"], fp["id"], fp["path"], fp["line"]) == ("file", "u/b.py", "u/b.py", None)
    assert [m["name"] for m in fp["interface"]["members"]] == ["run_b", "arun", "_hidden"]
    assert atlas(repo, "map", "u/b.py").out.splitlines()[0] == "== file u/b.py =="

    for bad in ("secret_zzz_unit", "u/", "u/tests", "u/README.md", "u/nope.py"):
        miss = atlas(repo, "map", bad)
        assert miss.code == 2, (bad, miss.err)
        assert miss.out == "", (bad, miss.out)
        assert "atlas map: not found" in miss.err.splitlines(), (bad, miss.err)
    assert (
        "secret_zzz_unit" not in atlas(repo, "map", "secret_zzz_unit").err
    )  # значение входа в сообщении не печатается
    missing_json = atlas(repo, "map", "secret_zzz_unit", "--format", "json")
    assert missing_json.code == 2 and "secret_zzz_unit" not in missing_json.err

    none = atlas(repo, "map")
    assert none.code == 2 and none.out == "" and none.err.strip() != ""
    two = atlas(repo, "map", "u", "u/b.py")
    assert two.code == 2 and two.out == "" and two.err.strip() != ""

    bogus = atlas(repo, "map", "u", "--all", "call_sites")
    assert bogus.code == 2 and bogus.out == "" and bogus.err.strip() != ""
    # ревью стадии 5, И2: ошибка ввода, не падение `render_text` (ValueError -> общий except -> 2 с traceback)
    assert "atlas map: --all принимает members, used_by, tests, threads, io" in bogus.err.splitlines()
    assert "Traceback" not in bogus.err
    lifted = atlas(repo, "map", "u", "--all", "members", "--all", "used_by", "--budget", "1")
    assert lifted.code == 0, lifted.err
    lifted_lines = [line.strip() for line in lifted.out.splitlines()]
    assert "u/b.py — Модуль b.  (run_b, arun)" in lifted_lines and "w — w/y.py:5 (import) ×1" in lifted_lines
    assert not [x for x in lifted_lines if x.startswith("показано")]
    full = atlas(repo, "map", "u", "--budget", "1", "--full")
    assert full.code == 0 and _lines(full.out) == _lines(_full_text(sha, unit["scanner"]))

    ref_all = atlas(repo, "ref", "u/a.py::A", "--format", "passport", "--all", "members")
    assert ref_all.code == 2 and ref_all.err.strip() != ""
    # ревью стадии 5 р.2, М3: ошибка ввода `ref`, не падение `render_text` (мутант J08)
    assert "atlas ref: --all принимает used_by, call_sites, subclasses, structural, tests" in ref_all.err.splitlines()
    assert "Traceback" not in ref_all.err
    ref_unit = atlas(repo, "ref", "u", "--format", "json")
    assert ref_unit.code == 2
    assert json.loads(ref_unit.out) == [{"id": "u", "error": "not found"}]
    ref_ok = atlas(repo, "ref", "u/a.py::A", "--format", "json")
    assert ref_ok.code == 0 and json.loads(ref_ok.out)[0]["kind"] == "class"

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    far = atlas(repo, "map", "u", "--format", "json", "--root", str(repo.path), cwd=elsewhere)
    assert far.code == 0, far.err
    assert json.loads(far.out)[0]["sha"] == sha
