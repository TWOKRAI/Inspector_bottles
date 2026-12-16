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
