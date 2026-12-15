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
