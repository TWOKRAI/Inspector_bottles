"""Сторож границ: модули хранилищ журнала не импортирует никто, кроме сшивки (задача 1.2).

Правило — ``contract-v1.md``, «Дополнения поправки 35», и поправка 37 (решение лида): разбор AST всех
``*.py`` под ``Services/``, ``Plugins/``, ``multiprocess_prototype/``, кроме файлов ``wiring.py``,
каталогов ``tests/``, самих модулей хранилищ и ``__init__.py`` пакета-владельца (по точному пути).
Нарушение — любая форма импорта модуля хранилища, в том числе относительная. Строка фабрики
``"модуль:атрибут"`` — не импорт.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]

SCAN_ROOTS = ("Services", "Plugins", "multiprocess_prototype")
STORAGE_MODULES = (
    "Services.journal.memory_storage",
    "Services.journal.observability_storage",
    "Services.documents.store",
)
EXEMPT_PATHS = frozenset(
    {
        # сами модули хранилищ
        "Services/journal/memory_storage.py",
        "Services/journal/observability_storage.py",
        "Services/documents/store.py",
        # реэкспорт пакета-владельца (поправка 37)
        "Services/journal/__init__.py",
        "Services/documents/__init__.py",
    }
)


def _hits(module: str) -> bool:
    return any(module == target or module.startswith(target + ".") for target in STORAGE_MODULES)


def _imported_modules(node: ast.AST, package: list[str]) -> list[str]:
    """Полные имена модулей, которые тянет один оператор импорта файла из пакета ``package``."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if not isinstance(node, ast.ImportFrom):
        return []
    if node.level:
        if node.level - 1 > len(package):
            return []
        base = package[: len(package) - (node.level - 1)]
    else:
        base = []
    if node.module:
        base = base + node.module.split(".")
    stem = ".".join(base)
    return [stem, *(f"{stem}.{alias.name}" if stem else alias.name for alias in node.names)]


def scan(root: Path) -> tuple[list[str], dict[str, int]]:
    """Нарушения ``"путь:строка"`` и число просканированных файлов по каждому корню."""
    violations: list[str] = []
    scanned = dict.fromkeys(SCAN_ROOTS, 0)
    for top in SCAN_ROOTS:
        for path in sorted((root / top).rglob("*.py")):
            relative = path.relative_to(root)
            if path.name == "wiring.py" or "tests" in relative.parts[:-1] or relative.as_posix() in EXEMPT_PATHS:
                continue
            tree = ast.parse(path.read_bytes(), filename=relative.as_posix())
            scanned[top] += 1
            package = list(relative.parts[:-1])
            for node in ast.walk(tree):
                if any(_hits(module) for module in _imported_modules(node, package)):
                    violations.append(f"{relative.as_posix()}:{node.lineno}")
    return violations, scanned


def _tree(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def test_repo_has_no_storage_imports_outside_wiring():
    violations, _ = scan(REPO_ROOT)
    assert violations == []


@pytest.mark.parametrize("top", SCAN_ROOTS)
def test_repo_scan_is_not_empty(top):
    _, scanned = scan(REPO_ROOT)
    assert scanned[top] > 0


@pytest.mark.parametrize(
    "path, source",
    [
        ("Services/other/a.py", "import Services.journal.memory_storage\n"),
        ("Services/other/a.py", "import Services.documents.store as s\n"),
        ("Services/other/a.py", "import os, Services.journal.observability_storage\n"),
        ("Plugins/x/plugin.py", "from Services.journal.memory_storage import MemoryStorage\n"),
        ("Plugins/x/plugin.py", "from Services.journal import memory_storage\n"),
        ("Plugins/x/plugin.py", "from Services.documents import store as s\n"),
        ("multiprocess_prototype/a/b.py", "from Services.journal import observability_storage\n"),
        ("multiprocess_prototype/a/b.py", "def f():\n    from Services.documents.store import DocumentStore\n"),
        (
            "multiprocess_prototype/a/b.py",
            "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import Services.documents.store\n",
        ),
        ("Services/journal/journal.py", "from .memory_storage import MemoryStorage\n"),
        ("Services/journal/journal.py", "from . import memory_storage\n"),
        ("Services/journal/sub/a.py", "from ..memory_storage import MemoryStorage\n"),
        ("Services/journal/journal.py", "from ..documents.store import DocumentStore\n"),
        ("Services/journal/journal.py", "from ..documents import store\n"),
        # сосед того же пакета — не пакет-владелец
        ("Services/documents/schema.py", "from .store import DocumentStore\n"),
        # исключён только __init__.py самого пакета-владельца, не вложенный и не чужой
        ("Services/documents/sub/__init__.py", "from ..store import DocumentStore\n"),
        ("Services/other/__init__.py", "from Services.documents.store import DocumentStore\n"),
    ],
)
def test_scanner_flags_import(tmp_path, path, source):
    violations, _ = scan(_tree(tmp_path, {path: source}))
    assert [v.rsplit(":", 1)[0] for v in violations] == [path]


@pytest.mark.parametrize(
    "path, source",
    [
        ("Services/other/a.py", 'FACTORY = "Services.journal.memory_storage:make"\n'),
        ("Services/other/a.py", 'FACTORY = "Services.documents.store"\n'),
        ("Services/other/a.py", "from Services.journal import make_journal_sink\n"),
        ("Services/other/a.py", "import Services.documents.storage_helpers\n"),
        ("Plugins/calibration/camera_robot/plugin.py", "from .store import save_calibration\n"),
        ("Plugins/calibration/camera_robot/plugin.py", "from . import store\n"),
        ("multiprocess_prototype/adapters/__init__.py", "from .stores import X\n"),
        ("Services/journal/wiring.py", "from .memory_storage import make\n"),
        ("Services/documents/wiring.py", "from .store import DocumentStore\n"),
        ("Services/other/tests/test_a.py", "from Services.documents.store import DocumentStore\n"),
        ("Services/documents/store.py", "from Services.journal.memory_storage import make\n"),
        # реэкспорт пакета-владельца (поправка 37)
        ("Services/documents/__init__.py", "from .store import DocumentStore\n"),
        ("Services/journal/__init__.py", "from .memory_storage import MemoryStorage\n"),
    ],
)
def test_scanner_allows(tmp_path, path, source):
    violations, _ = scan(_tree(tmp_path, {path: source}))
    assert violations == []


def test_scanner_counts_only_scanned_files(tmp_path):
    root = _tree(
        tmp_path,
        {
            "Services/a/one.py": "",
            "Services/a/wiring.py": "",
            "Services/a/tests/test_one.py": "",
            "Plugins/two.py": "",
            "outside/three.py": "import Services.documents.store\n",
        },
    )
    assert scan(root) == ([], {"Services": 1, "Plugins": 1, "multiprocess_prototype": 0})
