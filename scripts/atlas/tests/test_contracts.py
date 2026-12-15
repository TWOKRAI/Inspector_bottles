"""Contract navigation on versioned working files. The target modules are never imported."""

import json
from pathlib import Path

import pytest

from scripts.atlas.__main__ import main
from scripts.atlas.tests.test_plan_index import _MODULES


@pytest.fixture
def project(repo):
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    repo.commit("initial")
    return repo


def _focus(repo, capsys, symbol, *args):
    assert main(["focus", symbol, "--no-refresh", "--root", str(repo.path), "--format", "json", *args]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "located"
    return result


def _rows(result, kind):
    return [r for r in result["shown"] if r["kind"] == kind]


def _implementations(result):
    return {r["label"].split()[0]: r["basis"] for r in result["shown"] if r["kind"].startswith("implementation")}


def test_real_journal_helper_points_to_both_branches_and_shared_assertion(project, capsys):
    # Copy only the production sources and shared suites. No dependency on an existing Atlas snapshot.
    root = Path(__file__).resolve().parents[3]
    for path in [
        "Services/journal/interfaces.py",
        "Services/journal/memory_storage.py",
        "Services/documents/store.py",
        "Services/documents/wiring.py",
        "Services/journal/tests/storage_contract.py",
        "Services/journal/tests/test_memory_storage_contract.py",
        "Services/documents/tests/test_journal_storage_contract.py",
    ]:
        project.write(path, (root / path).read_text("utf8"))
    result = _focus(project, capsys, "_prefix_test")
    assert _rows(result, "contract")[0]["label"] == "Protocol IJournalStorage.read"
    assert _implementations(result) == {"MemoryStorage.read": "shape", "DocumentStore.read": "shape"}
    branch = _rows(result, "branch?")[0]
    assert branch["source"].startswith("Services/documents/store.py:")
    assert branch["basis"] == "same_literal" and "_select" in branch["label"]
    assert "test_prefix_selects_subtree" in _rows(result, "test?")[0]["label"]
    assert result["counts"]["suite?"] == 2 and result["contracts"]["skipped"] == 0
    args = ["--root", str(project.path)]
    assert main(["read", branch["read"], *args]) == 0
    sql = capsys.readouterr().out
    assert "prefix" in sql and "clauses.append" in sql
    assert main(["focus", "_prefix_test", "--no-refresh", *args]) == 0
    brief = capsys.readouterr().out
    assert "DocumentStore.read" in brief and "MemoryStorage.read" in brief and "tests not run" in brief
    assert "TestSqlStorageContract" in brief and "TestMemoryStorageContract" in brief
    assert "make_journal_storage" in brief and "implementation_candidates=2" in brief
    project.write("Services/documents/store.py", "class Different: pass\n")
    assert main(["read", branch["read"], *args]) == 2
    assert "version mismatch" in capsys.readouterr().err
    changed = _focus(project, capsys, "IJournalStorage.read")
    assert _implementations(changed) == {"MemoryStorage.read": "shape"}


def test_nominal_aliases_facade_and_inheritance_never_match_unrelated_abc(project, capsys):
    project.write("pkg/__init__.py", "from .port import Port as Exported\n")
    project.write(
        "pkg/port.py",
        """import abc as api
class Port(api.ABC):
    @api.abstractmethod
    def run(self, value): ...
""",
    )
    project.write(
        "pkg/one.py",
        """from pkg import Exported as P
class First(P):
    def run(self, value): return value
class Abstract(P): pass
""",
    )
    project.write(
        "pkg/two.py",
        """from .one import First
class Second(First):
    def run(self, value): return value * 2
""",
    )
    project.write(
        "other.py",
        """class Port: pass
class Foreign(Port):
    def run(self, value): return 42
""",
    )
    result = _focus(project, capsys, "Port.run")
    assert _rows(result, "contract")[0]["label"] == "ABC Port.run"
    assert _implementations(result) == {"First.run": "subclass", "Second.run": "subclass"}
    again = _focus(project, capsys, "Second.run")
    assert _implementations(again) == _implementations(result)
    assert all(r["contract"] == "pkg/port.py::Port" for r in _rows(result, "implementation"))


def test_structural_matching_checks_parameters_async_and_production_scope(project, capsys):
    project.write(
        "api.py",
        """from typing import Protocol as P
class Sink(P):
    def open(self, path, *, mode=None): ...
    async def close(self): ...
class Tiny(P):
    async def close(self): ...
""",
    )
    shape = "    def open(self, path, *, mode=None): pass\n    async def close(self): pass\n"
    project.write("a.py", "class Local:\n" + shape + "raise RuntimeError('must never import')\n")
    project.write("tests/fakes.py", "class Fake:\n" + shape)
    project.write(
        "different.py",
        "class Sync:\n"
        + shape.replace("async ", "")
        + "class Required:\n"
        + shape.replace("mode=None", "mode")
        + "class Wrong:\n"
        + shape.replace("path", "file"),
    )
    project.write("broken.py", "class Unknown(\n")
    result = _focus(project, capsys, "Sink")
    assert _implementations(result) == {"Local": "shape"}
    assert result["contracts"]["skipped"] == 1
    assert not _implementations(_focus(project, capsys, "Tiny"))
    project.write("broken.py", "class Peer:\n" + shape)
    changed = _focus(project, capsys, "Local.open")
    assert _implementations(changed) == {"Local.open": "shape", "Peer.open": "shape"}
    assert changed["contracts"]["skipped"] == 0


def test_no_relation_for_shadowed_or_incidental_use(project, capsys):
    project.write(
        "api.py",
        """from typing import Protocol
class Port(Protocol):
    def show(self, helper): ...
    def done(self): ...
class Local:
    def show(self, helper):
        helper()
        other.helper()
    def done(self):
        helper = lambda: None
        helper()
def helper(): pass
""",
    )
    result = _focus(project, capsys, "helper")
    assert not _rows(result, "contract") and not _implementations(result)


def test_module_rebinding_removes_helper_edge_and_changed_signature_is_disclosed(project, capsys):
    project.write(
        "api.py",
        """from abc import ABC, abstractmethod
class Port(ABC):
    @abstractmethod
    def run(self): ...
def helper(): return 42
helper = lambda: 17
class Local(Port):
    def run(self): return helper()
class Extra(Port):
    def run(self, mode=None): return mode
""",
    )
    assert not _rows(_focus(project, capsys, "helper"), "contract")
    result = _focus(project, capsys, "Port.run")
    assert _implementations(result) == {"Local.run": "subclass", "Extra.run": "subclass_signature_mismatch"}
    assert _rows(result, "implementation?")[0]["different_methods"] == ["run"]
    assert result["contracts"]["skipped"] == 0


def test_real_command_manager_is_a_declared_candidate_with_different_signature(project, capsys):
    root = Path(__file__).resolve().parents[3]
    for suffix in ["interfaces.py", "core/command_manager.py"]:
        path = f"multiprocess_framework/modules/command_module/{suffix}"
        project.write(path, (root / path).read_text("utf8"))
    for name in ("ICommandManager", "CommandManager"):
        result = _focus(project, capsys, name + ".register_command")
        (candidate,) = _rows(result, "implementation?")
        assert (
            candidate["source"].split(":")[0] == "multiprocess_framework/modules/command_module/core/command_manager.py"
        )
        assert candidate["basis"] == "subclass_signature_mismatch"
        assert "register_command" in candidate["different_methods"]
        assert "register_command" in candidate["label"].split(" · check ")[1]


def test_distinct_homonymous_contracts_keep_identity_and_definition_order(project, capsys):
    for path in ("left.py", "right.py"):
        project.write(
            path,
            """from abc import ABC, abstractmethod
class Port(ABC):
    @abstractmethod
    def run(self): ...
""",
        )
    project.write(
        "combined.py",
        """from left import Port
from right import Port as Other
class Both(Port, Other):
    def run(self): pass
class Single(Port):
    def run(self): pass
from right import Port
""",
    )
    result = _focus(project, capsys, "Both.run", "--budget", "6000")
    rows = _rows(result, "implementation")
    assert {r["contract"] for r in rows if r["label"].startswith("Both.")} == {
        "left.py::Port",
        "right.py::Port",
    }
    assert [r["contract"] for r in rows if r["label"].startswith("Single.")] == ["left.py::Port"]


def test_conditional_and_unpacking_rebindings_block_nominal_match(project, capsys):
    project.write("api.py", "from abc import ABC\nclass Port(ABC): pass\n")
    project.write("foreign.py", "class Port: pass\n")
    for i, binding in enumerate(
        [
            "if True:\n    from foreign import Port",
            "Port, _ = Other, 1",
            "try:\n    from foreign import Port\nexcept ImportError:\n    pass",
            "if enabled:\n    Port = Other",
            "from foreign import *",
        ]
    ):
        project.write(
            f"impl{i}.py",
            "from api import Port\nfrom foreign import Port as Other\n" + binding + f"\nclass Impl{i}(Port): pass\n",
        )
    project.write("safe.py", "from api import Port\ndef change():\n    Port = object\nclass Safe(Port): pass\n")
    result = _focus(project, capsys, "Port", "--file", "api.py")
    assert _implementations(result) == {"Safe": "subclass"}
    assert result["contracts"]["skipped"] == 5


def test_module_facade_resolves_only_unambiguous_reexport(project, capsys):
    project.write("api.py", "from abc import ABC\nclass Port(ABC): pass\n")
    project.write("facade.py", "from api import Port\n")
    project.write("impl.py", "from facade import Port\nclass Impl(Port): pass\n")
    good = _focus(project, capsys, "Port")
    assert _implementations(good) == {"Impl": "subclass"}
    assert good["contracts"]["skipped"] == 0
    project.write("facade.py", "from api import Port\nif enabled:\n    from foreign import Port\n")
    uncertain = _focus(project, capsys, "Port")
    assert not _implementations(uncertain)
    assert uncertain["contracts"]["skipped"] == 1


def test_unknown_bases_and_inherited_data_prevent_structural_claim(project, capsys):
    project.write(
        "ports.py",
        """from typing import Protocol
from vendor import External
class HasData(Protocol):
    version: str
class DataPort(HasData, Protocol):
    def open(self): ...
    def close(self): ...
class UnknownPort(External, Protocol):
    def open(self): ...
    def close(self): ...
class LooksSimilar:
    def open(self): pass
    def close(self): pass
""",
    )
    candidate = _focus(project, capsys, "LooksSimilar")
    assert not _rows(candidate, "contract")


def test_all_implementations_can_be_expanded_and_budgets_are_honest(project, capsys):
    project.write(
        "api.py",
        """from typing import Protocol
class Port(Protocol):
    def send(self): ...
    def stop(self): ...
""",
    )
    for i in range(8):
        project.write(f"impl{i}.py", f"class C{i}:\n    def send(self): pass\n    def stop(self): pass\n")
    small = _focus(project, capsys, "Port", "--budget", "1500")
    assert small["counts"]["implementation?"] == 8 and small["omitted"] > 0
    large = _focus(project, capsys, "Port", "--budget", "10000")
    assert len(_implementations(large)) == 8 and large["omitted"] == 0
