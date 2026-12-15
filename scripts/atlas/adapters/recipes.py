"""Явные связи портов одного YAML-рецепта и их объявления в Git-снимке."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from functools import cache

import yaml
from yaml.events import AliasEvent
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

from scripts.atlas.scan import ImportIndex, ImportRec
from scripts.atlas.tree import Tree

__all__ = ["recipe_graph"]

_YAML_TAG = "tag:yaml.org,2002:"
_PORT_MODULE = "multiprocess_framework.modules.process_module.plugins"


class _RecipeGap(ValueError):
    def __init__(self, reason: str, node: Node | None, field: str):
        self.details = {"reason": reason, "line": _line(node), "field": field}


def _line(node: Node | None) -> int:
    return node.start_mark.line + 1 if node is not None else 1


def _mapping(node: Node | None, field: str) -> dict[str, Node]:
    if not isinstance(node, MappingNode) or node.tag != _YAML_TAG + "map":
        raise _RecipeGap("expected_mapping", node, field)
    entries: dict[str, Node] = {}
    for key, value in node.value:
        name = _string(key, field)
        if name in entries:
            raise _RecipeGap("duplicate_yaml_key", key, name)
        entries[name] = value
    return entries


def _sequence(node: Node | None, field: str) -> list[Node]:
    if not isinstance(node, SequenceNode) or node.tag != _YAML_TAG + "seq":
        raise _RecipeGap("expected_sequence", node, field)
    return node.value


def _string(node: Node | None, field: str) -> str:
    if not isinstance(node, ScalarNode) or node.tag != _YAML_TAG + "str" or not node.value.strip():
        raise _RecipeGap("expected_string", node, field)
    return node.value


def _endpoint(node: Node | None, field: str) -> str:
    name = _string(node, field)
    parts = name.split(".")
    if len(parts) != 3 or any(not part or part != part.strip() for part in parts):
        raise _RecipeGap("invalid_wire_endpoint", node, field)
    return name


def _named_entries(sequence: list[Node], field: str) -> dict[str, dict[str, Node] | None]:
    entries: dict[str, dict[str, Node] | None] = {}
    for node in sequence:
        entry = _mapping(node, field)
        name = _string(entry.get(field), field)
        entries[name] = None if name in entries else entry
    return entries


def _writes(node: ast.AST, name: str, owner: str | None) -> bool:
    if not isinstance(node, ast.Name | ast.Attribute | ast.Subscript) or not isinstance(node.ctx, ast.Store | ast.Del):
        return False
    while isinstance(node, ast.Subscript):
        node = node.value
    if owner is None:
        return isinstance(node, ast.Name) and node.id == name
    return (
        isinstance(node, ast.Attribute)
        and node.attr == name
        and isinstance(node.value, ast.Name)
        and node.value.id == owner
    )


def _bindings(body: list[ast.stmt], name: str, *, owner: str | None = None) -> Iterator[ast.stmt]:
    """Найти привязки и записи в имя или атрибут класса в пределах блока."""
    for stmt in body:
        pending: list[ast.AST] = [stmt]
        while pending:
            node = pending.pop()
            if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
                binds = owner is None and node.name == name
            elif isinstance(node, ast.Import | ast.ImportFrom):
                binds = owner is None and any(
                    (alias.asname or alias.name.split(".")[0]) in {name, "*"} for alias in node.names
                )
            elif isinstance(node, ast.Lambda | ast.ListComp | ast.SetComp | ast.DictComp | ast.GeneratorExp):
                continue
            else:
                binds = _writes(node, name, owner)
                pending.extend(ast.iter_child_nodes(node))
            if binds:
                yield stmt
                break


def _bound_port(call: ast.Call, module: ast.Module, cls: ast.ClassDef) -> bool:
    if not isinstance(call.func, ast.Name):
        return False
    name = call.func.id
    imports = list(_bindings(module.body, name))
    if len(imports) != 1 or list(_bindings(cls.body, name)):
        return False
    stmt = imports[0]
    return (
        isinstance(stmt, ast.ImportFrom)
        and stmt.lineno < cls.lineno
        and stmt.level == 0
        and stmt.module in {_PORT_MODULE, f"{_PORT_MODULE}.port"}
        and [alias.name for alias in stmt.names if (alias.asname or alias.name) == name] == ["Port"]
    )


def _literal_string(expr: ast.expr | None) -> str | None:
    return expr.value if isinstance(expr, ast.Constant) and isinstance(expr.value, str) else None


def _port_declaration(module: ast.Module, qualname: str, direction: str, name: str) -> tuple[dict, str | None]:
    classes = list(_bindings(module.body, qualname))
    if len(classes) != 1 or not isinstance(classes[0], ast.ClassDef):
        return {}, "ambiguous_plugin_class" if len(classes) > 1 else "plugin_class_unresolved"
    cls = classes[0]
    field = "outputs" if direction == "out" else "inputs"
    if next(_bindings(module.body, field, owner=qualname), None) is not None:
        return {}, "ambiguous_port_declaration"
    declarations = list(_bindings(cls.body, field))
    if len(declarations) != 1:
        return {}, "ambiguous_port_declaration" if declarations else "port_declaration_missing"
    stmt = declarations[0]
    targets = stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target] if isinstance(stmt, ast.AnnAssign) else []
    direct = [target for target in targets if _writes(target, field, None)]
    if len(direct) != 1 or not isinstance(direct[0], ast.Name):
        return {}, "port_declaration_unsupported"
    if not isinstance(stmt.value, ast.List | ast.Tuple):
        return {}, "port_declaration_unsupported"

    ports = []
    for entry in stmt.value.elts:
        if not isinstance(entry, ast.Call) or entry.args or not _bound_port(entry, module, cls):
            return {}, "port_declaration_unsupported"
        args = {kw.arg: kw.value for kw in entry.keywords}
        port_name = _literal_string(args.get("name"))
        if None in args or len(args) != len(entry.keywords) or not port_name:
            return {}, "port_declaration_unsupported"
        if port_name == name:
            ports.append(
                {
                    "line": entry.lineno,
                    "dtype": _literal_string(args.get("dtype")) or None,
                    "shape": _literal_string(args.get("shape")),
                }
            )
    if len(ports) != 1:
        return {}, "ambiguous_port_declaration" if ports else "port_declaration_missing"
    return ports[0], None


def _compatibility(source: dict, target: dict) -> str:
    """Сравнить явные литералы по правилам dtype и shape для Port."""
    dtype, shape = source["dtype"], source["shape"]
    other_dtype, other_shape = target["dtype"], target["shape"]
    if dtype is None or other_dtype is None:
        return "unknown"
    if dtype != other_dtype and "any" not in (dtype, other_dtype):
        # Как в Port, при двух wildcard сначала применяется шаблон входа.
        pattern, value = (other_dtype, dtype) if other_dtype.endswith("/*") else (dtype, other_dtype)
        if not pattern.endswith("/*") or not (value == pattern[:-2] or value.startswith(pattern[:-1])):
            return "incompatible"
    if shape is None or other_shape is None:
        return "unknown"
    if "any" in (dtype, other_dtype) or not shape or not other_shape:
        return "compatible"
    left, right = (value.split(",") if value else [] for value in (s.strip().strip("()") for s in (shape, other_shape)))
    if len(left) == len(right) and all(
        a == b or "*" in (a, b) or a.isalpha() or b.isalpha()
        for a, b in ((a.strip(), b.strip()) for a, b in zip(left, right))
    ):
        return "compatible"
    return "incompatible"


def recipe_graph(tree: Tree, path: str, index: ImportIndex) -> tuple[list[dict], dict[str, dict], list[dict]]:
    """Вернуть wires, адреса Port и пробелы одного явного .yaml/.yml из SHA дерева."""
    oids = tree.oids()
    if not path.lower().endswith((".yaml", ".yml")) or "\n" in path:
        return [], {}, [{"reason": "invalid_recipe_path", "path": path}]
    if path not in oids:
        return [], {}, [{"reason": "recipe_missing", "path": path}]
    try:
        raw = tree.read(path)
        # У alias после compose остаётся строка определения anchor, поэтому точка использования теряется.
        events = yaml.parse(raw, Loader=yaml.SafeLoader)
        alias = next((event for event in events if isinstance(event, AliasEvent)), None)
        if alias is not None:
            return [], {}, [{"reason": "yaml_alias_unsupported", "path": path, "line": alias.start_mark.line + 1}]
        root = yaml.compose(raw, Loader=yaml.SafeLoader)
        recipe = _mapping(root, "recipe")
        if "blueprint" in recipe:
            root = recipe["blueprint"]
            recipe = _mapping(root, "blueprint")
        if "wires" not in recipe:
            return [], {}, [{"reason": "wires_missing", "path": path, "line": _line(root)}]
        wires = _sequence(recipe["wires"], "wires")
    except FileNotFoundError:
        return [], {}, [{"reason": "recipe_missing", "path": path}]
    except (yaml.YAMLError, RecursionError) as exc:
        mark = getattr(exc, "problem_mark", None)
        return [], {}, [{"reason": "recipe_yaml_invalid", "path": path, "line": mark.line + 1 if mark else 1}]
    except _RecipeGap as exc:
        return [], {}, [{"path": path, **exc.details}]

    gaps: list[dict] = []
    processes = {}
    process_metadata_invalid = False
    if wires and "processes" in recipe:
        try:
            processes = _named_entries(_sequence(recipe["processes"], "processes"), "process_name")
        except _RecipeGap as exc:
            gaps.append({"path": path, **exc.details})
            process_metadata_invalid = True

    @cache
    def parsed(plugin_path: str) -> ast.Module | None:
        if "\n" in plugin_path or plugin_path not in oids:
            return None
        try:
            return ast.parse(tree.read(plugin_path))
        except (FileNotFoundError, SyntaxError, ValueError, RecursionError):
            return None

    @cache
    def declaration(plugin_class: str, direction: str, name: str) -> tuple[dict, str | None]:
        module, _, qualname = plugin_class.rpartition(".")
        if not module or not all(part.isidentifier() for part in plugin_class.split(".")):
            return {}, "plugin_class_invalid"
        resolved = index.resolve(path, ImportRec("hard", 0, 0, module, (), False, False))
        if resolved.status == "ambiguous":
            return {"candidates": index.ambiguities.get(module, [])}, "ambiguous_plugin_module"
        if resolved.status != "internal" or len(resolved.targets) != 1:
            return {}, "plugin_module_unresolved"
        plugin_path = resolved.targets[0][0]
        source = parsed(plugin_path)
        if source is None:
            return {"path": plugin_path}, "plugin_source_unavailable"
        typed, reason = _port_declaration(source, qualname, direction, name)
        return {"path": plugin_path, "qualname": qualname, **typed}, reason

    def port(endpoint: str, direction: str) -> tuple[dict, str | None]:
        process, plugin, name = endpoint.split(".")
        if process_metadata_invalid:
            return {}, "process_index_unavailable"
        if process not in processes:
            return {}, "process_missing"
        entry = processes[process]
        if entry is None:
            return {}, "ambiguous_process"
        plugins = _named_entries(_sequence(entry.get("plugins"), "plugins"), "plugin_name")
        if plugin not in plugins:
            return {}, "plugin_missing"
        plugin_entry = plugins[plugin]
        if plugin_entry is None:
            return {}, "ambiguous_plugin"
        return declaration(_string(plugin_entry.get("plugin_class"), "plugin_class"), direction, name)

    edges: list[dict] = []
    nodes: dict[str, dict] = {}
    for wire in wires:
        try:
            fields = _mapping(wire, "wire")
            source = _endpoint(fields.get("source"), "source")
            target = _endpoint(fields.get("target"), "target")
        except _RecipeGap as exc:
            gaps.append({"path": path, **exc.details})
            continue
        line, target_line = _line(fields["source"]), _line(fields["target"])
        source_id, target_id = f"{path}::out:{source}", f"{path}::in:{target}"
        for port_id, endpoint, direction, use_line in (
            (source_id, source, "out", line),
            (target_id, target, "in", target_line),
        ):
            if port_id in nodes:
                continue
            gap = {"path": path, "line": use_line, "node": port_id, "endpoint": endpoint, "direction": direction}
            try:
                evidence, reason = port(endpoint, direction)
            except _RecipeGap as exc:
                evidence, reason = {}, exc.details["reason"]
                gap["field"] = exc.details["field"]
                gap["definition_line"] = exc.details["line"]
            node = {
                "path": None,
                "line": None,
                "dtype": None,
                "shape": None,
                "qualname": None,
                "endpoint": endpoint,
                "name": endpoint.rsplit(".", 1)[1],
                "direction": direction,
                "declared": reason is None,
                **(evidence if reason is None else {}),
            }
            nodes[port_id] = node
            if reason:
                if "path" in evidence:
                    gap["checked_path"] = evidence["path"]
                if evidence.get("candidates"):
                    gap["candidates"] = evidence["candidates"]
                gaps.append({**gap, "reason": reason})
            else:
                missing = [field for field in ("dtype", "shape") if node[field] is None]
                if missing:
                    gaps.append({**gap, "reason": "port_type_unknown", "checked_path": node["path"], "fields": missing})
        edges.append(
            {
                "kind": "wire",
                "source": source_id,
                "target": target_id,
                "site": {"path": path, "line": line, "target_line": target_line},
                "declared": nodes[source_id]["declared"] and nodes[target_id]["declared"],
                "compatibility": _compatibility(nodes[source_id], nodes[target_id]),
                "delivery": "unverified",
            }
        )
    return edges, nodes, gaps
