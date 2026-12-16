"""Module-scoped documentation search. Only explicit semantic queries use local Ollama."""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import re
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

MODELS = ("qwen3-embedding:0.6b", "bge-m3:latest", "qwen3-embedding:4b", "qwen3-embedding:8b")


def _request(route: str, payload: dict | None = None) -> dict:
    # Fixed loopback, no proxies, redirects, model downloads or external provider.
    port = int(os.environ.get("ATLAS_OLLAMA_PORT", "11434"))
    if not 1 <= port <= 65535:
        raise ValueError("invalid local port")
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=60)) as client:
        body = json.dumps(payload, ensure_ascii=False).encode() if payload else None
        client.request("POST" if body else "GET", "/api/" + route, body, {"Content-Type": "application/json"})
        response = client.getresponse()
        if response.status != 200:
            raise OSError("local model unavailable")
        result = json.loads(response.read())
        if not isinstance(result, dict):
            raise ValueError("expected local JSON response")
        return result


def _digest(model: str) -> str:
    for row in _request("tags")["models"]:
        if row["name"] == model and row["digest"]:
            return row["digest"]
    raise OSError("model not installed")


def _embed(model: str, inputs: list[str]) -> list[list[float]]:
    vectors = _request("embed", {"model": model, "input": inputs, "truncate": False})["embeddings"]
    if len(vectors) != len(inputs):
        raise ValueError("incomplete embeddings")
    return vectors


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _vectors(root: Path, model: str, query: str, passages: list[str]) -> tuple[list[float], str]:
    if model not in MODELS:
        raise ValueError("unknown local model")
    digest = _digest(model)
    if model.startswith("qwen3-"):
        query = "Instruct: Retrieve technical documentation that answers the question\nQuery: " + query
    (question,) = _embed(model, [query])
    directory = Path(os.environ.get("ATLAS_EMBED_CACHE") or Path.home() / ".cache" / "atlas-embeddings")
    directory = (directory / _hash(os.path.normcase(str(root.resolve())))).resolve()
    if directory.is_relative_to(root.resolve()):
        raise ValueError("expected external embedding cache")
    directory.mkdir(parents=True, exist_ok=True)
    # Only content hashes and document vectors are cached. Paths and line numbers always come from Markdown.
    with closing(sqlite3.connect(directory / "docs.sqlite")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS docs (key TEXT PRIMARY KEY, vec TEXT NOT NULL)")
        keys = [_hash(json.dumps([model, digest, text])) for text in passages]
        existing = {}
        for key in keys:
            found = db.execute("SELECT vec FROM docs WHERE key=?", (key,)).fetchone()
            if found:
                existing[key] = json.loads(found[0])
        missing = {key: text for key, text in zip(keys, passages, strict=True) if key not in existing}
        pending = list(missing)
        for start in range(0, len(pending), 12):
            batch = pending[start : start + 12]
            vectors = _embed(model, [missing[key] for key in batch])
            existing.update(zip(batch, vectors, strict=True))
        if _digest(model) != digest:
            raise ValueError("model changed")
        similarity = []
        for key in keys:
            vec = existing[key]
            denom = math.hypot(*question) * math.hypot(*vec)
            if not denom or not math.isfinite(denom):
                raise ValueError("invalid vector")
            similarity.append(math.sumprod(question, vec) / denom)
        db.executemany("INSERT OR REPLACE INTO docs VALUES (?,?)", [(k, json.dumps(existing[k])) for k in pending])
    return similarity, digest


def _term(word: str) -> str:
    # A weak hint for Cyrillic words only. Preserve short words and code identifiers.
    return re.sub(r"^([а-яё]{4,}?)(ами|ями|ах|ях|ов|ев|ам|ям|ом|ем|ой|ей|[аеиоуыьяю])$", r"\1", word)


def _matches(text, words, keys):
    """Keep the first best spelling per query key, independent of repetition."""
    found = {}
    for token in re.finditer(r"\w+", text):
        word = token.group()
        key = _term(word)
        if key in keys:
            literal = word in words
            if key not in found or literal and not found[key][0]:
                found[key] = (literal, word, token.start())
    return found


def _position(chunk, offset):
    """Map a casefolded, whitespace-normalized position back to Markdown and excerpt."""
    start = 0
    for index, line in enumerate(chunk["text"].split("\n"), chunk["line"]):
        part = " ".join(line.split())
        if part:
            size = len(part.casefold())
            if offset < size:
                for i, char in enumerate(part):
                    offset -= len(char.casefold())
                    if offset < 0:
                        return index, start + i
            start += len(part) + 1
            offset -= size + 1
    return chunk["line"], 0


def search_docs(root: Path, docs: list[dict], module: str, question: str, model: str | None) -> tuple[list[dict], dict]:
    from scripts.atlas.manual import document_chunks

    chunks = document_chunks(root, docs, module)
    meta = {"mode": "text", "fallback": None, "module": module, "candidates_only": True, "lexical_hits": 0}
    query = " ".join(question.casefold().split())
    phrase = re.compile(r"(?<!\w)" + re.escape(query) + r"(?!\w)")
    words = set(re.findall(r"\w{3,}", query)) - {"как", "что", "для", "где", "при", "the", "how", "for", "and"}
    passages = [c["title"] + "\n" + c["text"] for c in chunks]
    scores = [0.0] * len(chunks)
    if model and chunks:
        try:
            scores, digest = _vectors(root, model, question, passages)
            meta.update(mode="hybrid", model=model, digest=digest)
        except (OSError, ValueError, TypeError, KeyError, OverflowError, http.client.HTTPException, sqlite3.Error):
            meta["fallback"] = "embedding_unavailable"
    keys = {_term(word) for word in words}
    texts = [" ".join(c["text"].split()) for c in chunks]
    matches = [_matches(text.casefold(), words, keys) for text in texts]
    has_literal = any(literal for found in matches for literal, _, _ in found.values())
    frequency = Counter(key for found in matches for key in found)
    weights = {key: 1 + math.log((1 + len(chunks)) / (1 + frequency[key])) for key in sorted(keys)}
    scale = sum(weights.values()) or 1
    ranked = []
    for c, text, found, similarity in zip(chunks, texts, matches, scores, strict=True):
        normalized = text.casefold()
        whole = phrase.search(normalized)
        exact = query in normalized
        # A long question can yield hundreds of weak hits from a single ending.
        # Retain this fallback when there are no literal terms anywhere in the module.
        if not exact and has_literal and len(keys) > 1 and len(found) == 1 and not next(iter(found.values()))[0]:
            found = {}
        if exact or found:
            meta["lexical_hits"] += 1
        if not exact and not found and meta["mode"] == "text":
            continue
        values = {key: weights[key] * (1 if literal else 0.7) for key, (literal, _, _) in found.items()}
        at = 0
        if whole:
            at = whole.start()
        elif exact:
            at = normalized.find(query)
        elif found:
            at = found[max(values, key=values.get)][2]
        terms = [word for literal, word, _ in found.values() if literal]
        forms = [word for literal, word, _ in found.values() if not literal]
        line, offset = _position(c, at)
        offset = max(0, offset - 48)
        excerpt = ("…" if offset else "") + text[offset : offset + 210] + ("…" if len(text) > offset + 210 else "")
        result = {k: c[k] for k in ("path", "section", "line", "end_line")}
        result.update(
            kind="doc",
            source=f"{c['path']}:{c['line']}-{c['end_line']}",
            excerpt=excerpt,
            title=c["title"][:120],
            match="exact" if exact else "terms" if terms else "forms?" if forms else "semantic_candidate",
            terms=terms,
            forms=forms,
        )
        if exact or found:
            result["match_line"] = line
        rank = (bool(whole), exact, similarity + 0.18 * math.fsum(values.values()) / scale)
        ranked.append((rank, result))
    return [result for _, result in sorted(ranked, key=lambda pair: pair[0], reverse=True)], meta
