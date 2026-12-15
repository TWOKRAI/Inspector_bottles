"""Границы и источники Markdown-выдержек локального справочника."""

from __future__ import annotations

from pathlib import Path

import pytest

from scripts.atlas.manual import build_manual, document_chunks
from scripts.atlas.tests.conftest import GitRepo


def test_verify_ignored_docs_and_foreign_module_before_embedding(repo):
    from scripts.atlas.manual import verified_documents

    repo.write(".gitignore", "hidden.md\n")
    repo.write("hidden.md", "# Alpha")
    repo.write("other/README.md", "# Beta")
    modules = [{"id": "a", "paths": ["a/"], "docs": ["hidden.md"]}, {"id": "b", "paths": ["other/"], "docs": []}]
    docs, _ = build_manual(repo.path, modules)
    verified = verified_documents(repo.path, modules, docs, "a")
    assert [row["path"] for row in verified] == ["hidden.md"]
    with pytest.raises(ValueError):
        verified_documents(repo.path, modules, [dict(row, module="a") for row in docs], "a")
    repo.write("hidden.md", "# Gamma")
    with pytest.raises(ValueError):
        verified_documents(repo.path, modules, docs, "a")
    with pytest.raises(ValueError):
        document_chunks(repo.path, verified, "a")


def test_document_chunks_respect_size_and_inclusive_source_lines(repo: GitRepo) -> None:
    path = "guide.md"
    intro = "а" * 349 + "\n" + "б" * 350
    body = intro + "\n\n# Работа\n" + "в" * 1401 + "\n\nКонец.\n\n"
    (repo.path / path).write_bytes(body.replace("\n", "\r\n").encode("utf-8-sig"))
    repo.write("blank.md", "\n  \n\t\n")
    docs = [{"path": path, "module": "unit", "title": "Справка"}, {"path": "blank.md", "module": "unit"}]

    chunks = document_chunks(repo.path, docs, "unit")
    assert [(row["line"], row["end_line"], row["text"]) for row in chunks] == [
        (1, 2, intro),
        (4, 4, "# Работа"),
        (5, 5, "в" * 700),
        (5, 5, "в" * 700),
        (5, 7, "в\n\nКонец."),
    ]
    assert [(row["section"], row["title"]) for row in chunks] == [("", "Справка"), *[("работа", "Работа")] * 4]
    assert all(row["path"] == path and len(row["text"]) <= 700 for row in chunks)


def test_document_chunks_use_manual_slugs_for_headings_and_keep_fenced_examples(repo: GitRepo) -> None:
    path = "docs/guide.md"
    repo.write(
        path,
        "# Раздел\n\n````md\n```\n# Ложный заголовок\n`````\n\nРаздел\n------\n\n## `Раздел`\n\nТекст.\n",
    )
    docs, pages = build_manual(repo.path, [{"id": "unit", "paths": ["docs/"], "docs": []}])
    chunks = document_chunks(repo.path, docs, "unit")

    assert (
        [row["section"] for row in chunks]
        == [h["id"] for h in docs[0]["headings"]]
        == ["раздел", "раздел-1", "раздел-2"]
    )
    assert [row["line"] for row in chunks] == [1, 8, 11]
    assert [row["end_line"] for row in chunks] == [6, 9, 13]
    assert "# Ложный заголовок" in chunks[0]["text"]
    assert all(f'id="md-{row["section"]}"' in pages[path] for row in chunks)


def test_document_chunks_read_only_registered_docs_of_selected_module(
    repo: GitRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = "docs/only.md"
    repo.write(path, "[По ссылке](unregistered.md)\n\n[Внешняя](https://example.invalid/)\n")
    repo.write("docs/unregistered.md", "# Постороннее\n")
    repo.write("docs/other.md", "# Соседний модуль\n")
    read_bytes = Path.read_bytes

    def read_local(file: Path) -> bytes:
        assert file == repo.path / path
        return read_bytes(file)

    monkeypatch.setattr(Path, "read_bytes", read_local)
    docs = [{"path": path, "module": "unit"}, {"path": "docs/other.md", "module": "other"}]
    chunks = document_chunks(repo.path, docs, "unit")
    assert [row["path"] for row in chunks] == [path]
    assert chunks[0]["text"] == "[По ссылке](unregistered.md)\n\n[Внешняя](https://example.invalid/)"


def test_document_chunks_skip_symlink_files_and_directories(repo: GitRepo) -> None:
    outside = repo.path.parent / "outside"
    outside.mkdir()
    (outside / "outside.md").write_text("# Вне корня\n", encoding="utf-8")
    repo.write("local.md", "# В корне\n")
    try:
        (repo.path / "file-link.md").symlink_to(repo.path / "local.md")
        (repo.path / "directory-link").symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Символьные ссылки недоступны: {exc}")
    docs = [
        {"path": path, "module": "unit"}
        for path in ("file-link.md", "directory-link/outside.md", "../outside/outside.md", "local.md", "absent.md")
    ]
    assert [row["path"] for row in document_chunks(repo.path, docs, "unit")] == ["local.md"]
