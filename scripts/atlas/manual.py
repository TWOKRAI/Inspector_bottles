"""Локальные Markdown-документы для просмотра в Атласе."""

from __future__ import annotations

import hashlib
import posixpath
import re
from collections import defaultdict
from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token

from scripts.atlas.modules import OTHER, resolve
from scripts.atlas.tree import git_z

__all__ = ["build_manual", "document_chunks"]

_URI_SAFE = "~!*'()"
_EXCLUDED_ROOTS = {".claude", ".git", "plans"}
_CHUNK_LIMIT = 700


def _read_markdown(root: Path, rel: str) -> bytes | None:
    path = Path(rel)
    if path.suffix.lower() != ".md" or path.anchor or "\\" in rel or path.as_posix() != rel or ".." in path.parts:
        return None
    if path.parts[0].casefold() in _EXCLUDED_ROOTS:
        return None
    local = root / path
    try:
        if local.resolve() == local and local.is_file():
            return local.read_bytes()
    except (OSError, RuntimeError, ValueError):
        pass
    return None


def _inline_text(tokens: list[Token]) -> str:
    parts = []
    for token in tokens:
        if token.type in ("text", "code_inline"):
            parts.append(token.content)
        elif token.type in ("softbreak", "hardbreak"):
            parts.append(" ")
        elif token.children:
            parts.append(_inline_text(token.children))
    return "".join(parts)


def _slug(title: str) -> str:
    text = re.sub(r"[^\w\s-]", "", title.lower().strip())
    return re.sub(r"\s+", "-", text).strip("-")


def _headings(tokens: list[Token]) -> list[dict]:
    used = set()
    headings = []
    for index, token in enumerate(tokens):
        if token.type != "heading_open":
            continue
        title = _inline_text(tokens[index + 1].children or []).strip()
        base = _slug(title) or "section"
        slug = base
        suffix = 1
        while slug in used:
            slug = f"{base}-{suffix}"
            suffix += 1
        used.add(slug)
        headings.append({"id": slug, "title": title, "level": int(token.tag[1:])})
        token.attrSet("id", f"md-{slug}")
    return headings


def _route(href: str, origin: str, documents: set[str]) -> str | None:
    try:
        url = urlsplit(href)
    except ValueError:
        return None
    path = unquote(url.path)
    if url.scheme or url.netloc or url.query or "\\" in path or path.startswith("//"):
        return None
    if not path:
        target = origin
    elif path.startswith("/"):
        target = posixpath.normpath(path[1:])
    else:
        target = posixpath.normpath(posixpath.join(posixpath.dirname(origin), path))
    if target not in documents:
        return None
    link = "#doc=" + quote(target, safe=_URI_SAFE)
    if section := _slug(unquote(url.fragment)):
        link += "&section=" + quote(section, safe=_URI_SAFE)
    return link


def _local_links(tokens: list[Token], origin: str, documents: set[str]) -> list[Token]:
    result = []
    active = []
    for token in tokens:
        if token.type == "link_open":
            route = _route(str(token.attrGet("href") or ""), origin, documents)
            active.append(route is not None)
            if route is None:
                continue
            token.attrSet("href", route)
        elif token.type == "link_close" and not active.pop():
            continue
        elif token.type == "image":
            token = Token("text", "", 0, content=_inline_text(token.children or []))
        result.append(token)
    return result


def _sources(root: Path, modules: list[dict], selected: str | None = None) -> dict[str, tuple[str, bytes]]:
    root = root.resolve()
    declared = defaultdict(set)
    for row in modules:
        for doc in row.get("docs") or ():
            if isinstance(doc, str):
                declared[doc].add(row["id"])
    listed = git_z(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z", skip_undecodable=True)
    indexed = git_z(root, "ls-files", "--stage", "-z", skip_undecodable=True)
    symlinks = {item.split("\t", 1)[1] for item in indexed if item.startswith("120000 ")}
    contents = {}
    for path in sorted((set(listed) | declared.keys()) - symlinks):
        if not path.lower().endswith(".md"):
            continue
        module = resolve(path, modules)
        if module == OTHER:
            owners = declared.get(path, ())
            if len(owners) != 1:
                continue
            module = next(iter(owners))
        if selected is not None and module != selected:
            continue
        if (raw := _read_markdown(root, path)) is not None:
            contents[path] = (module, raw)
    return contents


def verified_documents(root: Path, modules: list[dict], saved: list[dict], module: str) -> list[dict]:
    """Recheck ownership and bytes before allowing Markdown to reach a model."""
    current = _sources(root, modules, module)
    hashes = {path: hashlib.sha256(raw).hexdigest() for path, (_, raw) in current.items()}
    if hashes != {d["path"]: d.get("sha256") for d in saved if d["module"] == module}:
        raise ValueError("documentation index stale or incomplete, rebuild with atlas workspace")
    return [{"path": p, "module": module, "title": Path(p).stem, "sha256": digest} for p, digest in hashes.items()]


def build_manual(root: Path, modules: list[dict], *, visible=None) -> tuple[list[dict], dict[str, str]]:
    """Метаданные и HTML всего доступного Markdown из Git worktree и объявленных docs."""
    contents = _sources(root, modules)
    documents = set(contents)
    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    metadata = []
    rendered = {}
    for path in list(contents):
        module, raw = contents.pop(path)
        tokens = md.parse(raw.decode("utf-8-sig", "replace"))
        headings = _headings(tokens)
        title = next((heading["title"] for heading in headings if heading["level"] == 1), "")
        if not title:
            title = headings[0]["title"] if headings else Path(path).stem
        metadata.append(
            {
                "path": path,
                "module": module,
                "title": title,
                "headings": headings,
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        )
        from scripts.atlas.consistency import inspect_links

        if issues := inspect_links(root, path, tokens, visible):
            metadata[-1]["issues"] = issues
        for token in tokens:
            if token.children:
                token.children = _local_links(token.children, path, documents)
        rendered[path] = md.renderer.render(tokens, md.options, {})
    return metadata, rendered


def _section_chunks(lines: list[str], start: int, stop: int) -> Iterator[tuple[int, int, str]]:
    text = ""
    first = last = start
    for index in range(start, stop):
        line = lines[index]
        if not line.strip():
            continue
        for offset in range(0, len(line), _CHUNK_LIMIT):
            part = line[offset : offset + _CHUNK_LIMIT]
            if not part.strip():
                continue
            if text and len(text) + index - last + len(part) > _CHUNK_LIMIT:
                yield first + 1, last + 1, text
                text = ""
            if text:
                text += "\n" * (index - last)
            else:
                first = index
            text += part
            last = index
    if text:
        yield first + 1, last + 1, text


def document_chunks(root: Path, documents: list[dict], module: str) -> list[dict]:
    """Выдержки Markdown с заголовками, якорями и строками исходного файла."""
    root = root.resolve()
    selected = {doc["path"]: doc for doc in documents if doc["module"] == module}
    md = MarkdownIt("commonmark", {"html": False}).enable("table")
    chunks = []
    for path, document in sorted(selected.items()):
        raw = _read_markdown(root, path)
        if "sha256" in document and (raw is None or hashlib.sha256(raw).hexdigest() != document["sha256"]):
            raise ValueError("documentation changed during search")
        if raw is None:
            continue
        source = raw.decode("utf-8-sig", "replace").replace("\r\n", "\n").replace("\r", "\n")
        lines = source.split("\n")
        tokens = md.parse(source)
        starts = [token.map[0] for token in tokens if token.type == "heading_open" and token.map is not None]
        sections = [(0, "", document.get("title", ""))]
        sections.extend((start, h["id"], h["title"]) for start, h in zip(starts, _headings(tokens), strict=True))
        sections.append((len(lines), "", ""))
        for (start, section, title), (stop, _, _) in pairwise(sections):
            for line, end_line, text in _section_chunks(lines, start, stop):
                chunks.append(
                    {"path": path, "section": section, "title": title, "line": line, "end_line": end_line, "text": text}
                )
    return chunks
