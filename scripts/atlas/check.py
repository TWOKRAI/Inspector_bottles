"""Гейт `atlas check` и `legacy_before` (Task 1.2, ADR-ATL-002 §1, §4).

Purpose: блокирует только новая blocking-находка против `<ref>` (merge-base или `--base`);
    перенос файла (строки `R` git diff -M) не делает старую находку новой.
Public API: BASELINE_PATH, check, legacy_before, translate_node.
Stability: lite
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from scripts.atlas import store
from scripts.atlas.build import build
from scripts.atlas.schema import Finding
from scripts.atlas.tree import AtlasError, Tree, git, git_z, resolve, run_git

__all__ = ["BASELINE_PATH", "check", "legacy_before", "translate_node"]

BASELINE_PATH = "scripts/atlas/baseline.txt"
SHALLOW_MSG = "atlas: shallow clone — legacy_before is unreliable; run: git fetch --unshallow"
NOT_FOUND_MSG = "atlas: legacy_before not found — main ref missing or baseline not on it"


def legacy_before(root: str | Path, main_ref: str) -> str | None:
    """SHA коммита, добавившего baseline.txt в first-parent историю main_ref; нет файла в HEAD -> None."""
    if BASELINE_PATH not in Tree(root, "HEAD").files():
        return None
    if git(root, "rev-parse", "--is-shallow-repository") == "true":
        raise AtlasError(SHALLOW_MSG)
    try:
        tip = resolve(root, main_ref)
    except AtlasError:
        raise AtlasError(NOT_FOUND_MSG) from None
    proc = run_git(root, "log", "--first-parent", "--diff-filter=A", "--format=%H", tip, "--", BASELINE_PATH)
    lines = proc.stdout.decode("utf-8").split() if proc.returncode == 0 else []
    if not lines:
        raise AtlasError(NOT_FOUND_MSG)
    return lines[-1]


def _renames(root: str | Path, ref: str, head: str = "HEAD") -> dict[str, str]:
    """old -> new по строкам `R` из `git diff -M --name-status -z <ref> HEAD`."""
    tokens = git_z(root, "diff", "-M", "--name-status", "-z", ref, head)
    renames: dict[str, str] = {}
    i = 0
    while i < len(tokens):
        if tokens[i].startswith("R"):
            renames[tokens[i + 1]] = tokens[i + 2]
            i += 3
        else:
            i += 2
    return renames


def translate_node(node: str, renames: dict[str, str]) -> str:
    """`doc:<путь>`, `file:<путь>` и `test:<путь>::<имя>` -> имя после переноса; остальные узлы без изменений."""
    kind, _, ident = node.partition(":")
    if kind not in ("doc", "file", "test"):
        return node
    path, sep, rest = ident.partition("::")
    return f"{kind}:{renames.get(path, path)}{sep}{rest}"


def _requirement_findings(
    before: Tree, after: Tree, renames: dict[str, str], documents: tuple[str, ...]
) -> tuple[list[Finding], list[Finding]]:
    """Профиль выбран для одного вызова. Состав документов не попадает в общий кэш сборки."""
    from scripts.atlas.adapters.plans import requirements_for

    previous = {new: old for old, new in renames.items()}
    old_docs = tuple(previous.get(path, path) for path in documents)
    old_files, new_files = before.oids(), after.oids()
    for old, new in zip(old_docs, documents):
        if old not in old_files and new not in new_files:
            raise AtlasError(f"atlas: requirements document missing in both revisions: {new}")
    old_defs, old_links, known = requirements_for(before, old_docs)
    _, links, current = requirements_for(after, documents)
    # Потеря последней связи (включая одновременное удаление документа и брифа)
    # видна даже тогда, когда не осталось ни одной строки для диагностики.
    lost = {d["id"] for d in old_defs} & {r["id"] for r in old_links} - {r["id"] for r in links}
    for ident in sorted(lost):
        current.append(
            Finding("REQ_LINK_REMOVED", "blocking", "requirement:" + ident, "", "Удалена последняя связь", "plans")
        )
    return known, current


def check(
    con: sqlite3.Connection,
    root: str | Path,
    main_ref: str,
    base: str | None = None,
    *,
    documents: tuple[str, ...] = (),
) -> tuple[int, list[str]]:
    """(код выхода, строки вывода): 1 — есть новая blocking-находка, иначе 0."""
    head = resolve(root, "HEAD")
    ref = resolve(root, base) if base else git(root, "merge-base", resolve(root, main_ref), head)
    ref_id = build(con, root, ref, main_ref)
    head_id = build(con, root, head, main_ref, base=Tree(root, ref))
    renames = _renames(root, ref, head)
    previous = store.read_build(con, ref_id).findings
    current = store.read_build(con, head_id).findings
    if documents:
        old_req, new_req = _requirement_findings(Tree(root, ref), Tree(root, head), renames, documents)
        previous.extend(old_req)
        current.extend(new_req)
    known = {(f.code, translate_node(f.node, renames), f.detail) for f in previous}
    new = sorted(
        (f for f in current if (f.code, f.node, f.detail) not in known),
        key=lambda f: (f.code, f.node, f.detail),
    )
    lines = [f"{f.severity} {f.code} {f.node} {f.detail or '-'}" for f in new]
    counts = {s: sum(1 for f in new if f.severity == s) for s in ("blocking", "warning", "info")}
    lines.append(
        f"atlas check: {counts['blocking']} new blocking, {counts['warning']} new warning, {counts['info']} new info"
    )
    return (1 if counts["blocking"] else 0), lines
