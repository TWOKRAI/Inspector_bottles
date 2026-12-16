"""Cross-check explicit declarations. Free prose, historical intentions and runs stay separate."""

from __future__ import annotations

import posixpath
import re
from pathlib import Path
from urllib.parse import unquote, urlsplit

from scripts.atlas.adapters.plans import prose_lines
from scripts.atlas.views import _OPEN
from scripts.plans_progress.plans_progress import discover, find_header_status


def brief_conflict(plan, task, path, text):
    """Compare only an explicit header of the main brief with an open plan task."""
    for n, line in enumerate(prose_lines(text), 1):
        if n > 30 or line.startswith("##"):
            break
        # Some briefs use bold Статус without the colon. The vocabulary belongs to plans_progress.
        line = re.sub(r"^\*\*Статус\*\*\s+", "**Статус:** ", line)
        if status := find_header_status(line):
            if status in ("done", "superseded", "deferred"):
                return dict(
                    code="BRIEF_STATUS_CONFLICT",
                    source=plan["path"],
                    target=f"{path}:{n}",
                    plan=plan["plan"],
                    task=task["id"],
                    task_status=task["status"],
                    brief_status=status,
                    briefs=[path],
                )
            break
    return None


def inspect_links(root, origin, tokens, visible=None):
    """Check only relative Markdown links to concrete Python line ranges, never follow URLs."""
    issues = []
    for block in tokens:
        if not block.map:
            continue
        line = block.map[0] + 1
        for token in block.children or ():
            if token.type in ("softbreak", "hardbreak"):
                line += 1
            if token.type != "link_open":
                continue
            try:
                url = urlsplit(token.attrGet("href") or "")
            except ValueError:
                continue
            path = unquote(url.path)
            lines = re.fullmatch(r"L(\d{1,9})(?:-L?(\d{1,9}))?", url.fragment)
            if (
                not lines
                or url.scheme
                or url.netloc
                or url.query
                or not path.endswith(".py")
                or path.startswith("/")
                or any(c in path for c in ("\\", ":", "\0"))
            ):
                continue
            rel = posixpath.normpath(posixpath.join(posixpath.dirname(origin), path))
            if ".." in Path(rel).parts:
                continue
            if visible is not None and rel not in visible:
                issues.append(
                    dict(code="source_not_indexed", source=f"{origin}:{line}", target=f"{rel}#{url.fragment}")
                )
                continue
            file = root / rel
            if file.resolve() != file:
                continue
            start = int(lines[1])
            end = int(lines[2] or lines[1])
            if not file.is_file():
                code = "source_missing"
            elif not 1 <= start <= end <= len(file.read_bytes().splitlines()):
                code = "source_range_invalid"
            else:
                continue
            issues.append(dict(code=code, source=f"{origin}:{line}", target=f"{rel}#{url.fragment}"))
    return issues


def findings(root, links, documents, test_gaps):
    """Keep the plan parser's conflict codes and exclude disputed tasks from open counts."""
    rows = [dict(module=d["module"], **item) for d in documents for item in d.get("issues", [])]
    for gap in test_gaps:
        if gap["reason"] == "duplicate_test_id":
            rows.append(dict(module=gap["module"], source=gap["path"], code=gap["reason"]))
    for plan in discover(root):
        if plan.archived:
            continue
        if plan.header_status == "done" and plan.done < plan.total:
            rows.append(
                dict(
                    code="HEADER_STATUS_CONFLICT",
                    source=plan.rel,
                    plan=plan.name,
                    open_tasks=[dict(task=t.id, status=t.status) for t in plan.tasks if t.status in _OPEN],
                )
            )
        for code, ids in (("DUP_ID", plan.dup_ids), ("STATUS_CONFLICT", plan.conflicts)):
            for tid in sorted(set(ids)):
                matches = [r for r in links if r["plan_path"] == plan.rel and r["task"] == tid]
                for link in matches:
                    link["group"] = "conflict"
                rows.append(
                    dict(
                        code=code,
                        plan=plan.name,
                        task=tid,
                        source=plan.rel,
                        briefs=sorted({r["brief"] for r in matches}),
                    )
                )
    return rows
