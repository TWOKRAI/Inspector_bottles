"""Compare read-only backend-ctl evidence with a Git address. No driver or network."""

from __future__ import annotations

import argparse
import ast
import json
import subprocess
import sys
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError
from pathlib import Path

from .developer_tools_context import _env, _query, _relative


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("ambiguous observation")
    return fields


def _registration(source: bytes, address: dict, command: str) -> int | None:
    """Only direct literal registrations in the selected class. Never execute target code."""
    path, _, name = address["id"].partition("::")
    owner, _, method = name.rpartition(".")
    if path != address["path"] or address["kind"] != "method":
        return None
    classes = [n for n in ast.parse(source).body if isinstance(n, ast.ClassDef) and n.name == owner]
    if len(classes) != 1:
        return None
    methods = [n for n in classes[0].body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if [n.lineno for n in methods if n.name == method] != [address["line"]]:
        return None
    calls = [
        node
        for node in ast.walk(classes[0])
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "register_command"
        and any(
            isinstance(arg, ast.Constant) and arg.value == command
            for arg in [*node.args[:1], *(k.value for k in node.keywords if k.arg == "command_name")]
        )
    ]
    if len(calls) != 1:
        return None
    call = calls[0]
    if (
        len(call.args) != 2
        or ast.unparse(call.func) != "cm.register_command"
        or ast.unparse(call.args[1]) != f"self.{method}"
        or any(k.arg not in ("metadata", "tags") for k in call.keywords)
    ):
        return None
    for fn in methods:
        if not any(isinstance(stmt, ast.Expr) and stmt.value is call for stmt in fn.body):
            continue
        stores = [
            n
            for n in ast.walk(fn)
            if isinstance(n, ast.Name) and n.id == "cm" and isinstance(n.ctx, (ast.Store, ast.Del))
        ]
        if len(stores) == 1 and any(
            isinstance(stmt, ast.Assign)
            and stmt.targets == stores
            and stmt.lineno < call.lineno
            and ast.unparse(stmt.value) == "self._services.command_manager"
            for stmt in fn.body
        ):
            return call.lineno
    return None


def _commands(card: dict) -> list | None:
    names = card.get("commands")
    if isinstance(names, list) and all(isinstance(n, str) and n for n in names):
        return names
    return None


def inspect_command(call, process: str, command: str) -> str:
    """call(name, arguments) returns decoded MCP content or raises OSError on disconnect."""
    try:
        caps = call("capabilities", {"format": "concise", "process": process, "commands_only": True})
        if isinstance(caps, dict) and caps.get("success") is False:
            if caps.get("error") in ("process_not_listed", "process_mismatch"):
                return caps["error"]
        if not isinstance(caps, dict) or caps.get("success") is not True:
            return "capabilities_unavailable"
        if caps.get("reconnected"):
            return "session_changed"
        cards = caps.get("processes")
        if caps.get("format") != "concise" or caps.get("ok") is not True or not isinstance(cards, dict):
            return "incomplete_capabilities"
        if process not in cards:
            return "process_not_listed"
        card = cards[process]
        if not isinstance(card, dict) or card.get("ok") is not True or "missing_warning" in card:
            return "incomplete_capabilities"
        advertised = _commands(card)
        if advertised is None or advertised.count(command) > 1:
            return "incomplete_capabilities"
        reply = call("introspect_handlers", {"process": process})
    except OSError:
        return "disconnected"
    for _ in range(4):
        if not isinstance(reply, dict) or reply.get("success") is not True:
            return "handlers_unavailable"
        if reply.get("reconnected"):
            return "session_changed"
        if "process" in reply and reply["process"] != process:
            return "process_mismatch"
        if "result" not in reply:
            break
        reply = reply["result"]
    else:
        return "handlers_unavailable"
    if reply.get("process") != process:
        return "process_mismatch"
    handlers = _commands(reply)
    if handlers is None or handlers.count(command) > 1:
        return "incomplete_handlers"
    if (command in advertised) != (command in handlers):
        return "conflicting_observations"
    return "listed" if command in handlers else "handler_not_listed"


def correlate(context: dict, request: argparse.Namespace, record: dict, call, *, now: datetime) -> dict:
    """The launch record is an external assertion, never proof of live execution."""
    answer = context["answer"]
    result = {
        "schema": 1,
        "version": context["version"],
        "root": context["root"],
        "project": context["project"],
        "sha": context["sha"],
        "id": answer["id"],
        "line": answer["line"],
        "modified": answer["modified"],
        "process": request.process,
        "command": request.command,
        "live_verified": False,
    }

    def gap(reason: str) -> dict:
        return {**result, "status": reason}

    if record.get("mode") != "read-only":
        return gap("read_only_required")
    if record.get("kind") not in ("fixture", "recording"):
        return gap("unknown_origin")
    result["kind"] = record["kind"]
    for key in ("root", "project", "instance", "run"):
        expected = context[key] if key in ("root", "project") else getattr(request, key)
        if not expected.strip() or record.get(key) != expected:
            return gap(key + "_mismatch")
    result.update(instance=request.instance, run=request.run)
    if not record.get("sha"):
        return gap("unknown_revision")
    if record["sha"] != context["sha"]:
        sha = record["sha"]
        if isinstance(sha, str) and len(sha) in (40, 64) and all(c in "0123456789abcdef" for c in sha):
            result["observed_sha"] = sha
        return gap("revision_mismatch")
    try:
        stamp = datetime.fromisoformat(record["observed_at"])
        age = (now - stamp).total_seconds()
        evidence = _relative(record["evidence"])
        root = Path(context["root"])
        target = (root / evidence).resolve()
        if not target.is_relative_to(root / context["project"]) or not target.is_file():
            return gap("invalid_evidence")
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError, OSError, RuntimeError):
        return gap("invalid_evidence")
    result.update(observed_at=stamp.isoformat(), evidence=evidence)
    if not 0 <= age <= 300:
        return gap("stale_observation")
    status = inspect_command(call, request.process, request.command)
    if status != "listed":
        return gap(status)
    source = subprocess.check_output(
        ["git", "-C", context["root"], "show", f"{context['sha']}:{answer['path']}"],
        env=_env(),
        stderr=subprocess.PIPE,
        timeout=20,
    )
    line = _registration(source, answer, request.command)
    binding = record.get("registration")
    expected = {"process": request.process, "command": request.command, "id": answer["id"], "line": line}
    if line is None or binding != expected or type(binding["line"]) is not int:
        return gap("registration_unverified")
    return {**result, "registration_line": line, "status": "registration_matched"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--project", default=".")
    parser.add_argument("--ref")
    for field in ("symbol", "instance", "run", "process", "command"):
        parser.add_argument("--" + field, required=True)
    parser.add_argument("--observation", help="JSON file, default stdin")
    parser.set_defaults(task=None, section=None, cursor=None, limit=None, import_root=None, hint=None)
    args = parser.parse_args()
    context = {"schema": 1, "gaps": []}
    try:
        record = json.loads(
            Path(args.observation).read_bytes() if args.observation else sys.stdin.buffer.read(),
            object_pairs_hook=_unique_fields,
        )
        if not isinstance(record, dict):
            raise ValueError("expected observation object")
    except (OSError, ValueError, RecursionError):
        print(json.dumps({"status": "invalid_observation", "live_verified": False}))
        return 2
    try:
        _query(args, context)

        def replay(name, params):
            return record.get(name)

        result = correlate(context, args, record, replay, now=datetime.now(timezone.utc))
    except (OSError, ValueError, SyntaxError, subprocess.SubprocessError, PackageNotFoundError):
        result = {"status": "static_address_unavailable", "live_verified": False}
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0 if result["status"] == "registration_matched" else 2


if __name__ == "__main__":
    raise SystemExit(main())
