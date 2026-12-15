"""Статическая трассировка Python и лексическая проверка выбранного шага."""

import pytest

from scripts.atlas.links import build_links, filter_trace_calls
from scripts.atlas.scan import DictSource, ImportIndex, scan_text


def _trace(files: dict[str, str]) -> list[dict]:
    facts = {path: scan_text(text) for path, text in files.items()}
    index = ImportIndex(facts)
    return list(build_links(facts, index=index).trace_edges(index))


def _sites(edges: list[dict], kind: str) -> set[tuple[str, str | None, int]]:
    return {(edge["source"], edge.get("target"), edge["site"]["line"]) for edge in edges if edge["kind"] == kind}


def test_trace_distinguishes_unreferenced_import_module_call_and_reexport():
    files = {
        "pkg/__init__.py": "from .core import f as exported\n",
        "pkg/core.py": "def f(): pass\ndef g(): pass\n",
        "u.py": (
            "from pkg import exported\n"
            "from pkg.core import g\n"
            "from pkg import core\n"
            "def run():\n"
            "    exported()\n"
            "    core.f()\n"
        ),
    }
    checked = filter_trace_calls(_trace(files), DictSource(files))
    assert _sites(checked, "call") == {
        ("u.py::run", "pkg/core.py::f", 5),
        ("u.py::run", "pkg/core.py::f", 6),
    }
    assert _sites(checked, "reexport") == {("pkg/__init__.py", "pkg/core.py::f", 1)}
    assert _sites(checked, "import") == {
        ("u.py", "pkg/core.py::f", 1),
        ("u.py", "pkg/core.py::g", 2),
        ("u.py", "pkg/core.py", 3),
    }
    assert [edge["site"]["line"] for edge in checked if edge.get("via") == "pkg/__init__.py"] == [1, 5]


def test_trace_gaps_for_conflicting_and_unresolved_bindings():
    files = {
        "a.py": "def f(): pass\n",
        "b.py": "def f(): pass\ndef f(): pass\ng = lambda: None\n",
        "loop/__init__.py": "from .other import X\n",
        "loop/other/__init__.py": "from .. import X\n",
        "u.py": (
            "from a import f\nfrom b import f, g\nfrom loop import X\ndef run(obj):\n    f()\n    obj.f()\n    X()\n"
        ),
    }
    edges = _trace(files)
    assert _sites(edges, "call") == set()
    gaps = {
        (edge["site"]["line"], edge["name"], edge["reason"], edge["relation"])
        for edge in edges
        if edge["kind"] == "gap" and edge["site"]["path"] == "u.py"
    }
    assert gaps == {
        (2, "f", "ambiguous_definition", "import"),
        (2, "g", "unresolved_binding", "import"),
        (3, "X", "unresolved_reexport", "import"),
        (5, "f", "ambiguous_binding", "call"),
        (6, "f", "unknown_receiver", "call"),
        (7, "X", "unresolved_reexport", "call"),
    }


def test_selected_snapshot_rejects_assignments_wrong_scope_and_plain_import_alias():
    files = {
        "a.py": "def f(): pass\ndef invalid(): pass\ninvalid = None\n",
        "b.py": "def f(): pass\n",
        "u.py": (
            "import a as unused, b as a\n"
            "from a import f, invalid\n"
            "def run(callback):\n"
            "    a.f()\n"
            "    f = callback\n"
            "    f()\n"
            "def local():\n"
            "    from a import f as nested\n"
            "    nested()\n"
            "def elsewhere():\n"
            "    invalid()\n"
        ),
        "wrong_scope.py": "def load():\n    from a import f\ndef run():\n    f()\n",
    }
    edges = _trace(files)
    wire = {"kind": "wire", "source": "output", "target": "input"}
    cache = {}
    snapshot = DictSource(files)
    checked = filter_trace_calls([*edges, wire], snapshot, cache=cache)
    assert _sites(checked, "call") == set()
    assert [(edge["site"]["line"], edge.get("candidate")) for edge in checked if edge.get("candidate")] == [
        (2, "a.py::invalid"),
        (4, "a.py::f"),
        (6, "a.py::f"),
        (9, "a.py::f"),
        (11, "a.py::invalid"),
        (4, "a.py::f"),
    ]
    assert checked[-1] is wire
    assert filter_trace_calls(edges, snapshot, cache=cache) == checked[:-1]
    other_snapshot = filter_trace_calls(edges, DictSource({}), cache=cache)
    assert any(edge.get("reason") == "source_unavailable" for edge in other_snapshot)


def test_selected_snapshot_rejects_self_in_static_method_and_method_rebound_on_instance():
    files = {
        "m.py": (
            "class C:\n"
            "    def regular(self): self.valid()\n"
            "    def valid(self): pass\n"
            "    def replaced(self): pass\n"
            "    def __init__(self, value): self.replaced = value\n"
            "    def run(self): self.replaced()\n"
            "    @staticmethod\n"
            "    def wrong(self): self.valid()\n"
        ),
    }
    checked = filter_trace_calls(_trace(files), DictSource(files))
    assert _sites(checked, "call") == {("m.py::C.regular", "m.py::C.valid", 2)}
    assert [(edge["source"], edge["candidate"]) for edge in checked if edge["kind"] == "gap"] == [
        ("m.py::C.run", "m.py::C.replaced"),
        ("m.py::C.wrong", "m.py::C.valid"),
    ]


def test_type_only_reexport_keeps_static_import_without_attributing_a_call():
    files = {
        "p/__init__.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .core import f\n",
        "p/core.py": "def f(): pass\n",
        "u.py": "from p import f\ndef run(): f()\n",
    }
    checked = filter_trace_calls(_trace(files), DictSource(files))
    assert _sites(checked, "call") == set()
    assert _sites(checked, "reexport") == {("p/__init__.py", "p/core.py::f", 3)}
    assert [(edge["reason"], edge["candidate"]) for edge in checked if edge["kind"] == "gap"] == [
        ("type_checking_import", "p/core.py::f"),
        ("type_checking_import", "p/core.py::f"),
    ]


@pytest.mark.parametrize(
    ("inner", "reason"),
    [
        ("from .core import g as inner\n", None),
        ("from .core import g as inner\ninner = None\n", "shadowed_reexport"),
        ("from .core import g as inner\nimport math as inner\n", "shadowed_reexport"),
        (
            "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from .core import g as inner\n",
            "type_checking_import",
        ),
        (
            "def __getattr__(name):\n    if name == 'inner':\n        from .core import g\n        return g\n",
            None,
        ),
        (
            "def __getattr__(name):\n"
            "    if name == 'inner':\n"
            "        from .core import g\n"
            "        g = None\n"
            "        return g\n",
            "shadowed_reexport",
        ),
    ],
)
def test_trace_checks_every_exported_name_in_a_facade_chain(inner, reason):
    files = {
        "p/__init__.py": "from .inner import inner as f\n",
        "p/inner/__init__.py": inner,
        "p/inner/core.py": "def g(): pass\n",
        "u.py": "from p import f\ndef run(): f()\n",
    }
    checked = filter_trace_calls(_trace(files), DictSource(files))
    user_edges = [edge for edge in checked if edge["site"]["path"] == "u.py"]
    assert len(user_edges) == 2
    assert all(edge["via_chain"] == ["p/__init__.py", "p/inner/__init__.py"] for edge in user_edges)
    if reason is None:
        assert [(edge["kind"], edge["target"]) for edge in user_edges] == [
            ("import", "p/inner/core.py::g"),
            ("call", "p/inner/core.py::g"),
        ]
    else:
        assert [(edge["kind"], edge["relation"], edge["reason"]) for edge in user_edges] == [
            ("gap", "import", reason),
            ("gap", "call", reason),
        ]
        assert any(edge.get("relation") == "reexport" and edge["reason"] == reason for edge in checked)


@pytest.mark.parametrize(
    ("package", "resolved"),
    [
        ("", True),
        ("from . import foo\n", True),
        ("class Other: pass\nfoo = Other()\n", False),
        ("import math as foo\n", False),
    ],
)
def test_trace_checks_that_package_binding_allows_submodule_fallback(package, resolved):
    files = {
        "p/__init__.py": package,
        "p/foo.py": "def f(): pass\n",
        "u.py": "from p import foo\ndef run(): foo.f()\n",
    }
    checked = filter_trace_calls(_trace(files), DictSource(files))
    user_edges = [edge for edge in checked if edge["site"]["path"] == "u.py"]
    if resolved:
        assert [(edge["kind"], edge["target"]) for edge in user_edges] == [
            ("import", "p/foo.py"),
            ("call", "p/foo.py::f"),
        ]
    else:
        assert [(edge["reason"], edge["candidate"]) for edge in user_edges] == [
            ("shadowed_submodule", "p/foo.py"),
            ("shadowed_submodule", "p/foo.py::f"),
        ]


def test_trace_checks_attribute_writes_and_dotted_receiver_prefixes():
    files = {
        "p/__init__.py": "",
        "p/core.py": "def f(): pass\n",
        "u.py": (
            "import p.core\np.core = None\n"
            "def run(): p.core.f()\n"
            "class A:\n"
            "    def f(self): pass\n"
            "    def run(self): self.f()\n"
            "A.f = None\n"
        ),
    }
    checked = filter_trace_calls(_trace(files), DictSource(files))
    assert _sites(checked, "call") == set()
    assert [(edge["reason"], edge["candidate"]) for edge in checked if edge["kind"] == "gap"] == [
        ("shadowed_binding", "p/core.py::f"),
        ("shadowed_definition", "u.py::A.f"),
    ]


def test_trace_exposes_ambiguous_candidates_and_unknown_callback_bindings():
    files = {
        "a.py": "def f(): pass\n",
        "b.py": "def f(): pass\n",
        "u.py": "from a import f\nfrom b import f\ndef run(): f()\n",
        "local.py": "from a import f\ndef f(): pass\ndef run(): f()\n",
        "dynamic.py": (
            "def apply(callback): callback()\n"
            "def registered(handlers):\n"
            "    handler = handlers[0]\n"
            "    handler()\n"
            "    len(handlers)\n"
        ),
    }
    gaps = [edge for edge in _trace(files) if edge["kind"] == "gap"]
    assert [(edge["source"], edge.get("candidates"), edge["reason"]) for edge in gaps] == [
        ("u.py::run", ["a.py::f", "b.py::f"], "ambiguous_binding"),
        ("local.py::run", ["a.py::f", "local.py::f"], "ambiguous_binding"),
        ("dynamic.py::apply", None, "unresolved_binding"),
        ("dynamic.py::registered", None, "unresolved_binding"),
    ]


def test_trace_drops_runtime_edges_to_type_only_definitions():
    files = {
        "x.py": ("from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    def f(): pass\nelse:\n    def g(): pass\n"),
        "u.py": "from x import f, g\ndef run():\n    f()\n    g()\n",
    }
    checked = filter_trace_calls(_trace(files), DictSource(files))
    assert _sites(checked, "call") == {("u.py::run", "x.py::g", 4)}
    assert [(edge["relation"], edge["reason"], edge["candidate"]) for edge in checked if edge["kind"] == "gap"] == [
        ("import", "type_checking_definition", "x.py::f"),
        ("call", "type_checking_definition", "x.py::f"),
    ]


def test_trace_detects_global_write_to_imported_binding():
    files = {
        "x.py": "def f(): pass\n",
        "u.py": "from x import f\ndef reset():\n    global f\n    f = None\nreset()\ndef run(): f()\n",
    }
    checked = filter_trace_calls(_trace(files), DictSource(files))
    assert _sites(checked, "call") == {("u.py", "u.py::reset", 5)}
    assert [(edge["reason"], edge["candidate"]) for edge in checked if edge["kind"] == "gap"] == [
        ("shadowed_binding", "x.py::f"),
    ]
