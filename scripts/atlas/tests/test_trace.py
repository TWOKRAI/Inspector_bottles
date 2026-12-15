"""Checks for the bounded agent query that cross the adapter/CLI boundaries."""

import pytest

from scripts.atlas.trace import trace
from scripts.atlas.tree import AtlasError


def test_repeated_definition_and_missing_file_do_not_choose_a_target(repo_factory):
    repo = repo_factory.create("duplicate")
    repo.write("a.py", "def read(): pass\ndef read(): pass\n")
    repo.write("b.py", "from a import read\nread()\n")
    repo.write("broken.py", "def broken(:\n")
    repo.commit("ambiguous and malformed")
    first = trace(repo.path, "HEAD", ["a.py::read"], limit=1)
    assert first["edges"] == []
    assert first["gap_counts"] == {"ambiguous_target": 1}
    second = trace(repo.path, "HEAD", ["a.py::read"], limit=1, cursor=first["page"]["next_cursor"])
    assert [r["candidates"][0]["line"] for r in [first, second]] == [1, 2]
    assert second["page"]["next_cursor"] is None
    broken = trace(repo.path, "HEAD", ["broken.py::broken"])
    assert not broken["edges"]
    assert broken["gap_counts"]["parse_error"] == 1
    with pytest.raises(AtlasError, match="not found"):
        trace(repo.path, "HEAD", ["missing.py::read"])


def test_unit_and_symbols_share_sites_and_never_promote_imports_to_calls(repo_factory):
    repo = repo_factory.create("modules")
    repo.write(
        "modules.yaml",
        "version: 1\nmodules:\n  - id: client\n    paths: [src/]\n    layer: scripts\n"
        "    tier: null\n    docs: []\n    parent: null\n",
    )
    repo.write("src/start.py", "from lib import run, idle\ndef go():\n    return run(1)\n")
    repo.write("lib.py", "def run(n: int) -> str: return str(n)\ndef idle(): pass\n")
    repo.commit("unit")
    result = trace(repo.path, "HEAD", ["client"], direction="out")
    assert result["edges"][0]["kind"] == "call"
    assert result["edges"][0]["site"] == {"path": "src/start.py", "line": 3}
    assert result["nodes"]["lib.py::run"]["signature"] == "n: int -> str"
    assert {e["kind"] for e in result["edges"] if e["target"] == "lib.py::idle"} == {"import"}
    assert trace(repo.path, "HEAD", ["lib.py::run"], direction="in", kinds=["call"])["edges"] == result["edges"][:1]


def test_short_page_does_not_conflate_neighbours_or_local_changes(repo_factory):
    repo = repo_factory.create("many")
    repo.write(".gitignore", "data/\n")
    repo.write("lib.py", "def ping(): pass\n")
    for name in "edcba":
        repo.write(name + ".py", "from lib import ping\ndef user(): ping()\n")
    sha = repo.commit("five users")
    expected = trace(repo.path, sha, ["ping"], kinds=["call"])["edges"]
    assert len(expected) == 5
    results = []
    cursor = None
    for _ in range(3):
        page = trace(repo.path, "HEAD", ["ping"], limit=2, cursor=cursor, kinds=["call"])
        results.extend(page["edges"])
        assert len(page["nodes"]) <= 3
        cursor = page["page"]["next_cursor"]
        if cursor:
            for change in ({"direction": "in"}, {"depth": 2}, {"kinds": ["import"]}, {"limit": 1}):
                opts = {"kinds": ["call"], "limit": 2, **change}
                with pytest.raises(AtlasError, match="cursor"):
                    trace(repo.path, "HEAD", ["ping"], cursor=cursor, **opts)
            repo.write("lib.py", "def replaced(): pass\n")
            repo.write("new.py", "from lib import replaced\n")
    assert cursor is None
    assert results == expected
    assert page["stale"] == ["lib.py"]
    assert page["worktree"]["untracked_sources"] == 1
    repo.commit("move HEAD")
    old = trace(repo.path, sha, ["ping"], kinds=["call"])
    assert old["stale"] is None and old["worktree"]["status"] == "historical"
    assert old["edges"] == results


def test_unresolved_receiver_and_duplicate_names_are_not_calls(repo_factory):
    repo = repo_factory.create("scope")
    repo.write("lib.py", "def ping(): pass\n")
    repo.write("main.py", "from lib import ping\ndef run(obj):\n    obj.ping()\n    ping()\n")
    repo.commit("two types of call")
    result = trace(repo.path, "HEAD", ["run"], direction="out")
    assert [(e["target"], e["site"]["line"]) for e in result["edges"]] == [("lib.py::ping", 4)]
    assert any(g.get("name") == "ping" and g["site"]["line"] == 3 for g in result["gaps"])
    imports = trace(repo.path, "HEAD", ["main.py"], kinds=["import"])
    assert not imports["gaps"]


def test_recipe_only_reads_declared_snapshot_and_preserves_remote_gap(repo_factory):
    repo = repo_factory.create("ports")
    repo.write(
        "w.yaml",
        """processes:
  - process_name: src
    plugins:
      - plugin_name: gen
        plugin_class: gen.Exporter
  - process_name: dst
    plugins:
      - plugin_name: sink
        plugin_class: sink.Receiver
wires:
  - source: src.gen.frame
    target: dst.sink.frame
""",
    )
    repo.write(
        "gen.py",
        "from multiprocess_framework.modules.process_module.plugins import Port\n"
        "class Exporter:\n    outputs = [Port(name='frame', dtype='image/bgr', shape='(H,W,3)')]\n",
    )
    repo.write("sink.py", "class Receiver: pass\n")
    repo.commit("destination has no declared port")
    repo.write("gen.py", "raise RuntimeError('must never execute')\n")
    page = trace(repo.path, "HEAD", ["w.yaml::out:src.gen.frame"])
    [edge] = page["edges"]
    assert page["nodes"][edge["source"]]["dtype"] == "image/bgr"
    assert not edge["declared"] and edge["delivery"] == "unverified"
    assert page["gaps"][0]["node"] == "w.yaml::in:dst.sink.frame"
    assert page["stale"] == ["gen.py"]
    assert not (repo.path / "data/atlas.sqlite").exists()
    with pytest.raises(AtlasError, match="wire"):
        trace(repo.path, "HEAD", ["gen.py", "absent.yaml"], kinds=["import"])
    with pytest.raises(AtlasError, match="not found"):
        trace(repo.path, "HEAD", ["gen.py", "absent.yaml"], kinds=["import", "wire"])


def test_brief_preserves_reverse_direction_cursor_and_provenance(repo_factory, atlas):
    repo = repo_factory.create("brief")
    repo.write("lib.py", "def read(x: str) -> int: return 1\n")
    for name in ("b", "a"):
        repo.write(f"{name}.py", "from lib import read\ndef user(): return read('x')\n")
    repo.commit("two calls")
    repo.write("lib.py", "def replacement(): pass\n")
    args = ("trace", "read", "--direction", "in", "--kind", "call", "--limit", "1")
    result = atlas(repo, *args, "--format", "brief")
    assert result.code == 0, result.err
    assert repo.head in result.out and "static only" in result.out
    assert "[1] a.py::user" in result.out and "[2] lib.py::read @ 1 x: str -> int" in result.out
    assert "[1] call -> [2] line 2" in result.out and "stale lib.py" in result.out
    token = result.out.split("--cursor ")[1].splitlines()[0]
    next_page = atlas(repo, *args, "--cursor", token)
    assert next_page.code == 0 and "b.py::user" in next_page.out


def test_overlapping_queries_do_not_repeat_candidates(repo_factory):
    repo = repo_factory.create("overlap")
    for path in ("a.py", "b.py"):
        repo.write(path, "class A:\n    def run(self): pass\n")
    repo.commit("two definitions")
    answer = trace(repo.path, "HEAD", ["run", "A.run"])
    assert answer["page"]["total"] == len(answer["candidates"]) == 2
    assert [c["id"] for c in answer["candidates"]] == ["a.py::A.run", "b.py::A.run"]


def test_ambiguous_binding_gap_in_reverse_and_within_group(repo_factory):
    repo = repo_factory.create("ambiguous")
    for path in ("a.py", "b.py"):
        repo.write(path, "def f(): pass\n")
    repo.write("u.py", "from a import f\nfrom b import f\ndef run(): f()\n")
    repo.commit("two imports")
    repo.write("u.py", "def run(): pass\n")
    repo.write("a.py", "def renamed(): pass\n")
    for opts in (
        {"targets": ["u.py::run"], "direction": "out"},
        {"targets": ["a.py::f"], "direction": "in"},
        {"targets": ["u.py::run", "a.py::f"], "within": True},
    ):
        page = trace(repo.path, "HEAD", **opts, kinds=["call"])
        assert page["edges"] == []
        assert page["gap_counts"] == {"ambiguous_binding": 1}
        assert page["stale"] == ["a.py", "u.py"]
        assert set(page["gaps"][0]["candidates"]) == {"a.py::f", "b.py::f"}


def test_stale_facade_is_visible_even_when_a_call_cannot_be_proven(repo_factory):
    repo = repo_factory.create("shadow")
    repo.write("p/__init__.py", "foo = None\n")
    repo.write("p/foo.py", "def h(): pass\n")
    repo.write("c.py", "from p import foo\ndef call(): foo.h()\n")
    repo.commit("shadow module")
    repo.write("p/__init__.py", "")
    page = trace(repo.path, "HEAD", ["c.py::call"], kinds=["call"])
    assert not page["edges"]
    assert page["gaps"][0]["package_init"] == "p/__init__.py"
    assert page["stale"] == ["p/__init__.py"]
