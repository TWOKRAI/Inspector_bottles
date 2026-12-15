"""Адаптер `commits`: узлы commit, рёбра refs/implements/touches/done_by, находки DONE_* и REF_* (Tasks 1.3b, 1.3c).

Purpose: узлы commit — коммиты сборки (first-parent, коммиты PR сверх main-ref, цели хешей DONE) и коммиты
    без слияний с трейлером Refs/Task (любое значение). Рёбра
    refs/implements и находки REF_* берутся из трейлеров Refs/Task (regex по %B; токен `plans/…` начинается
    в начале значения или после пробела , ; ( ) всех предков сборки без слияний (`rev-list --no-merges`),
    в том числе коммитов без узла; коммиты-слияния трейлеров не дают. Служебные имена plans/ (константа
    _SERVICE_NAMES, зеркало plans_progress.is_service_name) не считаются планами в дереве коммита.
    Модули по путям (touches) и done_by из строк DONE планов — только для узлов сборки (не для добавленных трейлерных).
Public API: CommitsAdapter, commit_details, decision_sources, read_objects.
Stability: lite
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path, PurePosixPath

from scripts.atlas.adapters.modules import modules_for
from scripts.atlas.adapters.plans import adapter_version, plan_slug, plans_for
from scripts.atlas.modules import resolve as resolve_module
from scripts.atlas.schema import AdapterOutput, BuildContext, Edge, Finding, Node
from scripts.atlas.tree import AtlasError, Tree, git, resolve, run_git

__all__ = ["CommitsAdapter", "commit_details", "decision_sources", "read_objects"]

_REFS = re.compile(r"^Refs:[ \t]*(\S.*?)[ \t\r]*$", re.M)
_TASK = re.compile(r"^Task:[ \t]*(\S.*?)[ \t\r]*$", re.M)
_DATE_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}_")
_QUARTER_PREFIX = re.compile(r"^\d{4}-Q[1-4]/")
_TOKEN = re.compile(r"(?:^|(?<=[\s,;(]))plans/[^\s,;)]+")
_SHA = re.compile(r"^[0-9a-f]{40}$")
_FULL_OBJECT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", re.IGNORECASE | re.ASCII)
_TRAILER = re.compile(r"([A-Z][A-Za-z-]*):[ \t]*(.*)")
_DECISION_ID = re.compile(r"ADR-[A-Z][A-Z0-9]*-[0-9]+")
_DECISION_HEADING = re.compile(r"^ {0,3}#{2,3}[ \t]+(" + _DECISION_ID.pattern + r")(?=$|[ \t:])")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_SERVICE_NAMES = frozenset({"queue", "_archive", "QUEUE.md", "README.md"})
_RESULT = re.compile(r"\.result-.+\.md$")
_FAIL = "atlas: git {} failed: {}"


def _lines(root: object, *args: str) -> list[str]:
    return git(root, *args).splitlines()  # type: ignore[arg-type]


def _stdout(root: object, args: tuple[str, ...], stdin: str) -> bytes:
    proc = run_git(root, *args, input=stdin.encode("utf-8"))  # type: ignore[arg-type]
    if proc.returncode != 0:
        raise AtlasError(_FAIL.format(" ".join(args), proc.stderr.decode("utf-8", "replace").strip()))
    return proc.stdout


def _source_name(value: str) -> str:
    rest = value[len("plans/") :].removeprefix("_archive/")
    if value.startswith("plans/_archive/"):
        rest = _QUARTER_PREFIX.sub("", rest)
    return rest.split("/", 1)[0].removesuffix(".md")


def _resolve_hashes(root: object, hashes: list[str]) -> dict[str, str]:
    """Хеш как написан -> полный SHA коммита или причина отказа (`missing`/`ambiguous`); один вызов cat-file."""
    if not hashes:
        return {}
    lines = _batch_check(root, [x for h in hashes for x in (h, f"{h}^{{commit}}")])
    result: dict[str, str] = {}
    for hash_, bare, full in zip(hashes, lines[0::2], lines[1::2]):
        parts = full.split(" ")
        ok = len(parts) == 3 and parts[1] == "commit" and _SHA.match(parts[0]) is not None
        result[hash_] = parts[0] if ok else ("ambiguous" if bare.endswith(" ambiguous") else "missing")
    return result


def _batch_check(root: object, queries: list[str]) -> list[str]:
    """Ответы одного `cat-file --batch-check` по одному на строку запроса (по позиции)."""
    out = _stdout(root, ("cat-file", "--batch-check"), "".join(f"{q}\n" for q in queries))
    return out.decode("utf-8", "replace").splitlines()


def _is_service_name(name: str) -> bool:
    """Служебное имя в `plans/` (не план). Дубль правила plans_progress.is_service_name: plans_progress для атласа —
    источник данных через --json, а не донор кода; синхронность с ним проверяет тест."""
    return name.startswith(".") or name in _SERVICE_NAMES or bool(_RESULT.search(name))


def _plans_in_tree(root: object, sha: str) -> set[str]:
    """slug планов в `plans/` и `plans/_archive/` дерева коммита (имя без каталога, `.md` и даты)."""
    raw = _stdout(root, ("ls-tree", "-z", "--name-only", sha, "plans/", "plans/_archive/"), "")
    names = (n.decode("utf-8", "replace").rsplit("/", 1)[-1] for n in raw.split(b"\0") if n)
    return {_DATE_PREFIX.sub("", n.removesuffix(".md")) for n in names if not _is_service_name(n)}


def _meta(root: object, shas: list[str]) -> dict[str, tuple[int, str]]:
    """SHA -> (время %ct, полное сообщение %B) через один `git log --no-walk=unsorted --stdin`."""
    raw = _stdout(
        root, ("log", "--no-walk=unsorted", "--stdin", "-z", "--format=%H%x00%ct%x00%B"), "\n".join(shas) + "\n"
    )
    meta: dict[str, tuple[int, str]] = {}
    fields = iter(raw.decode("utf-8", "replace").removesuffix("\0").split("\0"))
    for sha, ts, message in zip(fields, fields, fields, strict=True):
        meta[sha] = (int(ts), message)
    return meta


def _commit_message_details(message: str) -> dict:
    lines = message.strip().splitlines()
    first_blank = next((i for i, line in enumerate(lines) if not line.strip()), len(lines))
    trailers: dict[str, list[str]] = defaultdict(list)
    if first_blank < len(lines):
        last_blank = max(i for i, line in enumerate(lines) if not line.strip())
        key = ""
        for line in lines[last_blank + 1 :]:
            if match := _TRAILER.fullmatch(line):
                key, value = match.groups()
                trailers[key].append(value.strip())
            elif key and line.startswith((" ", "\t")):
                trailers[key][-1] += " " + line.strip()
            else:
                trailers.clear()
                break
    return {
        "subject": " ".join(line.strip() for line in lines[:first_blank]),
        "why": [value for value in trailers["Why"] if value],
        "tested": [value for value in trailers["Tested"] if value],
        "decisions": list(dict.fromkeys(value for value in trailers["Decision"] if _DECISION_ID.fullmatch(value))),
        "task_trailers": _TASK.findall(message),
        "ref_trailers": _REFS.findall(message),
    }


def read_objects(root: Path, oids: list[str], kind: str) -> dict[str, bytes]:
    """Read the specified type of Git objects by full ID in one batch, omitting missing objects."""
    requested = [oid for oid in dict.fromkeys(oids) if _FULL_OBJECT_ID.fullmatch(oid)]
    if not requested:
        return {}
    raw = _stdout(root, ("--no-replace-objects", "cat-file", "--batch"), "\n".join(requested) + "\n")
    expected_kind = kind.encode("ascii")
    result: dict[str, bytes] = {}
    position = 0
    try:
        for requested_oid in requested:
            end = raw.index(b"\n", position)
            header = raw[position:end]
            position = end + 1
            if header.endswith((b" missing", b" ambiguous")):
                continue
            oid, object_kind, size = header.split(b" ")
            end = position + int(size)
            if raw[end : end + 1] != b"\n":
                raise ValueError
            if oid == requested_oid.lower().encode("ascii") and object_kind == expected_kind:
                result[requested_oid] = raw[position:end]
            position = end + 1
    except ValueError:
        raise AtlasError("atlas: malformed git cat-file response") from None
    return result


def commit_details(root: Path, shas: list[str]) -> dict[str, dict]:
    """Read requested ordinary commits in one Git batch, omitting unknown SHA, other objects and merges."""
    result: dict[str, dict] = {}
    for sha, content in read_objects(root, shas, "commit").items():
        headers, _, message = content.partition(b"\n\n")
        if sum(line.startswith(b"parent ") for line in headers.split(b"\n")) <= 1:
            result[sha] = _commit_message_details(message.decode("utf-8", "replace"))
    return result


def decision_sources(tree: Tree, ids: list[str]) -> dict[str, list[dict]]:
    """Find every matching ADR heading in DECISIONS.md blobs of the supplied revision."""
    result: dict[str, list[dict]] = {adr_id: [] for adr_id in ids}
    if not result:
        return result
    paths = sorted(path for path in tree.oids() if PurePosixPath(path).name == "DECISIONS.md" and "\n" not in path)
    for path, blob in tree.read_many(paths).items():
        if blob is None:
            continue
        fence = ""
        comment = False
        for number, line in enumerate(blob.decode("utf-8-sig", "replace").split("\n"), 1):
            line = line.rstrip("\r")
            if comment or (not fence and line.lstrip().startswith("<!--")):
                comment = "-->" not in line
                continue
            if marker := _FENCE.match(line):
                delimiter, tail = marker.groups()
                if not fence:
                    fence = delimiter
                elif delimiter.startswith(fence) and not tail.strip():
                    fence = ""
                continue
            if not fence and (heading := _DECISION_HEADING.match(line)) and heading[1] in result:
                result[heading[1]].append({"path": path, "line": number})
    return result


def _paths(root: object, shas: list[str]) -> dict[str, list[str]]:
    """SHA -> пути диффа против первого родителя (оба пути при переименовании не нужны: --no-renames)."""
    args = ("log", "--no-walk=unsorted", "--stdin", "-m", "--first-parent", "--no-renames", "--name-only", "-z")
    raw = _stdout(root, (*args, "--format=%x01%H"), "\n".join(shas) + "\n")
    paths: dict[str, list[str]] = defaultdict(list)
    current, fresh = "", False
    for token in raw.split(b"\0"):
        text = token.decode("utf-8", "replace")
        if text.startswith("\x01"):
            current, fresh = text[1:], True
        elif text:
            paths[current].append(text.lstrip("\n") if fresh else text)
            fresh = False
    return paths


_PLACE = {
    ("Refs", "missing"): "Refs: путь {x} не найден ни в дереве сборки, ни в дереве коммита",
    ("Refs", "moved"): "Refs: путь {x} есть в дереве коммита, но не в дереве сборки (перенос или архив)",
    ("Task", "missing"): "Task: план {x} не найден ни в дереве сборки, ни в дереве коммита",
    ("Task", "moved"): "Task: план {x} есть в дереве коммита, но не в дереве сборки (перенос или архив)",
}


def _ref_paths(
    root: object,
    build: str,
    tokens: dict[str, list[str]],
) -> tuple[set[str], set[tuple[str, str]]]:
    distinct = sorted({t for ts in tokens.values() for t in ts})
    pairs = [(s, t) for s, refs in tokens.items() for t in refs]
    answers = _batch_check(root, [f"{build}:{t}" for t in distinct] + [f"{s}:{t}" for s, t in pairs])
    in_build = {t for t, a in zip(distinct, answers) if not a.endswith(" missing")}
    in_commit = {pair for pair, a in zip(pairs, answers[len(distinct) :]) if not a.endswith(" missing")}
    return in_build, in_commit


def _ref_findings(
    root: object,
    tokens: dict[str, list[str]],
    values: dict[str, list[tuple[str, str]]],
    slugs: set[str],
    tasks: set[str],
    in_build: set[str],
    in_commit: set[tuple[str, str]],
) -> list[Finding]:
    """REF_TO_MISSING (blocking) / REF_MOVED (info) по путям Refs и значениям Task."""

    def make(sha: str, kind: str, state: str, detail: str, subject: str) -> Finding:
        code, level = ("REF_MOVED", "info") if state == "moved" else ("REF_TO_MISSING", "blocking")
        return Finding(code, level, f"commit:{sha}", detail, _PLACE[(kind, state)].format(x=subject), sha)

    found: list[Finding] = []
    for s, refs in tokens.items():
        for t in refs:
            if t not in in_build:
                found.append(make(s, "Refs", "moved" if (s, t) in in_commit else "missing", t, t))
        local: set[str] | None = None
        for value, resolved in values[s]:
            slug, _, tid = resolved.partition("#")
            if slug in slugs:
                if resolved not in tasks:
                    msg = f"Task: в плане {slug} нет задачи {tid}"
                    found.append(Finding("REF_TO_MISSING", "blocking", f"commit:{s}", value, msg, s))
                continue
            if slug.startswith("plans/"):
                present = not _batch_check(root, [f"{s}:{slug}"])[0].endswith(" missing")
            else:
                local = _plans_in_tree(root, s) if local is None else local
                present = slug in local
            found.append(make(s, "Task", "moved" if present else "missing", value, slug))
    return found


class CommitsAdapter:
    name = "commits"
    _BASE = 5

    @property
    def version(self) -> int:
        return adapter_version(self._BASE)

    def collect(self, ctx: BuildContext) -> AdapterOutput:
        root, sha = ctx.tree.root, ctx.tree.ref
        try:
            tip = resolve(root, ctx.main_ref)
        except AtlasError:
            raise AtlasError("atlas: main ref not found") from None
        if git(root, "rev-parse", "--is-shallow-repository") == "true":
            raise AtlasError("atlas: shallow clone — commits need full history; run: git fetch --unshallow")

        order = dict.fromkeys(_lines(root, "rev-list", "--first-parent", sha))
        order.update(dict.fromkeys(_lines(root, "rev-list", sha, "--not", tip)))
        out = AdapterOutput()

        plans, _ = plans_for(ctx.tree)
        tasks = {f"{pid}#{t['id']}": (t.get("source", plan["path"]), t) for pid, plan in plans for t in plan["tasks"]}
        by_slug: dict[str, list[str]] = defaultdict(list)
        by_path: dict[str, str] = {}
        path_of = {}
        task_aliases = {}
        for pid, plan in plans:
            path = plan["path"]
            path_of[pid] = path
            by_slug[plan_slug(path)].append(pid)
            by_path[path] = pid
            if path.endswith("/plan.md"):
                by_path[path.removesuffix("/plan.md")] = pid
            if companion := plan.get("companion"):
                by_path[companion] = pid
            for alias, (tid, _) in plan["task_aliases"].items():
                task_aliases[f"{pid}#{alias}"] = f"{pid}#{tid}"

        def candidate(key: str, short: str, sha: str, value: str) -> str | None:
            if key in by_path:
                return by_path[key]
            candidates = by_slug.get(short, [])
            if len(candidates) > 1:
                message = f"Ссылка {value} неоднозначна: {', '.join(candidates)}"
                out.findings.append(Finding("REF_AMBIGUOUS", "warning", f"commit:{sha}", value, message, sha))
                return None
            return candidates[0] if candidates else key

        done = {tid: (path, (t.get("ref") or "").strip()) for tid, (path, t) in tasks.items() if t["status"] == "done"}
        hashes = _resolve_hashes(root, sorted({ref for _, ref in done.values() if ref}))
        order.update(dict.fromkeys(s for s in hashes.values() if _SHA.match(s)))
        ancestors = set(_lines(root, "rev-list", sha)) if any(_SHA.match(s) for s in hashes.values()) else set()

        shas = list(order)
        authors = _lines(root, "rev-list", "--no-merges", sha)  # трейлеры: все предки без слияний
        meta = _meta(root, list(dict.fromkeys([*shas, *authors])))
        trailered = [s for s in authors if s not in order and (_REFS.search(meta[s][1]) or _TASK.search(meta[s][1]))]
        out.nodes = [Node("commit", s, None, None, meta[s][0]) for s in [*shas, *trailered]]

        implements: dict[str, list[str]] = defaultdict(list)  # ID задачи реестра -> SHA коммитов
        tokens: dict[str, list[str]] = {}  # SHA -> токены `plans/…` из Refs, без повторов
        values: dict[str, list[tuple[str, str]]] = {}  # SHA -> исходный и разрешённый адреса Task
        for s in authors:
            found = (t.rstrip(".") for v in _REFS.findall(meta[s][1]) for t in _TOKEN.findall(v))
            tokens[s] = list(dict.fromkeys(found))
        in_build, in_commit = _ref_paths(root, sha, tokens)
        for s in authors:
            refs = set()
            for token in tokens[s]:
                if not token.endswith(".md"):
                    continue
                if token in by_path:
                    refs.add(by_path[token])
                    continue
                owner = next((by_path[str(p)] for p in PurePosixPath(token).parents if str(p) in by_path), None)
                if owner:
                    refs.add(owner)
                    continue
                name = _source_name(token)
                short = _DATE_PREFIX.sub("", name)
                pid = candidate(short, short, s, token)
                if pid is None:
                    continue
                current = path_of.get(pid)
                if current and name != _source_name(current):
                    # Старые недатированные планы получали дату при архивировании.
                    if name != short or not current.startswith("plans/_archive/"):
                        refs.add(token)
                        continue
                refs.add(pid)
            out.edges.extend(Edge("refs", f"commit:{s}", f"plan:{pid}", "trailer:Refs") for pid in sorted(refs))
            values[s] = []
            for value in dict.fromkeys(_TASK.findall(meta[s][1])):
                slug_part, sep, id_part = value.partition("#")
                if sep and slug_part and id_part:
                    short = "" if slug_part.startswith("plans/") else slug_part
                    if (pid := candidate(slug_part, short, s, value)) is None:
                        continue
                    target = f"{pid}#{id_part}"
                    resolved = task_aliases.get(target, target)
                    if s not in implements[resolved]:
                        out.edges.append(Edge("implements", f"commit:{s}", f"task:{resolved}", "trailer:Task"))
                        implements[resolved].append(s)
                    values[s].append((value, resolved))
        out.findings.extend(
            _ref_findings(root, tokens, values, {pid for pid, _ in plans}, set(tasks), in_build, in_commit)
        )

        modules = modules_for(ctx.tree)
        paths = _paths(root, shas)
        module_of: dict[str, str] = {}
        for s in shas:
            for p in paths.get(s, []):
                module_of.setdefault(p, resolve_module(p, modules))
            for module in sorted({module_of[p] for p in paths.get(s, [])}):
                out.edges.append(Edge("touches", f"commit:{s}", f"module:{module}", "path"))

        for tid, (path, ref) in done.items():
            if not ref:
                if tid not in implements:
                    out.findings.append(
                        Finding(
                            "DONE_WITHOUT_COMMIT", "info", f"task:{tid}", "", f"Задача {tid} done без коммита", path
                        )
                    )
                continue
            found = hashes[ref]
            target = found if _SHA.match(found) else None
            if target is not None:
                out.edges.append(Edge("done_by", f"task:{tid}", f"commit:{target}", "plan-line"))
            if target is None or target not in ancestors:
                reasons = {"missing": "не найден", "ambiguous": "неоднозначен"}
                reason = reasons.get(found, "не предок ревизии сборки")
                msg = f"Хеш в строке DONE задачи {tid}: коммит {reason}"
                out.findings.append(Finding("DONE_HASH_NOT_IN_MAIN", "blocking", f"task:{tid}", ref, msg, path))

        for tid, commits in implements.items():
            if tid in tasks and tid not in done:
                msg = f"Коммит назван в Task: для задачи {tid}, но она не в статусе done"
                out.findings.append(Finding("COMMIT_WITHOUT_DONE", "info", f"task:{tid}", "", msg, min(commits)))
        return out
