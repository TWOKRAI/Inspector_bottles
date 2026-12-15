from scripts.atlas.consistency import inspect_links, findings
from markdown_it import MarkdownIt


def test_local_source_addresses_ignore_code_web_and_external_paths(tmp_path):
    text = """[good](app.py#L1)
[old](app.py#L1-L5)

[deleted](gone.py#L3)
[web](https://example.org/not.py#L5) [outside](../../gone.py#L1)

`[sample](missing.py#L4)`
"""
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("ok\n", encoding="utf8")
    rows = inspect_links(tmp_path, "src/README.md", MarkdownIt().parse(text))
    assert [(r["code"], r["target"]) for r in rows] == [
        ("source_range_invalid", "src/app.py#L1-L5"),
        ("source_missing", "src/gone.py#L3"),
    ]
    assert rows[-1]["source"] == "src/README.md:4"
    visible = inspect_links(tmp_path, "src/README.md", MarkdownIt().parse(text), {"src/app.py"})
    assert [r["source"] for r in visible] == ["src/README.md:2", "src/README.md:4"]
    assert visible[-1]["code"] == "source_not_indexed"


def test_duplicate_ids_and_test_gaps_are_not_execution_or_a_closed_task(tmp_path):
    plan = tmp_path / "plans/a/plan.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("# A\n\n## Порядок выполнения\n\n- Task 1.1: X [PENDING]\n- Task 1.1: Y [DONE]\n", "utf8")
    link = {"plan": "a", "task": "1.1", "group": "active", "module": "m", "brief": "b.md"}
    link["plan_path"] = "plans/a/plan.md"
    archived = dict(link, plan_path="plans/_archive/a/plan.md", group="history")
    issues = findings(
        tmp_path, [link, archived], [], [{"module": "m", "path": "test_a.py", "reason": "duplicate_test_id"}]
    )
    assert {r["code"] for r in issues} == {"DUP_ID", "duplicate_test_id"}
    assert link["group"] == "conflict"
    assert all(r["source"] for r in issues)
    assert archived["group"] == "history"
