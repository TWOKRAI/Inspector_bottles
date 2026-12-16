"""Inspector journal profile for context. Never import a configured factory or merge recipe layers."""

from __future__ import annotations

import ast
import json
from hashlib import sha256
from pathlib import Path

import yaml
from yaml.events import AliasEvent

from scripts.atlas.adapters.recipes import _bindings, _line, _mapping, _RecipeGap, _string
from scripts.atlas.contracts import _walk_body
from scripts.atlas.modules import norm_path
from scripts.atlas.reading import _source, version_for
from scripts.atlas.tree import AtlasError

PORT = "Services/journal/interfaces.py::IJournalStorage"
_WIRING = "Services/journal/wiring.py"
_RESOLVER = "multiprocess_framework.modules.process_module.managers.observability_wiring"


def _canonical(value):
    """Same two spellings as resolve_factory, limited to static Python identifiers."""
    text = value.strip()
    module, _, attr = text.partition(":") if ":" in text else text.rpartition(".")
    if attr.isidentifier() and all(part.isidentifier() for part in module.split(".")):
        return f"{module}:{attr}"
    return None


def _definition(files, path, name):
    tree = ast.parse("\n".join(files.text(path)))
    bindings = list(_bindings(tree.body, name))
    if len(bindings) == 1 and isinstance(bindings[0], ast.FunctionDef) and not bindings[0].decorator_list:
        return bindings[0]
    return None


def _dispatch(fn):
    """Narrow supported shape. A different key, reassignment or nested call needs review."""
    if not fn.args.args or fn.args.args[0].arg != "spec" or list(_bindings(fn.body, "spec")):
        return None
    assignments = list(_bindings(fn.body, "factory_path"))
    if len(assignments) != 1 or assignments[0] not in fn.body:
        return None
    read = assignments[0]
    if ast.unparse(read) != "factory_path = spec.get('factory')":
        return None
    stores = list(_bindings(fn.body, "storage"))
    if len(stores) != 1 or stores[0] not in fn.body or not isinstance(stores[0], ast.Assign):
        return None
    call = stores[0].value
    if not isinstance(call, ast.Call) or ast.unparse(call.func) != "resolve_factory(factory_path)":
        return None
    if read.lineno >= call.lineno or ast.unparse(fn.body[-1]) != "return storage":
        return None
    if any(isinstance(n, (ast.Raise, ast.Return)) and n.lineno < call.lineno for n in fn.body):
        return None
    return call


def _chain(files, paths, emit):
    """Follow the local import at the dispatch site, not every occurrence of resolve_factory."""
    if _WIRING not in paths:
        return False
    try:
        fn = _definition(files, _WIRING, "_build_storage")
        if not fn or not (call := _dispatch(fn)):
            return False
        imports = list(_bindings(fn.body, "resolve_factory"))
        if len(imports) != 1 or not isinstance(imports[0], ast.ImportFrom) or imports[0].level:
            return False
        imp = imports[0]
        if imp.module != _RESOLVER or imp.lineno >= call.lineno or len(imp.names) != 1:
            return False
        if imp.names[0].name != "resolve_factory" or imp.names[0].asname:
            return False
        path = imp.module.replace(".", "/") + ".py"
        if path not in paths or not (resolver := _definition(files, path, "resolve_factory")):
            return False
        links = []
        for owner, callee, argument in [
            ("make_journal_sink", "_build_sink", "config"),
            ("_build_sink", "_build_storage", "spec"),
        ]:
            source = _definition(files, _WIRING, owner)
            if not source or list(_bindings(source.body, callee)):
                return False
            if owner == "_build_sink":
                reads = list(_bindings(source.body, "storages_raw"))
                if len(reads) != 1 or ast.unparse(reads[0]) != "storages_raw = config.get('storages')":
                    return False
            site = next(
                (
                    node
                    for node in _walk_body(source)
                    if isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Name)
                    and node.func.id == callee
                    and node.args
                    and isinstance(node.args[0], ast.Name)
                    and node.args[0].id == argument
                ),
                None,
            )
            if not site:
                return False
            links.append((site.lineno, f"{owner} → {callee}"))
        emit("dispatch", _WIRING, call.lineno, "_build_storage · spec.factory → " + ast.unparse(call.func))
        emit("resolver", path, resolver.lineno, imp.module + ":resolve_factory")
        for line, label in links:
            emit("wiring?", _WIRING, line, label)
        return True
    except (OSError, UnicodeError, SyntaxError, AtlasError):
        return False


def _documents(raw):
    alias = next((e for e in yaml.parse(raw, Loader=yaml.SafeLoader) if isinstance(e, AliasEvent)), None)
    if alias:
        raise _RecipeGap("yaml_alias_unsupported", alias, "documents")
    section = _mapping(yaml.compose(raw, Loader=yaml.SafeLoader), "root")
    if "observability" in section:
        obs = _mapping(section["observability"], "observability")
        section = _mapping(obs.get("documents"), "documents")
    # Check keys before a YAML-to-dict conversion can silently discard the first value.
    pending = list(section.values())
    while pending:
        node = pending.pop()
        if isinstance(node, yaml.MappingNode):
            pending.extend(_mapping(node, "documents").values())
        elif isinstance(node, yaml.SequenceNode):
            pending.extend(node.value)
    return section


def _section(raw):
    section = _documents(raw)
    sink = _string(section.get("factory"), "factory")
    if _canonical(sink) != "Services.journal.wiring:make_journal_sink":
        raise _RecipeGap("other_sink", section["factory"], "factory")
    cfg = _mapping(section.get("config"), "config")
    stores = _mapping(cfg.get("storages"), "storages")
    default = _string(cfg.get("default_storage"), "default_storage")
    if default not in stores:
        raise _RecipeGap("invalid_default", cfg["default_storage"], "default_storage")
    result = {}
    for name, node in stores.items():
        try:
            entry = _mapping(node, name)
            factory = _canonical(_string(entry.get("factory"), "factory"))
        except _RecipeGap as exc:
            if exc.details["reason"] == "duplicate_yaml_key":
                raise
            factory = None
        result[name] = (factory, _line(entry["factory"] if factory else node))
    return default, result


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("ambiguous report")
    return dict(pairs)


def _local(path):
    path = Path(path)
    if not path.is_file() or path.stat().st_size > 4_000_000:
        raise ValueError
    return path.read_bytes()


def _reported_stores(config):
    default, stores = config.get("default_storage"), config.get("storages")
    if not isinstance(stores, dict) or not isinstance(default, str) or default not in stores:
        return None, {}
    result = {}
    for name, spec in stores.items():
        if not name.strip() or not name.isprintable():
            return None, {}
        factory = spec.get("factory") if isinstance(spec, dict) else None
        result[name] = (_canonical(factory) if isinstance(factory, str) else None, None)
    return default, result


def _resolution(paths, raw, identity, info, read=_local):
    """Compare an explicit local policy report. Never follow references supplied by a report."""
    recipe, report = map(read, paths)
    info.update(recipe_sha256=sha256(recipe).hexdigest(), report_sha256=sha256(report).hexdigest())
    record = json.loads(report, object_pairs_hook=_unique)
    expected = dict(identity, recipe_sha256=info["recipe_sha256"])
    if (
        not isinstance(record, dict)
        or record.get("schema") != "atlas.journal-resolution.v1"
        or not all(isinstance(record.get(k), str) and record[k].strip() for k in (*expected, "resolved_sha256"))
        or not isinstance(section := record.get("resolved"), dict)
    ):
        raise ValueError
    digest = sha256(json.dumps(section, sort_keys=True, allow_nan=False).encode()).hexdigest()
    if any(record[k] != value for k, value in {**expected, "resolved_sha256": digest}.items()):
        info["status"] = "snapshot_mismatch"
        raise ValueError
    # A report covers resolve_journal_config(L1, recipe) with a real recipe section, not other overlays.
    sink = "Services.journal.wiring:make_journal_sink"
    app = _documents(raw)
    _mapping(app.get("config"), "config")
    _documents(recipe)
    if _string(app.get("factory"), "factory") != sink or section.get("factory") != sink:
        raise ValueError
    config = section.get("config")
    if not isinstance(config, dict) or not isinstance(fallback := config.get("l1_fallback"), dict):
        raise ValueError
    if "l1_fallback" in fallback or "rejected_overrides" in fallback:
        raise ValueError
    rejected = config.get("rejected_overrides", [])
    if not isinstance(rejected, list):
        raise ValueError
    for row in rejected:
        if (
            not isinstance(row, dict)
            or set(row) != {"journal", "field", "layer", "kind"}
            or not all(isinstance(v, str) and v.isprintable() for v in row.values())
            or row["layer"] != "recipe"
            or row["kind"] not in ("lower", "disable", "unprotect", "invalid")
            or row["field"] == "build"
        ):
            raise ValueError
    info.update(
        status="reported_match",
        resolved_sha256=digest,
        rejected_count=len(rejected),
        rejected_overrides=rejected[:8],
    )
    return config, fallback


def _observation(path, identity, choices, read):
    """One explicit, local report for one instance. Never infer a live or successful run."""
    if path is None:
        return {"status": "not_observed"}
    try:
        record = json.loads(read(path), object_pairs_hook=_unique)
        keys = (*identity, "instance", "run_id", "storage", "factory", "implementation", "protocol")
        if "resolution_sha256" in identity:
            keys += ("branch",)
        if not isinstance(record, dict) or not all(isinstance(record.get(k), str) and record[k].strip() for k in keys):
            raise ValueError
        if "resolution_sha256" not in identity and ("resolution_sha256" in record or "branch" in record):
            return {"status": "snapshot_mismatch"}
        if any(not record[k].isprintable() for k in keys):
            raise ValueError
    except (OSError, ValueError, RecursionError):
        return {"status": "invalid_report"}
    fields = {k: record[k] for k in keys}
    choices = choices.get(fields.get("branch"), {})
    if any(fields[k] != value for k, value in identity.items()):
        status = "snapshot_mismatch"
    elif fields["storage"] not in choices:
        status = "unverified"
    else:
        expected = choices[fields["storage"]]
        actual = (_canonical(fields["factory"]), fields["implementation"])
        status = "reported_match" if expected == actual else "conflict"
    return dict(fields, status=status)


def selection(args, files, search, groups):
    external = []

    def capture(path):
        contents = _local(path)
        external.append((path, sha256(contents).digest()))
        return contents

    def emit(kind, path, line, label, **fields):
        source = f"{path}:{line}"
        groups[kind].append(dict(kind=kind, source=source, read=files.address(source), label=label, **fields))

    def select(stores, branch=None):
        choices = {}
        ambiguous = False
        for name, (factory, line) in stores.items():
            matches = [r for r in groups["factory?"] if r.get("contract") == PORT and r.get("factory") == factory]
            row = dict(kind="storage", storage=name, status="unknown", factory=factory)
            if len(matches) > 1:
                ambiguous = True
                row["status"] = "ambiguous"
            elif matches and dispatch and factory:
                match = matches[0]
                target = match["returns"]
                module, _, attr = factory.partition(":")
                source = match["source"].rsplit(":", 1)[0]
                if (
                    target != "Services.journal.interfaces.IJournalStorage"
                    and module.replace(".", "/") + "/__init__.py" not in search.paths
                    and _definition(files, source, attr)
                ):
                    choices[name] = (factory, target)
                    row.update(status="configured", implementation_candidate=target, factory_read=match["read"])
            row["label"] = f"{name} [{row['status']}] {factory or '?'}"
            if name in choices:
                row["label"] += f" → {target} (annotation) · {match['read']}"
            if branch:
                part = "/l1_fallback" if branch == "l1_fallback" else ""
                key = name.replace("~", "~0").replace("/", "~1")
                row.update(branch=branch, source=f"report#/resolved/config{part}/storages/{key}")
            else:
                source = f"{path}:{line}"
                row.update(source=source, read=files.address(source))
            groups["storage"].append(row)
        if ambiguous:
            return "ambiguous", choices
        if not choices:
            return "unknown", choices
        return ("configured" if len(choices) == len(stores) else "partial"), choices

    dispatch = _chain(files, search.paths, emit)
    policy = "Services/journal/policy.py"
    if policy in search.paths:
        try:
            if definition := _definition(files, policy, "resolve_journal_config"):
                emit("wiring?", policy, definition.lineno, "resolve_journal_config · recipe and protected overrides")
        except (OSError, UnicodeError, SyntaxError, AtlasError):
            pass
    result = dict(status="unknown", dispatch_found=dispatch, observation={"status": "not_observed"})
    if not args.journal_config:
        if args.journal_resolution:
            raise AtlasError("atlas context: --journal-resolution requires --journal-config")
        if args.observation:
            raise AtlasError("atlas context: --observation requires --journal-config")
        return dict(result, reason="supply --journal-config")
    path = norm_path(args.journal_config, files.root)
    if not path.lower().endswith((".yaml", ".yml")):
        raise AtlasError("atlas context: expected journal YAML")
    raw = _source(files.root, path)
    digest = sha256(raw).hexdigest()
    files.versions[path] = version_for(files.root, files.head, path, digest)
    result.update(config=path, config_sha256=digest, python=search.parts["python"])
    identity = dict(project=files.root.name, sha=files.head, python=result["python"], config_sha256=digest)
    choices = {}
    branch = None
    try:
        if args.journal_resolution:
            branch = "resolved"
            info = result["resolution"] = {"status": "invalid_report"}
            config, fallback = _resolution(args.journal_resolution, raw, identity, info, capture)
            identity["resolution_sha256"] = info["report_sha256"]
            default, stores = _reported_stores(config)
            info["fallback_default_storage"], backup = _reported_stores(fallback)
        else:
            default, stores = _section(raw)
        result.update(default_storage=default, storages=len(stores))
        result["status"], choices[branch] = select(stores, branch)
        if branch:
            info["fallback"], choices["l1_fallback"] = select(backup, "l1_fallback")
    except _RecipeGap as exc:
        # Never retain a choice from a partially processed ambiguous section.
        groups["storage"].clear()
        choices.clear()
        reason = exc.details["reason"]
        result.update(reason=reason, line=exc.details["line"])
        if reason == "duplicate_yaml_key":
            result["status"] = "ambiguous"
    except (yaml.YAMLError, OSError, ValueError, RecursionError):
        result["reason"] = info["status"] if branch else "invalid_yaml"
    if branch and not choices and args.observation:
        result["observation"] = {"status": "unverified"}
    else:
        result["observation"] = _observation(args.observation, identity, choices, capture)
    try:
        if any(sha256(_local(item)).digest() != stamp for item, stamp in external):
            raise AtlasError("atlas context: journal report inputs changed, retry")
    except (OSError, ValueError) as exc:
        raise AtlasError("atlas context: journal report inputs unavailable, retry") from exc
    if raw != _source(files.root, path):
        raise AtlasError("atlas context: journal config changed, retry")
    return result
