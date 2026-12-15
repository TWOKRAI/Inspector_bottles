"""Сборка реестра и вывод `--json` (Task 1.2, ADR-ATL-001 §5).

Purpose: build() зовёт адаптеры по ключу кэша (sha, main_ref, отпечаток адаптеров, дерево base); to_json() —
    детерминированный JSON: списки отсортированы, ensure_ascii=False, без времени сборки.
Public API: ADAPTERS, CORE_VERSION, SCHEMA_VERSION, build, code_fingerprint, fingerprint, to_json.
Stability: lite
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from scripts.atlas import store
from scripts.atlas.adapters.code import CodeAdapter
from scripts.atlas.adapters.commits import CommitsAdapter
from scripts.atlas.adapters.modules import ModulesAdapter
from scripts.atlas.adapters.parse import ParseAdapter
from scripts.atlas.adapters.plans import PlansAdapter
from scripts.atlas.rules import RulesAdapter
from scripts.atlas.schema import Adapter, AdapterOutput, BuildContext
from scripts.atlas.tree import AtlasError, Tree, resolve, run_git

__all__ = [
    "ADAPTERS",
    "CORE_VERSION",
    "SCHEMA_VERSION",
    "build",
    "code_fingerprint",
    "fingerprint",
    "registry_key",
    "to_json",
]

ADAPTERS: tuple[Adapter, ...] = (
    ModulesAdapter(),
    PlansAdapter(),
    CommitsAdapter(),
    CodeAdapter(),
    RulesAdapter(),
    ParseAdapter(),
)
CORE_VERSION = "1"
SCHEMA_VERSION = 1


def fingerprint() -> str:
    """sha256 от CORE_VERSION и отсортированных `name:version` адаптеров: смена набора -> новый ключ кэша."""
    parts = [CORE_VERSION, *sorted(f"{a.name}:{a.version}" for a in ADAPTERS)]
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


_PKG = Path(__file__).resolve().parent


def code_fingerprint() -> str:
    """sha256 от (относительный путь, байты) всех *.py пакета atlas без tests: правка исходника сбрасывает кэш видов."""
    pkg = _PKG
    h = hashlib.sha256()
    for path in sorted(p for p in pkg.rglob("*.py") if p.is_file() and "tests" not in p.relative_to(pkg).parts):
        h.update(path.relative_to(pkg).as_posix().encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    return h.hexdigest()


def registry_key(root: str | Path, main_ref: str, sha: str) -> str:
    """The commit adapter reads the tip, even if the spelling of main_ref is unchanged."""
    tip = ""
    if any(isinstance(adapter, CommitsAdapter) for adapter in ADAPTERS):
        try:
            tip = resolve(root, main_ref)
        except AtlasError:
            raise AtlasError("atlas: main ref not found") from None
        # rev-list sha --not tip stays empty whenever tip contains sha.
        if tip != sha and run_git(root, "merge-base", "--is-ancestor", sha, tip).returncode == 0:
            tip = sha
    return hashlib.sha256(f"{fingerprint()}:{code_fingerprint()}:{tip}".encode()).hexdigest()


def build(con: sqlite3.Connection, root: str | Path, ref: str, main_ref: str, base: Tree | None = None) -> int:
    """Собрать реестр на ревизии `ref`; ключ уже в базе -> вернуть его id, адаптеры не зовутся."""
    sha = resolve(root, ref)
    key = registry_key(root, main_ref, sha)
    # Ключ — SHA дерева base, не коммита: адаптеры читают base по содержимому. Адаптер, которому важен сам
    # коммит base (git log base..HEAD), получил бы сборку другого коммита с тем же деревом.
    base_tree = ""
    if base is not None:
        proc = run_git(root, "rev-parse", "--verify", "-q", "--end-of-options", f"{base.ref}^{{tree}}")
        if proc.returncode != 0:
            raise AtlasError("atlas: base tree not found")
        base_tree = proc.stdout.decode("utf-8").strip()
    cached = store.find_build(con, sha, main_ref, key, base_tree)
    if cached is not None:
        return cached
    ctx = BuildContext(tree=Tree(root, sha), base=base, main_ref=main_ref)
    merged = AdapterOutput()
    for adapter in ADAPTERS:
        out = adapter.collect(ctx)
        merged.nodes += out.nodes
        merged.edges += out.edges
        merged.findings += out.findings
    if key != registry_key(root, main_ref, sha):
        raise AtlasError("atlas: registry inputs changed during build")
    return store.write_build(con, sha, main_ref, key, merged, base_tree)


def to_json(con: sqlite3.Connection, build_id: int, legacy_before: str | None, plans: Any = None) -> str:
    """Контракт `--json`: ключи верхнего уровня в порядке ADR-ATL-001 §5; `plans` — живой вывод или null."""
    sha, main_ref = store.build_row(con, build_id)
    data = store.read_build(con, build_id)
    nodes = sorted(data.nodes, key=lambda n: (n.kind, n.id))
    edges = sorted(data.edges, key=lambda e: (e.kind, e.src, e.dst, e.via))
    findings = sorted(data.findings, key=lambda f: (f.code, f.node, f.detail))
    doc: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "head": sha,
        "main_ref": main_ref,
        "legacy_before": legacy_before,
        "nodes": [{"kind": n.kind, "id": n.id, "path": n.path, "status": n.status, "time": n.time} for n in nodes],
        "edges": [{"kind": e.kind, "src": e.src, "dst": e.dst, "via": e.via} for e in edges],
        "findings": [
            {
                "code": f.code,
                "severity": f.severity,
                "node": f.node,
                "detail": f.detail,
                "message": f.message,
                "source": f.source,
            }
            for f in findings
        ],
        "plans": plans,
    }
    return json.dumps(doc, ensure_ascii=False, indent=2)
