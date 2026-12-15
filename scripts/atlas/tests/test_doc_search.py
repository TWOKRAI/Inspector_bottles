"""Offline checks for the optional, loopback-only document ranker."""

import pytest

from scripts.atlas import doc_search


def test_embeddings_separate_roots_models_and_changed_content(tmp_path, monkeypatch):
    folder = tmp_path / "cache"
    monkeypatch.setenv("ATLAS_EMBED_CACHE", str(folder))
    calls = []
    digest = "one"

    def api(route, payload=None):
        if route == "tags":
            return {"models": [{"name": model, "digest": digest} for model in doc_search.MODELS]}
        assert route == "embed" and payload["truncate"] is False
        calls.append(payload["input"])
        return {"embeddings": [[0, 1] if text == "beta" else [1, 0] for text in payload["input"]]}

    monkeypatch.setattr(doc_search, "_request", api)

    def rank(repo="first", model="bge-m3:latest", first="alpha"):
        scores, rev = doc_search._vectors(tmp_path / repo, model, "question", [first, "beta"])
        assert scores == [1, 0] and rev == digest

    rank()
    rank()
    assert calls == [["question"], ["alpha", "beta"], ["question"]]
    rank(first="updated")
    assert calls[-1] == ["updated"]
    rank("another")
    assert calls[-1] == ["alpha", "beta"]
    rank(model="qwen3-embedding:8b")
    assert calls[-2][0].startswith("Instruct:") and calls[-1] == ["alpha", "beta"]
    digest = "two"
    rank()
    assert calls[-1] == ["alpha", "beta"]
    assert all(b"question" not in p.read_bytes() and b"alpha" not in p.read_bytes() for p in folder.rglob("*.sqlite"))


def test_model_change_and_incomplete_batches_discarded(tmp_path, monkeypatch):
    monkeypatch.setenv("ATLAS_EMBED_CACHE", str(tmp_path / "cache"))
    snapshots = iter(("one", "two"))
    monkeypatch.setattr(doc_search, "_digest", lambda _: next(snapshots))
    monkeypatch.setattr(doc_search, "_request", lambda route, payload: {"embeddings": [[1, 2]]})
    with pytest.raises(ValueError, match="model changed"):
        doc_search._vectors(tmp_path / "repo", "bge-m3:latest", "query", ["text"])
    with pytest.raises(ValueError, match="incomplete"):
        doc_search._embed("bge-m3:latest", ["a", "b"])


def test_semantic_candidate_cannot_displace_literal_or_escape_scope(tmp_path, monkeypatch):
    (tmp_path / "a.md").write_text("# First\nneedle\n## Second\nalternative", encoding="utf-8")
    (tmp_path / "b.md").write_text("# Other\nneedle\n", encoding="utf-8")
    docs = [{"module": "a", "path": "a.md"}, {"module": "b", "path": "b.md"}]

    def vectors(root, model, query, passages):
        assert len(passages) == 2 and all("Other" not in x for x in passages)
        return [-0.5, 1.0], "abc"

    monkeypatch.setattr(doc_search, "_vectors", vectors)
    results, meta = doc_search.search_docs(tmp_path, docs, "a", "needle", "bge-m3:latest")
    assert [r["match"] for r in results] == ["exact", "semantic_candidate"]
    assert results[0]["line"] == 1 and results[1]["section"] == "second"
    assert meta["digest"] == "abc" and meta["mode"] == "hybrid"


def test_heading_and_late_word_mark_the_right_passage(tmp_path):
    (tmp_path / "a.md").write_text("# Заголовок\n" + "другое " * 70 + "индикатор\n" + "пусто " * 80, encoding="utf-8")
    docs = [{"module": "a", "path": "a.md"}]
    matches, _ = doc_search.search_docs(tmp_path, docs, "a", "Заголовок", None)
    assert len(matches) == 1 and matches[0]["line"] == 1
    terms, _ = doc_search.search_docs(tmp_path, docs, "a", "где горит индикатор", None)
    assert terms[0]["match"] == "terms" and "индикатор" in terms[0]["excerpt"]
