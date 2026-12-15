"""Связи рецепта, объявления портов и пробелы на одном Git-снимке."""

from pathlib import Path

import pytest

from scripts.atlas.adapters.recipes import recipe_graph
from scripts.atlas.scan import ImportIndex
from scripts.atlas.tests.conftest import GitRepo
from scripts.atlas.tree import Tree

_RECIPE_PATH = "recipes/example.yml"
_SOURCE_PROCESS = """\
  - process_name: camera
    plugins:
      - plugin_name: source
        plugin_class: plugin.Source
"""
_TARGET_PROCESS = """\
  - process_name: consumer
    plugins:
      - plugin_name: sink
        plugin_class: plugin.Sink
"""
_RECIPE = (
    "processes:\n"
    + _SOURCE_PROCESS
    + _TARGET_PROCESS
    + """\
wires:
  - source: camera.source.frame
    target: consumer.sink.frame
"""
)
_SOURCE = """\
from multiprocess_framework.modules.process_module.plugins import Port

raise AssertionError("Atlas must not execute this module")

class Source:
    outputs = [Port(name="frame", dtype="image/bgr", shape="(H, W, 3)")]
"""
_PORT_ARGS = 'name="frame", dtype="image/bgr", shape="(H, W, 3)"'
_TARGET = f"\nclass Sink:\n    inputs = [Port({_PORT_ARGS})]\n"


def _graph(tree: Tree, path: str = _RECIPE_PATH) -> tuple[list[dict], dict[str, dict], list[dict]]:
    return recipe_graph(tree, path, ImportIndex(tree.oids()))


def _snapshot(repo: GitRepo, recipe: str = _RECIPE, source: str = _SOURCE + _TARGET) -> Tree:
    repo.write(_RECIPE_PATH, recipe)
    repo.write("plugin.py", source)
    return Tree(repo.path, repo.commit("recipe and ports"))


def test_dualcam_keeps_distinct_wire_pairs_and_port_evidence():
    root = Path(__file__).resolve().parents[3]
    tree = Tree(root, "819e23d025f284dea7e95192fdfaae348c3f3e4d")
    path = "multiprocess_prototype/recipes/dualcam_synth.yaml"
    edges, nodes, gaps = _graph(tree, path)

    assert not gaps
    assert len(edges) == 2
    assert len(nodes) == 4
    for camera, edge in enumerate(edges):
        source = f"{path}::out:camera_{camera}.synthetic_frame_source.frame"
        target = f"{path}::in:consumer_{camera}.frame_counter.frame"
        assert edge == {
            "kind": "wire",
            "source": source,
            "target": target,
            "site": {"path": path, "line": 81 + 2 * camera, "target_line": 82 + 2 * camera},
            "declared": True,
            "compatibility": "compatible",
            "delivery": "unverified",
        }
        assert [(nodes[port]["path"], nodes[port]["line"]) for port in (source, target)] == [
            ("Plugins/sources/synthetic_frame_source/plugin.py", 54),
            ("Plugins/sources/frame_counter/plugin.py", 29),
        ]
        assert {(nodes[port]["dtype"], nodes[port]["shape"]) for port in (source, target)} == {
            ("image/bgr", "(H, W, 3)")
        }


def test_reads_unwrapped_recipe_and_python_from_requested_sha(repo: GitRepo):
    tree = _snapshot(repo)
    repo.write(_RECIPE_PATH, "wires: []")
    repo.write("plugin.py", _SOURCE + "class Sink:\n    pass\n")
    repo.commit("new version")

    edges, nodes, gaps = _graph(tree)
    assert gaps == []
    assert len(edges) == 1
    assert edges[0]["compatibility"] == "compatible"
    assert nodes[edges[0]["source"]]["line"] == 6
    assert nodes[edges[0]["target"]]["line"] == 9


@pytest.mark.parametrize(
    ("replacement", "compatibility", "gap", "dtype", "shape"),
    [
        ('Port(name="frame", dtype="image/gray", shape="(H, W, 3)")', "incompatible", None, "image/gray", "(H, W, 3)"),
        ('Port(name="frame", dtype="image/bgr", shape="(H, W, 1)")', "incompatible", None, "image/bgr", "(H, W, 1)"),
        ('Port(name="frame", dtype="image/*", shape="")', "compatible", None, "image/*", ""),
        ('Port(name="frame", shape="(H, W, 3)")', "unknown", "port_type_unknown", None, "(H, W, 3)"),
        ('Port(name="frame", dtype="image/gray")', "incompatible", "port_type_unknown", "image/gray", None),
        ("", "unknown", "port_declaration_missing", None, None),
        (
            f"Port({_PORT_ARGS}), Port({_PORT_ARGS})",
            "unknown",
            "ambiguous_port_declaration",
            None,
            None,
        ),
    ],
)
def test_checks_declarations_on_both_ends(repo: GitRepo, replacement, compatibility, gap, dtype, shape):
    tree = _snapshot(repo, source=_SOURCE + _TARGET.replace(f"Port({_PORT_ARGS})", replacement))

    edges, nodes, gaps = _graph(tree)
    wire = edges[0]
    assert wire["compatibility"] == compatibility
    assert wire["delivery"] == "unverified"
    assert nodes[wire["source"]]["dtype"] == "image/bgr"
    target = nodes[wire["target"]]
    assert (target["dtype"], target["shape"]) == (dtype, shape)
    assert wire["declared"] == target["declared"] == (replacement != "" and gap != "ambiguous_port_declaration")
    if gap:
        assert [(item["reason"], item["node"]) for item in gaps] == [(gap, wire["target"])]
        assert gaps[0]["checked_path"] == "plugin.py"
    else:
        assert not gaps
    if not target["declared"]:
        assert target["path"] is None
        assert target["line"] is None


@pytest.mark.parametrize("override", ["Sink.inputs = []\n", "    inputs[:] = []\n"])
def test_port_overrides_leave_wire_unconfirmed(repo: GitRepo, override: str):
    edges, nodes, gaps = _graph(_snapshot(repo, source=_SOURCE + _TARGET + override))

    wire = edges[0]
    assert wire["compatibility"] == "unknown"
    assert wire["declared"] is False
    assert nodes[wire["source"]]["declared"] is True
    assert nodes[wire["target"]]["declared"] is False
    assert [(gap["reason"], gap["node"]) for gap in gaps] == [("ambiguous_port_declaration", wire["target"])]


def test_conflicting_names_in_one_import_leave_ports_unconfirmed(repo: GitRepo):
    source = _SOURCE.replace("import Port\n", "import Port, PluginConfig as Port\n") + _TARGET
    edges, nodes, gaps = _graph(_snapshot(repo, source=source))

    assert edges[0]["compatibility"] == "unknown"
    assert edges[0]["declared"] is False
    assert {node["declared"] for node in nodes.values()} == {False}
    assert [gap["reason"] for gap in gaps] == ["port_declaration_unsupported", "port_declaration_unsupported"]


@pytest.mark.parametrize(
    ("out_dtype", "in_dtype", "compatibility"),
    [("image/*", "image/bgr/*", "incompatible"), ("image/bgr/*", "image/*", "compatible")],
)
def test_input_wildcard_takes_precedence(repo: GitRepo, out_dtype: str, in_dtype: str, compatibility: str):
    source = _SOURCE.replace("image/bgr", out_dtype) + _TARGET.replace("image/bgr", in_dtype)
    edges, _, gaps = _graph(_snapshot(repo, source=source))

    assert edges[0]["compatibility"] == compatibility
    assert edges[0]["declared"] is True
    assert not gaps


@pytest.mark.parametrize(
    ("recipe", "reason"),
    [
        (_RECIPE.replace("wires:", _SOURCE_PROCESS + "wires:"), "ambiguous_process"),
        (
            _RECIPE.replace("        plugin_class: plugin.Source\n", "        plugin_class: plugin.Source\n" * 2),
            "duplicate_yaml_key",
        ),
        (
            _RECIPE.replace(
                "        plugin_class: plugin.Source\n",
                "        plugin_class: plugin.Source\n      - plugin_name: source\n        plugin_class: plugin.Sink\n",
            ),
            "ambiguous_plugin",
        ),
    ],
)
def test_ambiguous_endpoint_keeps_explicit_wire_and_gap(repo: GitRepo, recipe: str, reason: str):
    edges, nodes, gaps = _graph(_snapshot(repo, recipe))
    assert len(edges) == 1
    wire = edges[0]
    assert wire["compatibility"] == "unknown"
    assert wire["declared"] is False
    assert nodes[wire["source"]]["line"] is None
    assert nodes[wire["target"]]["line"] == 9
    assert [(item["reason"], item["node"]) for item in gaps] == [(reason, wire["source"])]


def test_duplicate_wire_keys_produce_a_gap_instead_of_choosing_an_endpoint(repo: GitRepo):
    recipe = _RECIPE + "    target: camera.source.frame\n"
    edges, nodes, gaps = _graph(_snapshot(repo, recipe))
    assert (edges, nodes) == ([], {})
    assert gaps == [{"reason": "duplicate_yaml_key", "path": _RECIPE_PATH, "line": 13, "field": "target"}]


def test_ambiguous_module_does_not_confirm_either_endpoint(repo: GitRepo):
    repo.write("other/plugin.py", _SOURCE + _TARGET)
    tree = _snapshot(repo)
    index = ImportIndex(tree.oids(), (".", "other"))

    edges, nodes, gaps = recipe_graph(tree, _RECIPE_PATH, index)
    assert edges[0]["compatibility"] == "unknown"
    assert {node["declared"] for node in nodes.values()} == {False}
    assert [gap["reason"] for gap in gaps] == ["ambiguous_plugin_module", "ambiguous_plugin_module"]
    assert all(gap["candidates"] == ["other/plugin.py", "plugin.py"] for gap in gaps)


def test_wire_is_visible_even_without_processes(repo: GitRepo):
    recipe = _RECIPE[_RECIPE.index("wires:") :]
    edges, nodes, gaps = _graph(_snapshot(repo, recipe))

    assert edges[0]["declared"] is False
    assert edges[0]["site"] == {"path": _RECIPE_PATH, "line": 2, "target_line": 3}
    assert {node["path"] for node in nodes.values()} == {None}
    assert [gap["reason"] for gap in gaps] == ["process_missing", "process_missing"]


def test_absent_recipe_is_a_gap(repo: GitRepo):
    tree = _snapshot(repo)
    assert _graph(tree, "missing.yaml") == ([], {}, [{"path": "missing.yaml", "reason": "recipe_missing"}])
