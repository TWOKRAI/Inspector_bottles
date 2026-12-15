"""Read one Atlas address with the installed pilot interpreter, outside the target project."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PurePosixPath


def _env() -> dict[str, str]:
    env = os.environ.copy()
    for key in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "PYTHONPATH",
    ):
        env.pop(key, None)
    slot = int(env.get("GIT_CONFIG_COUNT", "0"))
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_REPLACE_OBJECTS="1", GIT_CONFIG_COUNT=str(slot + 1))
    env[f"GIT_CONFIG_KEY_{slot}"] = "diff.autoRefreshIndex"
    env[f"GIT_CONFIG_VALUE_{slot}"] = "false"
    return env


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", root, *args], env=_env(), stderr=subprocess.PIPE, encoding="utf-8", timeout=20
    ).strip()


def _revision(root: Path, ref: str) -> str:
    try:
        return _git(root, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
    except subprocess.CalledProcessError as exc:
        raise ValueError("revision unavailable in selected repository") from exc


def _pilot(module: str, *args: str) -> list:
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", "-m", "klubok." + module, *args]
    proc = subprocess.run(cmd, capture_output=True, env=_env(), timeout=180)
    if proc.returncode and not (proc.returncode == 2 and proc.stdout.strip()):
        raise ValueError(
            proc.stderr.decode("utf-8", "replace").strip().splitlines()[-1][:240] if proc.stderr else "pilot failed"
        )
    return json.loads(proc.stdout)


def _relative(value: str) -> str:
    path = PurePosixPath(value.replace("\\", "/"))
    if not value or path.is_absolute() or ":" in value or ".." in path.parts or path.as_posix().startswith("-"):
        raise ValueError("expected a relative path inside the project")
    return path.as_posix()


def _within(project: str, path: str) -> bool:
    return PurePosixPath(_relative(path)).is_relative_to(project)


def _excerpt(text: str | None) -> str | None:
    if not text:
        return None
    line = " ".join(text.split())
    return line if len(line) <= 180 else line[:179] + "…"


def _plan_state(folder: Path) -> bytes:
    # The pilot can derive tasks from sibling Markdown and tasks/ as well as plan.md.
    digest = sha256()
    pending = [folder / "plans"]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in sorted(entries, key=lambda e: e.name):
                if entry.is_symlink() or entry.is_junction():
                    raise ValueError("linked plan sources unsupported")
                if entry.is_dir():
                    pending.append(Path(entry.path))
                elif entry.name.lower().endswith(".md"):
                    stat = entry.stat()
                    digest.update(repr((entry.path, stat.st_mtime_ns, stat.st_size)).encode())
    return digest.digest()


def _task(folder: Path, selector: str, result: dict) -> None:
    plan, _, task = selector.rpartition("#")
    if not plan or not task:
        raise ValueError("expected PLAN#ID or plans/path.md#ID")
    if not (folder / "plans").is_dir() or (folder / "plans").resolve() != folder / "plans":
        raise ValueError("missing plans/")
    state = _plan_state(folder)
    cards = _pilot("plans_progress.plans_progress", "--root", str(folder), "--json")
    if state != _plan_state(folder):
        raise ValueError("plan sources changed, retry")
    choices = [p for p in cards if p["path"] == plan or p["plan"] == plan]
    if len(choices) > 1:
        result["candidates"] = [p["path"] for p in choices[:5]]
        raise ValueError("ambiguous plan")
    if not choices:
        raise ValueError("plan not found")
    card = choices[0]
    matches = [t for t in card["tasks"] if t["id"] == task]
    if len(matches) != 1:
        raise ValueError("ambiguous task" if matches else "task not found")
    row = matches[0]
    path = _relative(card["path"])
    if not (folder / path).resolve(strict=True).is_relative_to(folder):
        raise ValueError("plan outside project")
    result["answer"] = {
        "kind": "task",
        "id": task,
        "path": (PurePosixPath(result["project"]) / path).as_posix(),
        "title": _excerpt(row["title"]),
        "status": row["status"],
        "anchor": card["anchor"],
        "archived": card["archived"],
    }


def _page(result: dict, args: argparse.Namespace, rows: list[dict]) -> dict:
    key = [result[k] for k in ("schema", "version", "root", "project", "sha", "import_roots")]
    key.extend((args.symbol, args.file, args.limit, rows))
    stamp = sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:24]
    offset = 0
    if args.cursor:
        tag, _, number = args.cursor.partition(".")
        if tag != stamp or not number.isdecimal() or not 0 < int(number) < len(rows):
            raise ValueError("cursor does not match this query and revision")
        offset = int(number)
    end = offset + args.limit
    return {"items": rows[offset:end], "total": len(rows), "next_cursor": f"{stamp}.{end}" if end < len(rows) else None}


def _code(root: Path, args: argparse.Namespace, result: dict) -> None:
    project = result["project"]
    profile = [str(PurePosixPath(project) / _relative(p)) for p in (args.import_root or ["."])]
    result["import_roots"] = list(dict.fromkeys(profile))
    cache = Path(os.getenv("KLUBOK_CACHE_DIR") or Path(sys.prefix) / "cache").expanduser().resolve()
    if cache.is_relative_to(root):
        raise ValueError("KLUBOK_CACHE_DIR must be outside the target repository")
    prefix = PurePosixPath(project)
    if args.symbol is not None:
        path, sep, qualname = args.symbol.partition("::")
        if not sep and project != ".":
            raise ValueError("use project-relative path.py::Name inside a subproject")
        target = f"{prefix / _relative(path)}::{qualname}" if sep else _relative(path)
        mode = "ref"
    else:
        if args.section:
            raise ValueError("used-by requires --symbol, file addresses are grouped by the pilot")
        target = str(prefix / _relative(args.file))
        mode = "map"
    cmd = [mode, target, "--root", str(root), "--ref", result["sha"], "--format", "json"]
    for folder in result["import_roots"]:
        cmd.extend(["--import-root", folder])
    (row,) = _pilot("atlas", *cmd)
    if "error" in row:
        result["candidates"] = row.get("candidates", [])[:5]
        raise ValueError(row["error"])
    if row["sha"] != result["sha"] or not _within(project, row["path"]):
        raise ValueError("project or revision mismatch")
    if mode == "map" and (row["kind"] != "file" or row["path"] != target):
        raise ValueError("expected an exact file path")
    answer = {k: row[k] for k in ("id", "kind", "path", "line")}
    ambiguous = row["status"].get("import_ambiguities", {})
    if ambiguous:
        result["gaps"].append("ambiguous_imports")
        answer["import_ambiguities"] = {
            key: [p for p in paths if _within(project, p)][:5] for key, paths in sorted(ambiguous.items())[:5]
        }
    stale = row["status"]["stale"]
    answer["modified"] = None if stale is None else row["path"] in stale
    if stale is None:
        result["gaps"].append("worktree_not_compared")
    if args.section == "used-by":
        rows = []
        for edge in row["links"]["used_by"]:
            path, _, line = edge["where"].rpartition(":")
            if _within(project, path):
                rows.append(
                    {
                        "path": path,
                        "line": int(line),
                        "how": edge["how"],
                        "modified": None if stale is None else path in stale,
                    }
                )
        answer["used_by"] = _page(result, args, rows)
        result["gaps"].append("static_only")
    else:
        answer["purpose"] = _excerpt(row["purpose"]["text"])
    result["answer"] = answer


def _hint(path: Path | None, result: dict) -> dict:
    """Compare one optional MCP observation with the selected definition. Never merge its claims."""
    if path is None:
        return {"status": "not_requested"}
    try:
        hit = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {"status": "unavailable"}
    if not isinstance(hit, dict) or hit.get("tool") not in ("Graphify", "Serena"):
        return {"status": "unverified"}
    answer = result["answer"]
    if hit.get("unavailable"):
        status = "unavailable"
    elif not all(hit.get(k) for k in ("root", "project", "sha")):
        status = "unverified"
    elif (hit["root"], hit["project"]) != (result["root"], result["project"]):
        status = "conflict"
    elif hit["sha"] != result["sha"]:
        status = "stale"
    elif hit.get("kind") != "code" or hit.get("label") != "EXTRACTED":
        status = "unverified"
    elif any(k not in hit or hit[k] != answer[k] for k in ("id", "path", "line")):
        status = "conflict"
    else:
        status = "address_matched"
    return {"tool": hit["tool"], "status": status}


def _query(args: argparse.Namespace, result: dict) -> None:
    root = args.root.resolve(strict=True)
    if Path(_git(root, "rev-parse", "--show-toplevel")).resolve() != root:
        raise ValueError("--root must be the Git root, use --project for a subdirectory")
    project = _relative(args.project)
    folder = (root / project).resolve(strict=True)
    if (
        folder != root / project
        or not folder.is_dir()
        or Path(_git(folder, "rev-parse", "--show-toplevel")).resolve() != root
    ):
        raise ValueError("invalid subproject")
    head = _revision(root, "HEAD")
    result.update(
        version=version("innotech-klubok-trial"),
        root=str(root),
        project=project,
        import_roots=[],
        head=head,
        sha=None,
        source="worktree" if args.task else "git",
    )
    if args.task is not None:
        if args.ref or args.import_root or args.hint or args.section or args.cursor or args.limit:
            raise ValueError("task uses the current worktree only")
        _task(folder, args.task, result)
    else:
        if args.section != "used-by" and (args.cursor or args.limit):
            raise ValueError("--cursor and --limit require --section used-by")
        args.limit = args.limit or 5
        result["sha"] = _revision(root, args.ref or "HEAD")
        _code(root, args, result)
        result["mcp"] = _hint(args.hint, result)
        if args.hint and result["mcp"]["status"] != "address_matched":
            result["mcp"]["fallback"] = {
                "tool": "git show",
                "object": f"{result['sha']}:{result['answer']['path']}",
                "line": result["answer"]["line"],
            }
    if _revision(root, "HEAD") != head:
        raise ValueError("HEAD changed, retry")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--project", default=".", help="subdirectory of the Git root")
    query = parser.add_mutually_exclusive_group(required=True)
    query.add_argument("--symbol", help="project-relative file.py::Name or unique name at the root")
    query.add_argument("--file", help="project-relative source path")
    query.add_argument("--task", help="worktree PLAN#ID or plans/path.md#ID")
    parser.add_argument("--ref")
    parser.add_argument("--import-root", action="append", help="project-relative Python root")
    parser.add_argument("--section", choices=["used-by"])
    parser.add_argument("--limit", type=int, choices=range(1, 6))
    parser.add_argument("--cursor")
    parser.add_argument("--hint", type=Path, help="optional local JSON observation")
    result = {"schema": 1, "gaps": []}
    try:
        _query(parser.parse_args(), result)
    except PackageNotFoundError:
        result["error"] = "run this script with the installed Developer Tools Python"
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        result["error"] = str(exc)[:280]
    if "error" in result:
        result.pop("answer", None)
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 2 if "error" in result else 0


if __name__ == "__main__":
    raise SystemExit(main())
