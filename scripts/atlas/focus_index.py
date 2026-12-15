"""Optional worktree candidate index. SQLite never supplies evidence or executable code."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from pathlib import Path

from scripts.atlas.reading import verify_root
from scripts.atlas.tree import AtlasError, git, resolve
from scripts.atlas.workspace import SearchInputs, _fingerprint

_CACHE = "data/atlas-focus.bin"
_MAGIC = b"atlas-focus-1\n"
_LIMIT = 128 * 1024 * 1024
# FTS narrows the set. Case, delimiters and the complete literal are checked on actual bytes.
_ASCII = bytes(i if i < 128 else 32 for i in range(256))
_SCHEMA = """CREATE VIRTUAL TABLE words USING fts5(
    body, tokenize="ascii tokenchars '_'", content='', detail=none, columnsize=0
)"""


def _raw(root, rel):
    path = root / rel
    if path.resolve() != path or not path.is_file():
        return b""
    raw = path.read_bytes()
    return b"" if b"\0" in raw[:8000] else raw


def _encode(root, head, search):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(_SCHEMA)
        db.execute("CREATE TABLE files(path TEXT NOT NULL)")
        db.execute("CREATE TABLE snapshot(root TEXT, head TEXT, changes TEXT)")
        db.execute("INSERT INTO snapshot VALUES (?,?,?)", (str(root), head, json.dumps(search.changes)))
        # A sparse file may reappear without a diff or a new HEAD.
        paths = sorted(search.paths - search.unchecked)
        for row, rel in enumerate(paths, 1):
            raw = _raw(root, rel)
            db.execute("INSERT INTO files(rowid,path) VALUES (?,?)", (row, rel))
            db.execute("INSERT INTO words(rowid,body) VALUES (?,?)", (row, raw.translate(_ASCII).decode("ascii")))
        db.execute("INSERT INTO words(words) VALUES ('optimize')")
        db.commit()
        return db.serialize(), len(paths)


def build(root: Path) -> dict:
    root = root.resolve()
    verify_root(Path(git(root, "rev-parse", "--show-toplevel")).resolve(), root)
    head = resolve(root, "HEAD")
    search = SearchInputs()
    inputs = _fingerprint(root, head, search)
    dest = root / _CACHE
    if search.cache_tracked or dest.resolve() != dest or dest.is_symlink():
        raise AtlasError("unsafe focus index path")
    if dest.exists():
        with dest.open("rb") as stream:
            if stream.read(len(_MAGIC)) != _MAGIC:
                raise AtlasError("unrecognized file at focus index path")
    try:
        blob, count = _encode(root, head, search)
    except (sqlite3.Error, AttributeError) as exc:
        raise AtlasError("focus index requires SQLite FTS5 and serialization support") from exc
    if len(blob) > _LIMIT:
        raise AtlasError("focus index exceeds local size limit")
    current = SearchInputs()
    if (
        resolve(root, "HEAD") != head
        or inputs != _fingerprint(root, head, current)
        or current.paths != search.paths
        or current.cache_tracked
    ):
        raise AtlasError("inputs changed during focus indexing, repeat build")
    dest.parent.mkdir(exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=dest.parent, delete=False)
    pending = Path(tmp.name)
    try:
        with tmp:
            tmp.write(_MAGIC + hashlib.sha256(blob).digest())
            tmp.write(blob)
        for attempt in range(3):
            try:
                pending.replace(dest)
                break
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.05)
    finally:
        pending.unlink(missing_ok=True)
    return dict(engine="fts", files=count, bytes=dest.stat().st_size, head=head, inputs=inputs)


class Lookup:
    def __init__(self, root, db, head, search):
        self.root = root
        self.db = db
        path = root / _CACHE
        if path.resolve() != path or not path.is_file() or path.stat().st_size > _LIMIT + 64:
            raise ValueError("unavailable index")
        with path.open("rb") as stream:
            if stream.read(len(_MAGIC)) != _MAGIC:
                raise ValueError("unknown index")
            checksum = stream.read(32)
            blob = stream.read()
        if hashlib.sha256(blob).digest() != checksum:
            raise ValueError("damaged index")
        db.deserialize(blob)
        db.execute("PRAGMA query_only=ON")
        base, revision, saved = db.execute("SELECT root,head,changes FROM snapshot").fetchone()
        if base != str(root) or revision != head:
            raise ValueError("different checkout")
        old = json.loads(saved)
        changes = search.changes
        indexed = {row[0] for row in db.execute("SELECT path FROM files")}
        changed = {p for p in old.keys() | changes.keys() if old.get(p) != changes.get(p)}
        self.overlay = (changed | search.unchecked | (search.paths - indexed)) & search.paths
        self.valid = search.paths - self.overlay

    def candidates(self, *words):
        sql = "SELECT path FROM files WHERE rowid IN (SELECT rowid FROM words WHERE words MATCH ?)"
        query = " AND ".join(f'"{word}"' for word in words)
        hits = {row[0] for row in self.db.execute(sql, (query,))}
        return sorted((hits & self.valid) | self.overlay)

    def symbol(self, term):
        exact = re.compile(rb"(?<!\w)" + re.escape(term.encode()) + rb"(?!\w)")
        return [p for p in self.candidates(term) if exact.search(_raw(self.root, p))]

    def plans(self, path):
        # Only internal, delimited parts of the path are guaranteed to be full tokens.
        parts = re.findall(r"(?<=[/.-])[a-zA-Z0-9_]+(?=[/.-])", path)
        if not parts:
            return None
        terms = sorted(set(parts), key=len, reverse=True)[:4]
        return [
            p
            for p in self.candidates(*terms)
            if p.startswith("plans/") and p.endswith(".md") and path.encode() in _raw(self.root, p)
        ]


@contextmanager
def lookup(root, head, search, engine, symbol):
    if engine == "git" or search.cache_tracked or not symbol.isascii() or not (root / _CACHE).is_file():
        if engine == "fts":
            raise AtlasError("atlas focus: FTS needs an ASCII identifier and workspace --focus-index")
        yield None
        return
    with closing(sqlite3.connect(":memory:")) as db:
        try:
            index = Lookup(root, db, head, search)
        except (OSError, AttributeError, ValueError, TypeError) as exc:
            raise sqlite3.DatabaseError("unavailable index") from exc
        yield index


def health(root, head, search):
    """The accelerator is optional. Its overlay is verified against the current tree."""
    if not (root / _CACHE).exists():
        return dict(status="optional_missing", fallback="git")
    try:
        with lookup(root, head, search, "fts", "atlas") as index:
            index.candidates("atlas")
            return dict(status="overlay" if index.overlay else "current", overlay=len(index.overlay))
    except (AtlasError, sqlite3.Error) as exc:
        return dict(status="unavailable", fallback="git", reason=str(exc.__cause__ or exc))
