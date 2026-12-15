"""Read a workspace search hit or one adjacent passage within the same Markdown section."""

import argparse
import json
import sys
from hashlib import sha256
from pathlib import Path

from scripts.atlas.freshness import saved
from scripts.atlas.manual import document_chunks, verified_documents
from scripts.atlas.modules import load_modules
from scripts.atlas.tree import AtlasError, resolve
from scripts.atlas.workspace import _fingerprint


def _address(chunk):
    return f"{chunk['path']}:{chunk['line']}-{chunk['end_line']}"


def passage(chunks, source, cursor, stamp, after=False, *, before=False):
    """Unambiguous file ranges start a query. A cursor can also address split long lines."""
    if (after and before) or (cursor is not None and (after or before)):
        raise ValueError("choose a single direction with --source")

    def token(index):
        return sha256(f"{stamp}:{index}:{_address(chunks[index])}".encode()).hexdigest()[:24]

    choices = [i for i, c in enumerate(chunks) if (token(i) == cursor if cursor else _address(c) == source)]
    if len(choices) != 1:
        raise ValueError("ambiguous or missing source, or cursor from another snapshot")
    i = choices[0]
    section = chunks[i]["section"]
    path = chunks[i]["path"]

    def within(index):
        return 0 <= index < len(chunks) and chunks[index]["path"] == path and chunks[index]["section"] == section

    if after or before:
        i += 1 if after else -1
        if not within(i):
            raise ValueError("end of section" if after else "start of section")
    return {
        "source": _address(chunks[i]),
        "section": section,
        "text": chunks[i]["text"],
        "previous_cursor": token(i - 1) if within(i - 1) else None,
        "next_cursor": token(i + 1) if within(i + 1) else None,
    }


def read(root, module, source, cursor, after=False, *, before=False, inputs=None):
    root = root.resolve()
    state, data, _ = saved(root)
    if data is None:
        raise ValueError(f"{state} workspace, repeat search before following a cursor")
    snapshot = data["snapshot"]
    if inputs is not None and inputs != snapshot["inputs"]:
        raise ValueError("search inputs changed, repeat the search")

    def check():
        head = resolve(root, "HEAD")
        if head != snapshot["head"] or _fingerprint(root, head) != snapshot["inputs"]:
            raise ValueError("stale workspace, rebuild with atlas workspace")
        return verified_documents(root, load_modules(root / "modules.yaml"), data["documents"], module)

    docs = check()
    stamp = sha256(json.dumps([str(root), snapshot, module, docs], sort_keys=True).encode()).hexdigest()
    row = passage(document_chunks(root, docs, module), source, cursor, stamp, after, before=before)
    if docs != check():
        raise ValueError("documents changed during lookup")
    return {"snapshot": snapshot, "module": module, **row}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--module", required=True)
    select = parser.add_mutually_exclusive_group(required=True)
    select.add_argument("--source", help="path:start-end from workspace --docs")
    select.add_argument("--cursor", help="previous_cursor or next_cursor for this module and snapshot")
    parser.add_argument("--inputs", help="require snapshot.inputs from workspace --docs --format json")
    direction = parser.add_mutually_exclusive_group()
    direction.add_argument("--after", action="store_true", help="start immediately after --source")
    direction.add_argument("--before", action="store_true", help="start immediately before --source")
    args = parser.parse_args(argv)
    if (args.after or args.before) and args.cursor is not None:
        parser.error("--after and --before require --source")
    try:
        row = read(args.root, args.module, args.source, args.cursor, args.after, before=args.before, inputs=args.inputs)
    except (AtlasError, OSError, ValueError, TypeError, KeyError) as exc:
        print(f"atlas passage: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(row, ensure_ascii=False, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
