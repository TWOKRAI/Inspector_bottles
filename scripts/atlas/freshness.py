"""Inputs and publication boundary for Atlas worktree data. No daemon or repository hooks."""

from __future__ import annotations

import hashlib
import json
import sys
import tempfile
from pathlib import Path

from scripts.atlas.adapters.plans import PLANS_PROGRESS
from scripts.atlas.build import code_fingerprint
from scripts.atlas.codemap import is_test
from scripts.atlas.reading import verify_root
from scripts.atlas.tree import AtlasError, git, git_z, resolve

FILES = ("atlas.html", "atlas-plans.json", "atlas-tests.json")
MANIFEST = "atlas-manifest.json"
_OUTPUTS = {"data/" + name for name in (*FILES, MANIFEST, "atlas-focus.bin")}


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def _tool_key():
    import markdown_it
    import yaml

    files = [
        PLANS_PROGRESS,
        PLANS_PROGRESS.parents[1] / "plans_ledger.py",
        Path(__file__).with_name("workspace.css"),
        Path(__file__).with_name("workspace.js"),
    ]
    return _digest(
        [
            sys.version,
            markdown_it.__version__,
            yaml.__version__,
            code_fingerprint(),
            *[hashlib.sha256(path.read_bytes()).hexdigest() for path in files],
        ]
    )


def inputs(root, head, tracked, entries, search):
    """Hash actual inputs even for skip-worktree, assume-unchanged and same-size edits."""
    verify_root(Path(git(root, "rev-parse", "--show-toplevel")).resolve(), root)
    flags = {entry[2:]: entry[0] for entry in entries}
    search.changed_paths = set(tracked) | {p for p, flag in flags.items() if flag == "?"}
    stages = git_z(root, "--no-optional-locks", "ls-files", "--stage", "-z")
    links = set()
    for entry in stages:
        mode, path = entry.split("\t", 1)
        if not mode.endswith(" 0"):
            raise AtlasError(f"atlas: unresolved Git conflict in {path}")
        if mode.startswith("120000 "):
            links.add(path)
    search.cache_tracked = any(p.casefold() == "data/atlas-focus.bin" and flag != "?" for p, flag in flags.items())
    search.paths = {p for p in flags if p.endswith((".py", ".md"))}
    search.untracked = {p for p in search.paths if flags[p] == "?"}
    search.unchecked = {p for p in search.paths if flags[p] not in ("H", "?")}
    # plans_progress discovers plans on disk, including ignored Markdown.
    paths = (set(flags) | set(tracked) | {"modules.yaml"}) - _OUTPUTS
    plans = root / "plans"
    if plans.resolve() != plans:
        raise AtlasError("atlas: linked plans directory")
    for item in plans.rglob("*"):
        if item.is_symlink() or item.is_junction():
            raise AtlasError("atlas: linked plan input")
        if item.suffix.lower() == ".md" or item.is_dir():
            paths.add(item.relative_to(root).as_posix())
    from scripts.atlas.modules import load_modules

    config = root / "modules.yaml"
    if config.resolve() != config:
        raise AtlasError("atlas: linked module configuration")
    # Module roots discover units on disk, including ignored __init__.py and README.
    modules = load_modules(config) if config.is_file() else []
    for row in modules:
        for doc in row.get("docs") or ():
            if (
                isinstance(doc, str)
                and doc.lower().endswith(".md")
                and not Path(doc).anchor
                and ".." not in Path(doc).parts
            ):
                paths.add(doc)
    tool = _tool_key()
    search.branch = git(root, "branch", "--show-current") or "(detached)"
    search.parts = {
        "checkout": _digest([str(root), head, search.branch]),
        "branches": _digest(git(root, "for-each-ref", "--format=%(refname) %(objectname)", "refs/heads/")),
        "generator": tool,
        "paths": _digest([(p, flags.get(p), p in links) for p in sorted(paths)]),
    }
    groups = {k: {} for k in ("plans", "documents", "tests", "modules", "python")}
    for rel in sorted(paths):
        if rel != "modules.yaml" and not rel.lower().endswith((".md", ".py")):
            continue
        path = root / rel
        if rel in links or path.resolve() != path:
            if rel == "modules.yaml" or rel.startswith("plans/"):
                raise AtlasError(f"atlas: linked input {rel}")
            stamp = "linked"
        else:
            stamp = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "absent"
        if rel in search.paths:
            search.changes[rel] = stamp
        if rel == "modules.yaml":
            kind = "modules"
        elif rel.lower().endswith(".md"):
            kind = "plans" if rel.startswith("plans/") else "documents"
        elif is_test(rel):
            kind = "tests"
        else:
            kind = "python"
        groups[kind][rel] = (stamp, rel in flags, rel in links)
    search.parts.update({k: _digest(v) for k, v in groups.items()})
    search.import_paths = {
        p for p, stamp in search.changes.items() if p.endswith(".py") and stamp not in ("absent", "linked")
    }
    search.parts["import_paths"] = _digest(sorted(search.import_paths))
    search.parts["modules"] = _digest([search.parts["modules"], modules])
    return _digest(search.parts)


def _targets(root):
    out = root / "data"
    targets = {name: out / name for name in (*FILES, MANIFEST)}
    if out.resolve() != out or any(p.resolve() != p or p.is_symlink() for p in targets.values()):
        raise AtlasError("atlas: unsafe output path")
    tracked = git_z(root, "ls-files", "--cached", "-z", "--", *(":(icase,literal)data/" + name for name in targets))
    if tracked:
        raise AtlasError(f"atlas: refusing tracked output {tracked[0]}")
    return targets


def saved(root):
    """Read each member once. The last published manifest commits the complete set."""
    targets = _targets(root)
    try:
        raw = targets[MANIFEST].read_bytes()
        manifest = json.loads(raw)
        recognized_manifest = manifest["snapshot"]["source"] == "worktree" and set(manifest["sha256"]) == set(FILES)
    except (FileNotFoundError, ValueError, TypeError, KeyError, RecursionError):
        recognized_manifest = False
    if not recognized_manifest:
        # Automatic recovery must not overwrite arbitrary pre-existing files.
        for name in FILES:
            if not targets[name].exists():
                continue
            with targets[name].open("rb") as stream:
                prefix = stream.read(4096)
            if name == "atlas.html":
                recognized = "<title>Атлас".encode() in prefix and b"Content-Security-Policy" in prefix
            else:
                try:
                    value = json.loads(targets[name].read_bytes())
                    recognized = value["snapshot"]["source"] == "worktree"
                except (ValueError, KeyError, TypeError):
                    recognized = False
            if not recognized:
                raise AtlasError(f"atlas: unrecognized existing output {name}, preserving it")
        if targets[MANIFEST].exists():
            if not any(targets[name].exists() for name in FILES):
                raise AtlasError("atlas: unrecognized manifest, preserving it")
            return "damaged", None, None
        return "missing", None, None
    try:
        if manifest["schema"] != 1:
            return "obsolete", None, None
        if not isinstance(manifest["snapshot"]["parts"], dict):
            return "damaged", None, None
        values = {}
        for name in FILES:
            content = targets[name].read_bytes()
            if hashlib.sha256(content).hexdigest() != manifest["sha256"][name]:
                return "damaged", None, None
            if name.endswith(".json"):
                values[name] = json.loads(content)
        data, catalog = values["atlas-plans.json"], values["atlas-tests.json"]
        if (
            targets[MANIFEST].read_bytes() != raw
            or data["schema"] != 2
            or data["snapshot"] != catalog["snapshot"]
            or data["snapshot"] != manifest["snapshot"]
        ):
            return "damaged", None, None
        return "verified", data, catalog
    except (FileNotFoundError, ValueError, TypeError, KeyError, RecursionError):
        return "damaged", None, None


def publish(root, snapshot, contents):
    targets = _targets(root)
    out = root / "data"
    out.mkdir(exist_ok=True)
    hashes = {k: hashlib.sha256(v).hexdigest() for k, v in contents.items()}
    manifest = json.dumps(dict(schema=1, snapshot=snapshot, sha256=hashes)).encode()
    with tempfile.TemporaryDirectory(dir=out, prefix=".atlas-") as directory:
        for name, content in {**contents, MANIFEST: manifest}.items():
            (Path(directory) / name).write_bytes(content)
        # A foreign file may have appeared since the (potentially long) extraction.
        saved(root)
        for name, target in targets.items():
            (Path(directory) / name).replace(target)
    state, data, _ = saved(root)
    if state != "verified" or data["snapshot"] != snapshot:
        raise AtlasError("atlas: concurrent publication, repeat query")


def inspect(root, capture):
    head = resolve(root, "HEAD")
    stamp, search = capture(root, head)
    state, data, catalog = saved(root)
    changed = []
    if data is not None:
        snapshot = data["snapshot"]
        changed = [key for key, value in search.parts.items() if snapshot["parts"].get(key) != value]
        state = "current" if not changed and snapshot["inputs"] == stamp else "stale"
    return (
        dict(
            status=state,
            current_head=head,
            branch=search.branch,
            inputs=stamp,
            changed=changed,
            snapshot=data["snapshot"] if data else None,
        ),
        data,
        catalog,
        search,
    )
