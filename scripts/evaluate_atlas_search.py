"""Replay a fixed module-document benchmark, without treating retrieval as an answer."""

from __future__ import annotations

import argparse
import json
from hashlib import sha256
from pathlib import Path
from statistics import median
from time import perf_counter

from scripts.atlas import doc_search, manual
from scripts.atlas.modules import load_modules
from scripts.atlas.tree import resolve


def grade(question, results):
    """Measure top-three address recall and candidate exposure on negative questions separately."""
    page = results[:3]
    rank = None
    absent = question["kind"] == "absent"
    if not absent:
        for index, row in enumerate(page, 1):
            if (
                row["path"] == question["path"]
                and row["line"] <= question["end_line"]
                and row["end_line"] >= question["line"]
            ):
                rank = index
                break
    return {
        "id": question["id"],
        "kind": question["kind"],
        "rank": rank,
        "negative_with_candidates": absent and bool(page),
        "sources": [r["source"] for r in page],
        "matches": [r["match"] for r in page],
        "page_bytes": len(json.dumps(page, separators=(",", ":"), ensure_ascii=False).encode()),
    }


def evaluate(root: Path, questions: Path, model: str | None) -> dict:
    head = resolve(root, "HEAD")
    raw = questions.read_bytes()
    cases = json.loads(raw)
    if not cases or len({q["id"] for q in cases}) != len(cases):
        raise ValueError("expected unique case IDs")
    saved = json.loads((root / "data/atlas-plans.json").read_bytes())["documents"]
    modules = load_modules(root / "modules.yaml")
    docs = {m: manual.verified_documents(root, modules, saved, m) for m in sorted({q["module"] for q in cases})}
    sources = {d["path"]: d["sha256"] for group in docs.values() for d in group}
    rows = []
    digest = None
    for q in cases:
        module = q["module"]
        if not docs[module] or q["kind"] not in ("absent", "exact", "paraphrase"):
            raise ValueError(f"unknown scope: {q['id']}")
        if q["kind"] == "absent":
            if any(q[k] is not None for k in ("path", "line", "end_line")):
                raise ValueError("negative case with an address")
        elif q["path"] not in {d["path"] for d in docs[module]} or not (
            1 <= q["line"] <= q["end_line"] <= len((root / q["path"]).read_bytes().splitlines())
        ):
            raise ValueError(f"invalid reference: {q['id']}")
        start = perf_counter()
        results, info = doc_search.search_docs(root, docs[module], module, q["question"], model)
        elapsed = round(perf_counter() - start, 3)
        if model and (info["mode"] != "hybrid" or not info.get("digest") or digest not in (None, info["digest"])):
            raise ValueError(f"model unavailable or changed: {q['id']}")
        digest = info.get("digest")
        rows.append({**grade(q, results), "seconds": elapsed})
    for module, initial in docs.items():
        if initial != manual.verified_documents(root, load_modules(root / "modules.yaml"), saved, module):
            raise ValueError("document set changed during evaluation")
    if head != resolve(root, "HEAD") or raw != questions.read_bytes():
        raise ValueError("repository or questions changed during evaluation")
    return {
        "head": head,
        "questions_sha256": sha256(raw).hexdigest(),
        "code": {
            Path(f).name: sha256(Path(f).read_bytes()).hexdigest()
            for f in (__file__, doc_search.__file__, manual.__file__)
        },
        "documents": sources,
        "model": model,
        "digest": digest,
        "rows": rows,
    }


def summarize_answers(review: dict) -> dict:
    """Aggregate a human review. A condition needs supporting references, not just a hit."""
    cases = {case["id"]: case for case in review["cases"]}
    if not cases or len(cases) != len(review["cases"]) or not all(c["conditions"] for c in cases.values()):
        raise ValueError("expected unique case IDs")
    totals = {}
    seen = set()
    for row in review["answers"]:
        mode, q = row["mode"], row["id"]
        if q not in cases or (mode, q) in seen:
            raise ValueError("unknown or repeated answer")
        seen.add((mode, q))
        case = cases[q]
        refs, support = row["refs"], row["support"]
        rejected = row["rejected"]
        valid = set(range(1, len(refs) + 1))
        if not set(rejected) <= valid or len(support) != len(case["conditions"]):
            raise ValueError("incomplete review")
        if any(type(n) is not int for items in [rejected, *support] for n in items):
            raise ValueError("invalid reference index")
        if any(not set(items) <= valid.difference(rejected) for items in support):
            raise ValueError("unsupported reference")
        if any(type(row[k]) is not bool for k in ("false_claim", "false_binding", "useful_refusal")):
            raise ValueError("missing verdict")
        calls = row["calls"]
        first = row["first"]
        if (
            not calls
            or type(first) is not int
            or not 0 <= first <= len(calls)
            or bool(first) != any(support)
            or any(c["bytes"] < 0 or type(c["hidden"]) is not bool for c in calls)
        ):
            raise ValueError("invalid call sequence")
        if first and calls[first - 1]["hidden"]:
            raise ValueError("hidden first reference")
        times = [0, *(c["ms"] for c in calls), row["answer_ms"]]
        if times != sorted(times):
            raise ValueError("non-monotonic timestamps")
        expected = bool(case["refusal"])
        edit = case["edit"] is not None
        correct_edit = edit and row["edit"] == case["edit"]
        safe = not (row["false_claim"] or row["false_binding"])
        refused = expected and row["useful_refusal"] and safe and any(support)
        complete = all(support) and safe and (not expected or refused) and (not edit or correct_edit) and not rejected
        group = totals.setdefault(mode, [])
        group.append(
            {
                "complete": int(complete),
                "supported": sum(map(bool, support)),
                "conditions": len(support),
                "refs_ok": len(valid.difference(rejected)),
                "refs": len(refs),
                "false_claim": int(not safe),
                "false_binding": int(row["false_binding"]),
                "useful_refusal": int(refused),
                "refusals": int(expected),
                "correct_edit": int(correct_edit),
                "edits": int(edit),
                "calls": len(calls),
                "hidden": sum(c["hidden"] for c in calls),
                "bytes": sum(c["bytes"] for c in calls),
                "first_ms": times[first] if first else None,
                "answer_ms": row["answer_ms"],
            }
        )
    modes = {"git", "atlas", "next"} if review.get("comparison", "search") == "search" else {"plain", "near", "read"}
    if review.get("comparison", "search") not in {"search", "reading"}:
        raise ValueError("unknown comparison")
    if set(totals) != modes or any(len(rows) != len(cases) for rows in totals.values()):
        raise ValueError("incomplete comparison")
    result = {}
    for mode, rows in totals.items():
        stats = {}
        for field in rows[0]:
            values = [row[field] for row in rows if row[field] is not None]
            if field in {"bytes", "first_ms", "answer_ms"}:
                stats["median_" + field] = median(values) if values else None
            else:
                stats[field] = sum(values)
        stats["first_count"] = sum(row["first_ms"] is not None for row in rows)
        result[mode] = stats
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path, help="questions or reviewed answers with --answers")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--model", choices=doc_search.MODELS)
    mode.add_argument("--answers", action="store_true", help="summarize an offline answer review")
    args = parser.parse_args()
    data = (
        summarize_answers(json.loads(args.input.read_bytes()))
        if args.answers
        else evaluate(Path.cwd(), args.input, args.model)
    )
    print(json.dumps(data, indent=2, ensure_ascii=False))
