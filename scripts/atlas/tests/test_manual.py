"""Markdown-справочник использует Git worktree и локальные маршруты."""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import quote

import pytest

from scripts.atlas.manual import build_manual
from scripts.atlas.tests.conftest import GitRepo


class _Elements(HTMLParser):
    def __init__(self, html: str) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict]] = []
        self.feed(html)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))


def test_manual_links_headings_and_rendering(repo: GitRepo) -> None:
    from hashlib import sha256

    origin = "module/Readme.md"
    target = "module/Справка о модуле.md"
    repo.write(
        origin,
        "# Тест **справки**\n\n## Подробности\n\n## Подробности\n\n"
        f"[Справка](<{target.split('/', 1)[1]}#Быстрый-старт>)\n\n"
        "[Подраздел](#подробности-1)\n\n"
        "| Ячейка |\n| --- |\n| значение |\n\n"
        "[Сеть](https://example.invalid/path) <https://example.invalid>\n\n"
        "[Исходник](worker.py) [Вне проекта](../../outside.md) [Нет файла](absent.md)\n\n"
        "![Описание картинки](https://example.invalid/image.jpg)\n\n"
        "<script>alert(1)</script>\n\n<img src='external.jpg' onerror='alert(1)'>\n",
    )
    repo.write("module/worker.py", "")
    repo.commit("main document")
    repo.write(target, "# Быстрый старт\n\nТекст незакоммиченной справки.\n")
    metadata, pages = build_manual(repo.path, [{"id": "module", "paths": ["module/"], "docs": []}])

    assert metadata[0] == {
        "sha256": sha256((repo.path / origin).read_bytes()).hexdigest(),
        "path": origin,
        "module": "module",
        "title": "Тест справки",
        "headings": [
            {"id": "тест-справки", "title": "Тест справки", "level": 1},
            {"id": "подробности", "title": "Подробности", "level": 2},
            {"id": "подробности-1", "title": "Подробности", "level": 2},
        ],
    }
    assert set(pages) == {origin, target}
    elements = _Elements(pages[origin]).tags
    assert [(tag, attrs["id"]) for tag, attrs in elements if "id" in attrs] == [
        ("h1", "md-тест-справки"),
        ("h2", "md-подробности"),
        ("h2", "md-подробности-1"),
    ]
    assert [attrs["href"] for tag, attrs in elements if tag == "a"] == [
        f"#doc={quote(target, safe='')}&section={quote('быстрый-старт', safe='')}",
        f"#doc={quote(origin, safe='')}&section={quote('подробности-1', safe='')}",
    ]
    assert "Описание картинки" in pages[origin]
    assert "&lt;script&gt;" in pages[origin]
    assert {tag for tag, _ in elements}.isdisjoint({"img", "script"})
    assert "<table>" in pages[origin]


def test_manual_includes_declared_docs_and_omits_unavailable_files(
    repo: GitRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo.write(".gitignore", "notes/\n")
    repo.write("module/removed.md", "# Удалённый документ\n")
    repo.write("module/link.md", "../outside.md")
    repo.commit("tracked files")
    (repo.path / "module/removed.md").unlink()
    oid = repo.git("rev-parse", ":module/link.md")
    repo.git("update-index", "--cacheinfo", f"120000,{oid},module/link.md")
    repo.write("notes/declared.md", "## Локальная инструкция\n\n[Удалённый](../module/removed.md)\n")
    repo.write("notes/unlisted.md", "# Файл вне списка\n")
    unrelated = "docs/unowned.md"
    plan = "plans/not-a-manual.md"
    repo.write(unrelated, "# У файла нет модуля\n")
    repo.write(plan, "# План вне справочника\n")
    (repo.path.parent / "outside.md").write_text("# Вне корня\n", encoding="utf-8")
    read_bytes = Path.read_bytes

    def read_local(path: Path) -> bytes:
        assert path not in {repo.path / unrelated, repo.path / plan}
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_local)

    metadata, pages = build_manual(
        repo.path,
        [
            {
                "id": "module",
                "paths": ["module/"],
                "docs": ["notes/declared.md", "module/link.md", "notes/absent.md", "../outside.md", plan],
            }
        ],
    )
    assert [(row["path"], row["module"], row["title"]) for row in metadata] == [
        ("notes/declared.md", "module", "Локальная инструкция")
    ]
    assert set(pages) == {"notes/declared.md"}
    assert "href" not in pages["notes/declared.md"]
