"""Приёмочные тесты `atlas trace` на изолированном Git-репозитории."""

from __future__ import annotations

import json
from collections.abc import Callable
from contextlib import closing

import pytest

from scripts.atlas import store
from scripts.atlas.tests.conftest import GitRepo, Result


@pytest.fixture
def chain(repo: GitRepo) -> GitRepo:
    repo.write(".git/info/exclude", "/data/\n")
    repo.write("a.py", "from b import middle\n\ndef start(value: int) -> int:\n    return middle(value)\n")
    repo.write("b.py", "from c import finish\n\ndef middle(value):\n    return finish(value)\n")
    repo.write("c.py", "def finish(value: int) -> int:\n    return value\n")
    repo.write("imports_only.py", "from c import finish\n")
    repo.write("d.py", "from e import right\n\ndef left():\n    right()\n")
    repo.write("e.py", "from d import left\n\ndef right():\n    left()\n")
    repo.write("duplicate_a.py", "def duplicate():\n    return 1\n")
    repo.write("duplicate_b.py", "def duplicate():\n    return 2\n")
    repo.write("opaque.py", "def opaque(obj):\n    return obj.finish(1)\n")
    repo.commit("static trace fixture")
    repo.git("branch", "-m", "feature")
    return repo


def _record(result: Result) -> dict:
    assert result.code == 0, result.err
    assert not result.err
    assert len(result.out.splitlines()) == 1
    return json.loads(result.out)


def _steps(record: dict) -> list[tuple[str, str, int]]:
    return [(edge["source"], edge["target"], edge["depth"]) for edge in record["edges"]]


def test_call_trace_walks_both_directions_and_needs_no_registry(chain: GitRepo, atlas: Callable[..., Result]) -> None:
    first = ("a.py::start", "b.py::middle", 1)
    one = _record(atlas(chain, "trace", "start", "--kind", "call"))
    assert _steps(one) == [first]
    assert one["snapshot"]["sha"] == chain.head
    [edge] = one["edges"]
    assert edge["kind"] == "call"
    assert (edge["site"]["path"], edge["site"]["line"]) == ("a.py", 4)
    assert "value: int" in one["nodes"]["a.py::start"]["signature"]
    assert one["nodes"]["b.py::middle"]["line"] == 3

    forward = _record(atlas(chain, "trace", "a.py::start", "--direction", "out", "--kind", "call", "--depth", "2"))
    assert _steps(forward) == [first, ("b.py::middle", "c.py::finish", 2)]
    reverse = _record(atlas(chain, "trace", "c.py::finish", "--direction", "in", "--kind", "call", "--depth", "2"))
    assert _steps(reverse) == [("b.py::middle", "c.py::finish", 1), ("a.py::start", "b.py::middle", 2)]
    both = _record(atlas(chain, "trace", "b.py::middle", "--kind", "call"))
    assert _steps(both) == [first, ("b.py::middle", "c.py::finish", 1)]
    db = chain.path / "data" / "atlas.sqlite"
    if db.exists():
        with closing(store.connect(db)) as con:
            assert con.execute("SELECT COUNT(*) FROM builds").fetchone()[0] == 0


def test_within_filters_the_group_and_cycle_terminates(chain: GitRepo, atlas: Callable[..., Result]) -> None:
    group = _record(atlas(chain, "trace", "a.py::start", "b.py::middle", "--within", "--kind", "call", "--depth", "2"))
    assert _steps(group) == [("a.py::start", "b.py::middle", 1)]

    cycle = _record(atlas(chain, "trace", "d.py::left", "--direction", "out", "--kind", "call", "--depth", "5"))
    assert _steps(cycle) == [("d.py::left", "e.py::right", 1), ("e.py::right", "d.py::left", 2)]
    assert cycle["page"]["total"] == 2


def test_import_without_call_and_repeatable_import_roots(chain: GitRepo, atlas: Callable[..., Result]) -> None:
    chain.write("src/demo.py", "def sample():\n    return 1\n")
    chain.write("extra/consumer.py", "from demo import sample\n")
    sha = chain.commit("two import roots")
    result = atlas(
        chain,
        "--ref",
        sha,
        "trace",
        "src/demo.py::sample",
        "--root",
        str(chain.path / "src"),
        "--kind",
        "import",
        "--kind",
        "call",
        "--import-root",
        "src",
        "--import-root",
        "extra",
        "--format",
        "json",
        cwd=chain.path.parent,
    )
    trace = _record(result)
    assert trace["snapshot"]["sha"] == sha
    [edge] = trace["edges"]
    assert edge["kind"] == "import"
    assert (edge["site"]["path"], edge["site"]["line"]) == ("extra/consumer.py", 1)
    assert edge["target"] == "src/demo.py::sample"


def test_cursor_is_bound_to_request_and_sha(chain: GitRepo, atlas: Callable[..., Result]) -> None:
    query = ("trace", "a.py::start", "--direction", "out", "--kind", "call", "--depth", "2")
    full = _record(atlas(chain, *query))
    args = (*query, "--limit", "1")
    first = atlas(chain, *args)
    assert atlas(chain, *args).out == first.out
    first_page = _record(first)
    assert first_page["page"]["total"] == 2
    cursor = first_page["page"]["next_cursor"]
    assert cursor
    second_page = _record(atlas(chain, *args, "--cursor", cursor))
    assert first_page["edges"] + second_page["edges"] == full["edges"]
    assert second_page["page"]["next_cursor"] is None

    changed = ("trace", "b.py::middle", *args[2:])
    reject = atlas(chain, *changed, "--cursor", cursor)
    assert reject.code == 2 and not reject.out and "cursor" in reject.err.lower()

    pinned = chain.head
    chain.write("unrelated.md", "advance HEAD\n")
    chain.commit("new snapshot")
    reject = atlas(chain, *args, "--cursor", cursor)
    assert reject.code == 2 and not reject.out and "cursor" in reject.err.lower()
    pinned_second = _record(atlas(chain, *args, "--ref", pinned, "--cursor", cursor))
    assert pinned_second["snapshot"]["sha"] == pinned
    assert pinned_second["edges"] == second_page["edges"]


def test_ambiguous_names_return_exact_candidates(chain: GitRepo, atlas: Callable[..., Result]) -> None:
    result = _record(atlas(chain, "trace", "duplicate"))
    assert result["edges"] == []
    assert {candidate["id"] for candidate in result["candidates"]} == {
        "duplicate_a.py::duplicate",
        "duplicate_b.py::duplicate",
    }


def test_unknown_receiver_reports_the_break_in_the_chain(chain: GitRepo, atlas: Callable[..., Result]) -> None:
    trace = _record(atlas(chain, "trace", "opaque.py::opaque", "--direction", "out", "--kind", "call"))
    assert trace["edges"] == []
    [gap] = trace["gaps"]
    assert gap["reason"] == "unknown_receiver"
    assert (gap["site"]["path"], gap["site"]["line"]) == ("opaque.py", 2)


def test_stale_source_is_reported_without_reading_worktree_lines(chain: GitRepo, atlas: Callable[..., Result]) -> None:
    chain.write("a.py", "\ndef start():\n    return None\n")
    trace = _record(atlas(chain, "trace", "a.py::start", "--direction", "out", "--kind", "call"))
    assert trace["snapshot"]["sha"] == chain.head
    assert "a.py" in trace["stale"]
    assert _steps(trace) == [("a.py::start", "b.py::middle", 1)]
    assert trace["edges"][0]["site"]["line"] == 4
    assert trace["nodes"]["a.py::start"]["line"] == 3


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (("a.py", "--direction", "up"), "--direction"),
        (("a.py", "--kind", "dynamic"), "--kind"),
        (("a.py", "--depth", "0"), "depth"),
        (("a.py", "--limit", "101"), "limit"),
        (("a.py", "--within"), "within"),
        (("absent.py",), "not found"),
    ],
)
def test_bad_request_has_stderr_and_no_json(
    chain: GitRepo, atlas: Callable[..., Result], args: tuple[str, ...], message: str
) -> None:
    result = atlas(chain, "trace", *args)
    assert result.code == 2
    assert not result.out
    assert message in result.err.lower()
