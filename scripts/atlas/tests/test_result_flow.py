"""Source and report lines are correlated only inside one call of one test."""

from scripts.atlas.line_evidence import assess, test_checks as collect_checks


def observed(body, measured=None, role="function_body", imports="from app import run as invoke"):
    code = imports + "\ndef test_result():\n" + "\n".join("    " + line for line in body.splitlines())
    checks = collect_checks("test_app.py", code, "app.run", {2})[2]
    numbers = list(range(3, len(code.splitlines()) + 1)) if measured is None else measured
    return assess({7: role}, {"lines": [7], "test_lines": numbers}, checks)


def test_trace_alias_and_last_assignment():
    info = observed("out = invoke(1)\nout = invoke(2)\ncopy = out\nout = 0\nassert copy == 2")
    assert info["assigned_calls"] == [3, 4]
    [link] = info["result_checks"]
    assert (link["call"], link["via"], link["check"]) == (4, [4, 5], 7)
    assert info["signal"] == "body_with_check"


def test_rebinding_and_unsupported_paths_do_not_leak():
    for middle in (
        "out = other()",
        "out += 1",
        "out, rest = pair",
        "del out",
        "out.attr = 1",
        "out[0] = 2",
        "print(out := other())",
        "for out in items:\n    pass",
        "try:\n    out = other()\nexcept Exception:\n    pass",
    ):
        assert not observed(f"out = invoke(1)\n{middle}\nassert out == 1")["result_checks"], middle
    assert not observed("out = invoke(1); out = other()\nassert out == 1")["result_checks"]
    assert not observed("out = invoke(1)\nassert True, out")["result_checks"]
    assert not observed("out = invoke(1)\nassert False and out")["result_checks"]


def test_branch_assignments_and_split_measurements():
    body = "if flag:\n    out = invoke(1)\nelse:\n    out = other()\nassert out == 1"
    [link] = observed(body, [3, 4, 7])["result_checks"]
    assert link["call"] == 4 and link["check"] == 7
    for marks in ([3, 6, 7], [3, 4, 6, 7], [3, 4], [7]):
        assert not observed(body, marks)["result_checks"]
    body = "out = invoke(1)\ncopy = out\nassert copy == 1"
    for marks in ([3, 4], [4, 5], [3, 5]):
        assert not observed(body, marks)["result_checks"]


def test_target_import_and_body_are_required():
    body = "out = invoke(1)\nassert out == 1"
    assert not observed(body, imports="from other import run as invoke")["result_checks"]
    assert not observed("invoke = other\n" + body)["result_checks"]
    assert not observed(body, role="class_annotation")["result_checks"]
    assert not observed("def helper():\n    out = invoke(1)\n    assert out == 1")["result_checks"]
    assert not observed("out = invoke(1)\nif False: assert out == 1")["result_checks"]
    assert observed("out: int = await invoke(1)\nassert out == 1")["result_checks"]


def test_properties_and_predicate_arguments_are_separate():
    info = observed(
        "out = invoke(data)\nassert out is not None\nassert out.shape == (1, 2)\n"
        "assert out[0] == 5\nassert np.array_equal(out, expected)\nassert out.shape == (1, 2)",
        imports="from app import run as invoke; import numpy as np",
    )
    assert [(r["kind"], r.get("selector")) for r in info["result_checks"]] == [
        ("not_none", None),
        ("attribute", "shape"),
        ("item", "[0]"),
        ("predicate", "numpy.array_equal"),
    ]
    assert all(r["call"] == 3 and r["via"] == [3] for r in info["result_checks"])
    # An arbitrary predicate may mutate its argument. Only the uses up to that call survive.
    assert [r["check"] for r in info["result_checks"]] == [4, 5, 6, 7]
    assert observed("out = invoke(data)\nassert out is None")["result_checks"][0]["kind"] == "is_none"
    assert info["result_checks"][1]["expression"] == "out.shape == (1, 2)"


def test_direct_checks_and_unrelated_uses():
    info = observed("assert invoke(1) is None\nassert None is not invoke(2)\nassert invoke(3).status == 1")
    assert [r["kind"] for r in info["result_checks"]] == ["is_none", "not_none", "attribute"]
    assert info["result_checks"][-1]["selector"] == "status"
    assert not observed("out = invoke(data)\nassert out in values and other")["result_checks"]
    assert not observed("out = invoke(data)\nassert match(x if flag else out)")["result_checks"]
    assert not observed("out = invoke(data)\nassert (lambda: out)")["result_checks"]
    assert not observed("out = invoke(data)\nassert other[out]")["result_checks"]
    assert not observed("out = invoke(data)\nassert out is not None", [3])["result_checks"]


def test_review_is_per_call_and_does_not_claim_a_missing_requirement():
    info = observed("out = invoke(1)\nout = invoke(2)\nassert out is not None\nassert out.shape == (1,)")
    assert info["result_review"] == {"unlinked": [3], "attributes_only": [4]}
    assert observed("assert invoke(1) is not None")["result_review"] == {"presence_only": [3]}
    for expr in ("out", "out == 42", "out is None", "matches(out)"):
        assert not observed("out = invoke(1)\nassert " + expr)["result_review"]
    assert not observed("out = invoke(1)", role="class_annotation")["result_review"]


def test_mutations_invalidate_the_alias_group():
    for mutation in ("copy.clear()", "copy.value = 0", "mutate(copy)", "copy += [2]", "v = mutate(copy)"):
        info = observed(f"out = invoke(1)\ncopy = out\n{mutation}\nassert out == 1")
        assert not info["result_checks"], mutation
        assert info["result_review"] == {"unlinked": [3]}


def forwarded(helper, lines, call="wrap(3)", signature=""):
    code = helper + f"\ndef test_result({signature}):\n    assert {call} == 3"
    last = len(code.splitlines())
    checks = collect_checks("test_app.py", code, "app.run", {last - 1})[last - 1]
    return assess({7: "function_body"}, {"lines": [7], "test_lines": [last]}, checks, file_lines=lines)["result_checks"]


def test_forwarder_needs_local_import_and_return_in_the_same_case():
    helper = "def wrap(*args, **kw):\n    from app import run as invoke\n    return invoke(*args, **kw)"
    [link] = forwarded(helper, [2, 3])
    assert link["helper"] == {"name": "wrap", "definition": 1, "lines": [2, 3]}
    assert link["call"] == link["check"] == 5
    for marks in ([], [2], [3]):
        assert not forwarded(helper, marks)
    assert not forwarded(helper, [2, 3], signature="wrap")
    assert not forwarded(helper.replace("from app", "from other"), [2, 3])


def test_forwarder_rejects_rebinding_decorators_and_transformations():
    head = "from app import run\n"
    good = "def wrap(x):\n    return run(x)"
    assert forwarded(head + good, [3])
    for body in (
        "@decorate\n" + good,
        good + "\nwrap = other",
        good + "\n" + good,
        good + " + 1",
        good.replace("run(x)", "run(x + 1)"),
        good.replace("wrap(x)", "wrap(run)"),
        "def wrap(x):\n    return next_one(x)\ndef next_one(x):\n    return run(x)",
        "def wrap(x):\n    if x:\n        return run(x)",
    ):
        assert not forwarded(head + body, range(1, 10)), body


def test_ambiguous_line_keyword_remapping_and_visible_patches():
    helper = "from app import run\ndef wrap(x):\n    return run(x)"
    assert not forwarded(helper, [3], call="wrap(1) == run(2)")
    assert not forwarded(helper, [3], call="wrap(x=3)")
    assert not observed("assert invoke(1) == invoke(2)")["result_checks"]
    for patch in ("module.run = fake", "monkeypatch.setattr(module, 'run', fake)"):
        code = helper + f"\ndef test_result():\n    {patch}\n    assert wrap(1) == 3"
        checks = collect_checks("test_app.py", code, "app.run", {4})[4]
        assert not assess({7: "function_body"}, {"lines": [7], "test_lines": [5, 6]}, checks, file_lines=[3])[
            "result_checks"
        ]


def test_example_syntax_is_literal_and_preserves_input_types():
    from scripts.atlas.criteria import examples

    [a, b] = examples("Check `run(True).flag == 1` and `run(1)['flag'] is None`", "run")
    assert (a["inputs"], a["selector"], a["expected"]) == ("True", "flag", "== 1")
    assert (b["inputs"], b["selector"], b["expected"]) == ("1", "['flag']", "is None")
    for text in ("other(1) == 2", "run(x) == 2", "run(1) == 1 == 2", "run(1) == other()", "run(bad", "run(3) != 4"):
        assert not list(examples(f"`{text}`", "run"))
    assert not list(examples("``run(1) == 2``", "run"))


def test_presence_is_a_conflict_only_with_explicit_none_for_the_same_result():
    from types import SimpleNamespace

    from scripts.atlas.criteria import compare, examples

    row = observed("assert invoke(1) is not None")
    row.update(source="test_app.py:2", target_read="app.py:7", result="passed", nodeid="test", run="abc")
    criteria = list(examples("`run(1) is None` `run(1).value is None` `run(1) == 3`", "run"))
    pairs = list(compare(criteria, [row], SimpleNamespace(address=str)))
    assert [r["status"] for r in pairs] == ["different_expectation", "presence_only", "presence_only"]
    row.update(observed("assert invoke(value) == 2"))
    assert {r["status"] for r in compare(criteria, [row], None)} == {"unresolved"}
    assert {r["status"] for r in compare(criteria, [], None)} == {"no_body"}
