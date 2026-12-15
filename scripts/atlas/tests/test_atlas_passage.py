import json

import pytest

from scripts.atlas.tests.test_plan_index import _MODULES
from scripts.atlas.workspace import build_workspace
from scripts.atlas_passage import main, passage
from scripts.evaluate_atlas_search import grade


def test_source_and_cursor_are_scoped_to_workspace(repo, capsys):
    repo.write("modules.yaml", _MODULES)
    repo.write(".gitignore", "data/\n")
    repo.write("plans/one/plan.md", "# One\n\n- Task 1.1: Test [PENDING]\n")
    path = "src/service/README.md"
    repo.write(path, "# First\n" + "а" * 650 + "\n" + "б" * 200 + "\n# Second\nprivate")
    repo.commit("initial")
    build_workspace(repo.path)
    base = ["--root", str(repo.path), "--module", "service"]
    target = ["--source", path + ":1-2"]
    assert main(base + target) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["snapshot"]["head"] == repo.head
    cursor = ["--cursor", first["next_cursor"]]
    assert main(base + cursor) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["next_cursor"] is None and second["text"] == "б" * 200
    assert first["previous_cursor"] is None
    assert main(base + ["--cursor", second["previous_cursor"]]) == 0
    assert json.loads(capsys.readouterr().out) == first
    stamp = first["snapshot"]["inputs"]
    assert main(base + ["--source", second["source"], "--before", "--inputs", stamp]) == 0
    assert json.loads(capsys.readouterr().out) == first
    assert main(base + target + ["--before"]) == 2
    assert "start of section" in capsys.readouterr().err
    assert main(base + target + ["--after"]) == 0
    assert json.loads(capsys.readouterr().out) == second
    assert main(base + ["--source", second["source"], "--after"]) == 2
    assert "end of section" in capsys.readouterr().err
    assert main(base + ["--source", "../README.md:1-2"]) == 2
    assert "missing source" in capsys.readouterr().err
    assert main(base[:-1] + ["worker", *cursor]) == 2
    assert "cursor" in capsys.readouterr().err
    repo.write(path, "# First\n" + "в" * 650 + "\n" + "б" * 200 + "\n# Second\nprivate")
    assert main(base + cursor) == 2
    assert "stale" in capsys.readouterr().err
    build_workspace(repo.path)
    assert main(base + cursor) == 2
    assert "cursor" in capsys.readouterr().err
    assert main(base + ["--cursor", second["previous_cursor"]]) == 2
    assert "cursor" in capsys.readouterr().err
    assert main(base + target + ["--inputs", stamp]) == 2
    assert "inputs changed" in capsys.readouterr().err
    assert main(base + target) == 0
    assert json.loads(capsys.readouterr().out)["text"] != first["text"]
    repo.write("data/atlas.html", "damaged")
    assert main(base + target) == 2
    assert "damaged" in capsys.readouterr().err


def test_split_line_is_ambiguous_and_cursor_cannot_cross_files():
    row = dict(path="m.md", section="s", line=1, end_line=1, text="t")
    with pytest.raises(ValueError, match="ambiguous"):
        passage([row, row], "m.md:1-1", None, "stamp")
    first = passage([row, dict(row, path="n.md")], "m.md:1-1", None, "stamp")
    assert first["next_cursor"] is None


def test_before_cannot_wrap_or_leave_section():
    a = dict(path="m.md", section="s", line=1, end_line=1, text="a")
    b = dict(a, line=2, end_line=2, text="b")
    for chunks in ([a, b], [dict(b, path="n.md"), a], [dict(b, section="other"), a]):
        with pytest.raises(ValueError, match="start of section"):
            passage(chunks, "m.md:1-1", None, "stamp", before=True)
    with pytest.raises(ValueError, match="single direction"):
        passage([a, b], "m.md:1-1", None, "stamp", before=True, after=True)
    with pytest.raises(ValueError, match="single direction"):
        passage([a, b], None, "opaque", "stamp", before=True)


def test_grade_requires_correct_document_and_counts_negative_candidates():
    case = dict(id="case", kind="exact", path="m.md", line=9, end_line=11)
    row = dict(path="m.md", source="m.md:11-12", line=11, end_line=12, match="terms")
    wrong = dict(row, path="other.md")
    assert grade(case, [wrong, row])["rank"] == 2
    assert grade(case, [wrong] * 3 + [row])["rank"] is None
    assert grade(dict(case, kind="absent"), [row])["negative_with_candidates"] is True
    assert not grade(dict(case, kind="absent"), [])["negative_with_candidates"]
