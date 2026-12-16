"""Проверки каталога тестов на изолированном Git-репозитории."""

from __future__ import annotations

from scripts.atlas.test_catalog import build_tests
from scripts.atlas.tests.conftest import GitRepo

_MODULES = [{"id": "pkg", "paths": ["pkg/"]}, {"id": "nested", "paths": ["pkg/nested/"]}]


def test_catalog_extracts_source_and_test_expressions(repo: GitRepo) -> None:
    code = '''import pytest
raise RuntimeError("importing the tests is forbidden")


class TestNumbers:
    @pytest.mark.parametrize("value", [1, 2])
    async def test_result(self, value):
        """Returns a doubled value."""
        factor = 2
        result = await double(value, factor)
        assert result == value * factor

    def test_error(self):
        with pytest.raises(ValueError):
            double(None, 2)


class NumberCase(unittest.TestCase):
    def test_assert_equal(self):
        self.assertEqual(double(2, 2), 4)
'''
    repo.write("pkg/nested/numbers_test.py", code)
    cards, sources, gaps = build_tests(repo.path, _MODULES)
    assert gaps == []
    first, error, equal = cards
    assert first == {
        "id": "pkg/nested/numbers_test.py::TestNumbers::test_result",
        "path": "pkg/nested/numbers_test.py",
        "module": "nested",
        "line": 7,
        "definition_line": 6,
        "name": "TestNumbers.test_result",
        "description": "Returns a doubled value.",
        "inputs": [
            "pytest.mark.parametrize('value', [1, 2])",
            "value",
            "factor = 2",
            "result = await double(value, factor)",
        ],
        "actions": ["double(value, factor)"],
        "expected": ["assert result == value * factor"],
        "facts": [{"actual": "result", "operator": "==", "expected": "value * factor"}],
    }
    assert sources[first["id"]] == "".join(code.splitlines(keepends=True)[5:11])
    assert error["actions"] == ["double(None, 2)"]
    assert error["expected"] == ["pytest.raises(ValueError)"]
    assert error["facts"] == [{"actual": "double(None, 2)", "operator": "raises", "expected": "ValueError"}]
    assert equal["actions"] == ["double(2, 2)"]
    assert equal["expected"] == ["self.assertEqual(double(2, 2), 4)"]
    assert equal["facts"] == [{"actual": "double(2, 2)", "operator": "==", "expected": "4"}]


def test_catalog_respects_git_scope_and_reports_parse_gap(repo: GitRepo) -> None:
    test = "def test_true():\n    assert True\n"
    repo.write(".gitignore", "ignored_test.py\n")
    repo.write("pkg/test_tracked.py", test)
    repo.write("pkg/test_deleted.py", test)
    repo.commit("test catalog base")
    (repo.path / "pkg/test_deleted.py").unlink()
    repo.write("pkg/new_test.py", test)
    repo.write("pkg/test_bad.py", "def test_broken(:\n")
    repo.write("pkg/ignored_test.py", test)
    repo.write("pkg/tests/support.py", test)
    repo.write("elsewhere/test_other.py", test)
    repo.write("pkg/test_link.py", test)
    blob = repo.git("hash-object", "-w", "pkg/test_link.py")
    repo.git("update-index", "--add", "--cacheinfo", f"120000,{blob},pkg/test_link.py")

    cards, sources, gaps = build_tests(repo.path, _MODULES)
    assert [card["path"] for card in cards] == ["pkg/new_test.py", "pkg/test_tracked.py"]
    assert list(sources) == [card["id"] for card in cards]
    assert gaps == [{"path": "pkg/test_bad.py", "module": "pkg", "reason": "SyntaxError"}]


def test_catalog_keeps_full_code_when_display_values_are_truncated(repo: GitRepo) -> None:
    code = "def test_many_items():\n    value = " + repr("x" * 180) + "\n"
    code += "".join(f"    assert subject({n}) == value\n" for n in range(7))
    repo.write("pkg/test_many_items.py", code)
    [card], sources, _ = build_tests(repo.path, _MODULES)
    assert card["inputs"][0].endswith("…")
    assert "… ещё 2" == card["expected"][-1] == card["actions"][-1]
    assert sources[card["id"]] == code


def test_duplicate_id_reports_gap_and_keeps_effective_definition(repo: GitRepo) -> None:
    path = "pkg/test_duplicate.py"
    first = "def test_duplicate():\n    assert True\n\n"
    second = "def test_duplicate(value):\n    assert value is None\n"
    repo.write(path, first + second)
    [card], sources, gaps = build_tests(repo.path, _MODULES)
    assert gaps == [{"path": path, "module": "pkg", "reason": "duplicate_test_id"}]
    assert card["line"] == 4
    assert card["facts"] == [{"actual": "value", "operator": "is", "expected": "None"}]
    assert sources[card["id"]] == second


def test_conditional_results_and_marks_remain_distinct(repo: GitRepo) -> None:
    repo.write(
        "pkg/test_branch.py",
        """pytestmark = pytest.mark.skipif(no_gpu, reason="нет GPU")
@pytest.mark.xfail(reason="known issue")
class TestReply:
    @pytest.mark.skip(reason="legacy")
    def test_select(self, ok):
        # Ответ зависит от параметра.
        if ok:
            assert reply == ACK
        else:
            assert reply == NAK
""",
    )
    [card], _, _ = build_tests(repo.path, _MODULES)
    assert card["comment"] == "Ответ зависит от параметра."
    assert [f["condition"] for f in card["facts"]] == ["if ok", "if not (ok)"]
    assert card["expected"] == ["[if ok] assert reply == ACK", "[if not (ok)] assert reply == NAK"]
    assert card["marks"] == [
        "pytest.mark.skipif(no_gpu, reason='нет GPU')",
        "pytest.mark.xfail(reason='known issue')",
        "pytest.mark.skip(reason='legacy')",
    ]


def test_loop_examples_are_static_inputs_and_assertions_keep_their_scope(repo: GitRepo) -> None:
    repo.write(
        "pkg/test_loop.py",
        """async def test_filter(storage):
    for label, ts in (("a", 30.0), ("b", 10.0)):
        storage.write(label, ts)
        assert ts > 0
    else:
        assert len(storage) == 2
    assert storage.purge() == 1
    if enabled:
        async for message in stream():
            assert message == "ok"
    def hidden():
        for value in (1, 2): pass
""",
    )
    [card], _, gaps = build_tests(repo.path, _MODULES)
    assert not gaps
    assert card["inputs"] == [
        "storage",
        "for@2 (label, ts) in (('a', 30.0), ('b', 10.0))",
        "[if enabled] async for@9 message in stream()",
    ]
    assert card["actions"] == [
        "[for@2 (label, ts)] storage.write(label, ts)",
        "[for@2 (label, ts) / else] len(storage)",
        "storage.purge()",
        "[if enabled] stream()",
    ]
    assert [f.get("condition") for f in card["facts"]] == [
        "for@2 (label, ts) / else",
        None,
        "if enabled / async for@9 message",
    ]


def test_shared_suite_keeps_one_card_at_the_definition(repo: GitRepo) -> None:
    path = "pkg/tests/support.py"
    repo.write(
        path,
        """raise RuntimeError('must never import')
pytestmark = pytest.mark.skipif(flag)
class Suite:
    @pytest.mark.parametrize("value", [1, 2])
    @pytest.mark.xfail
    async def test_result(self, value):
        assert value == 1
class Other:
    def test_result(self): pass
def test_hidden(): pass
""",
    )
    repo.write("pkg/tests/test_one.py", "from .support import Suite as Base\nclass TestOne(Base): pass\n")
    repo.write("pkg/nested/two_test.py", "import pkg.tests.support as lib\nclass TestTwo(lib.Suite): pass\n")
    [card], sources, gaps = build_tests(repo.path, _MODULES)
    assert not gaps
    assert card["id"] == path + "::Suite::test_result"
    assert card["module"] == "pkg" and card["shared"] is True
    assert (card["definition_line"], card["line"]) == (4, 6)
    assert card["marks"] == ["pytest.mark.skipif(flag)", "pytest.mark.xfail"]
    assert card["expected"] == ["assert value == 1"]
    assert sources[card["id"]].startswith("    @pytest.mark.parametrize")


def test_only_direct_bases_in_git_visible_test_sources(repo: GitRepo) -> None:
    repo.write(".gitignore", "ignored.py\n")
    repo.write("pkg/tests/ignored.py", "invalid Python\n")
    repo.write("pkg/production.py", "class Suite:\n    def test_endpoint(self): pass\n")
    repo.write("pkg/tests/support.py", "class Suite:\n    def test_contract(self): pass\n")
    repo.write("pkg/tests/link.py", "invalid Python\n")
    blob = repo.git("hash-object", "-w", "pkg/tests/link.py")
    repo.git("update-index", "--add", "--cacheinfo", f"120000,{blob},pkg/tests/link.py")
    repo.write(
        "pkg/tests/test_app.py",
        """from .ignored import A
from .link import B
from .support import Suite
from pkg.production import Suite as C
if flag:
    Suite = replacement
class TestAdapter(A, B, C, Suite):
    def test_local(self): pass
""",
    )
    [card], _, gaps = build_tests(repo.path, _MODULES)
    assert not gaps and "shared" not in card
    assert card["name"] == "TestAdapter.test_local"


def test_shared_base_also_in_a_test_file_does_not_duplicate_a_card(repo: GitRepo) -> None:
    repo.write(
        "pkg/test_common.py",
        "class TestBase:\n    def test_a(self): pass\nclass Suite:\n    def test_b(self): pass\n",
    )
    repo.write("pkg/test_use.py", "from .test_common import TestBase, Suite\nclass TestUse(TestBase, Suite): pass\n")
    cards, _, gaps = build_tests(repo.path, _MODULES)
    assert not gaps
    assert [t["name"] for t in cards] == ["TestBase.test_a", "Suite.test_b"]
    assert all(t["shared"] for t in cards)


def test_unresolved_suites_do_not_offer_an_unrelated_definition(repo: GitRepo) -> None:
    source = "class Suite:\n    def test_contract(self): pass\n"
    repo.write("pkg/tests/duplicate.py", source * 2)
    repo.write("pkg/tests/rebound.py", source + "Suite = other\n")
    repo.write("pkg/tests/ambiguous.py", source)
    repo.write("pkg/tests/ambiguous/__init__.py", source)
    repo.write("pkg/tests/broken.py", "class Suite(\n")
    repo.write("pkg/tests/unrelated.py", "invalid Python\n")
    repo.write(
        "pkg/tests/test_claims.py",
        """from .duplicate import Suite as A
from .rebound import Suite as B
from .ambiguous import Suite as C
from .broken import Suite as D
class TestAdapter(A, B, C, D): pass
""",
    )
    cards, sources, gaps = build_tests(repo.path, _MODULES)
    assert not cards and not sources
    assert gaps == [{"path": "pkg/tests/broken.py", "module": "pkg", "reason": "SyntaxError"}]
