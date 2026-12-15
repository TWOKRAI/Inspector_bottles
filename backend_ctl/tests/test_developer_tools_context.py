"""Developer Tools 2.3. Real read-only SDK dispatch with an in-memory driver."""

import argparse
import json
import os
import subprocess
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from backend_ctl.mcp_server_sdk import SDKToolServer
from backend_ctl.mcp_tools import MODE_READ_ONLY
from backend_ctl.protocol import Capabilities, ProcessCapabilities
from scripts.developer_tools_runtime import _registration, _unique_fields, correlate, inspect_command

ROOT = Path(__file__).resolve().parents[2]
SHA = "819e23d025f284dea7e95192fdfaae348c3f3e4d"
FILE = "multiprocess_framework/modules/process_module/commands/builtin_commands.py"
SYMBOL = FILE + "::BuiltinCommands._cmd_wire_configure"
COMMAND = "wire.configure"
NOW = datetime(2026, 12, 15, 16, tzinfo=timezone.utc)


class ObservationDriver:
    def __init__(self):
        self.calls = []

    def capabilities(self):
        self.calls.append("capabilities")
        cards = {
            name: ProcessCapabilities(True, name, [{"name": COMMAND}], [], {"private": ["secret"]})
            for name in ("left", "right")
        }
        return Capabilities(True, cards, {}, [])

    def introspect_handlers(self, process):
        self.calls.append(("introspect_handlers", process))
        payload = {"success": True, "process": process, "commands": [COMMAND], "router_handlers": []}
        return {"success": True, "result": payload}

    def close(self):
        pass


@pytest.fixture
def observation():
    context = {
        "root": str(ROOT),
        "project": ".",
        "sha": SHA,
        "version": "fixture",
        "answer": {"path": FILE, "id": SYMBOL, "kind": "method", "line": 3978, "modified": False},
    }
    query = argparse.Namespace(process="right", command=COMMAND, instance="fixture", run="run-1")
    record = {
        "mode": "read-only",
        "kind": "fixture",
        "root": str(ROOT),
        "project": ".",
        "instance": "fixture",
        "run": "run-1",
        "sha": SHA,
        "observed_at": NOW.isoformat(),
        "evidence": "backend_ctl/tests/test_developer_tools_context.py",
        "registration": {"process": "right", "command": COMMAND, "id": SYMBOL, "line": 3961},
    }
    return context, query, record


@pytest.mark.parametrize("compact", [False, True])
def test_read_only_sdk_to_git_and_back(observation, compact):
    driver = ObservationDriver()
    server = SDKToolServer(mode=MODE_READ_ONLY, driver_factory=lambda: driver, log=lambda _: None)

    def call(name, params):
        if name == "capabilities":
            assert params == {"format": "concise", "commands_only": True, "process": "right"}
            if not compact:
                params = {"format": "concise"}
        result = server.call_tool(name, params)
        assert isinstance(result, list)
        decoded = json.loads(result[0].text)
        if name == "capabilities" and compact:
            assert decoded == {
                "success": True,
                "format": "concise",
                "ok": True,
                "processes": {"right": {"ok": True, "commands": [COMMAND]}},
            }
        return decoded

    result = correlate(*observation, call, now=NOW)
    assert driver.calls == ["capabilities", ("introspect_handlers", "right")]
    assert result["status"] == "registration_matched"
    assert result["kind"] == "fixture" and result["live_verified"] is False
    assert result["registration_line"] == 3961 and result["line"] == 3978
    assert result["id"] == SYMBOL
    assert result["root"] == str(ROOT) and result["project"] == "."
    assert all(key not in json.dumps(result) for key in ("secret", "private", "registers", "left", "raw"))
    assert server.call_tool("send_command", {"target": "right", "command": COMMAND}).isError
    assert len(driver.calls) == 2
    server.close()


def test_invalid_projection_does_not_fall_back_to_full_dump():
    driver = ObservationDriver()
    server = SDKToolServer(mode=MODE_READ_ONLY, driver_factory=lambda: driver, log=lambda _: None)
    for params in ({"commands_only": True}, {"format": "concise", "commands_only": "yes", "process": "right"}):
        result = json.loads(server.call_tool("capabilities", params)[0].text)
        assert not result["success"] and "processes" not in result
    assert driver.calls == []
    result = server.call_tool("capabilities", {"commands_only": True, "format": "concise", "process": "missing"})
    assert json.loads(result[0].text) == {"success": False, "error": "process_not_listed"}
    server.close()


def test_conflicting_json_keys():
    with pytest.raises(ValueError, match="ambiguous"):
        json.loads('{"record":{"mode":"full","mode":"read-only"}}', object_pairs_hook=_unique_fields)


def test_installed_runtime_with_sdk_fixture(observation, tmp_path):
    executable = os.getenv("KLUBOK_RUNTIME")
    if not executable:
        pytest.skip("set KLUBOK_RUNTIME to the installed candidate executable")
    _, query, record = observation
    driver = ObservationDriver()
    server = SDKToolServer(mode=MODE_READ_ONLY, driver_factory=lambda: driver, log=lambda _: None)
    record["observed_at"] = datetime.now(timezone.utc).isoformat()
    try:
        for name, params in (
            ("capabilities", {"format": "concise", "process": query.process, "commands_only": True}),
            ("introspect_handlers", {"process": query.process}),
        ):
            record[name] = json.loads(server.call_tool(name, params)[0].text)
    finally:
        server.close()
    args = [executable, "--root", str(ROOT), "--symbol", SYMBOL, "--ref", SHA]
    for field, value in vars(query).items():
        args.extend(["--" + field, value])
    env = {**os.environ, "KLUBOK_CACHE_DIR": str(tmp_path / "cache"), "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
    env.pop("PYTHONPATH", None)
    for expected in ("registration_matched", "revision_mismatch"):
        proc = subprocess.run(
            args, input=json.dumps(record).encode(), cwd=tmp_path, env=env, capture_output=True, timeout=120
        )
        assert proc.returncode == (0 if expected == "registration_matched" else 2), proc.stderr
        result = json.loads(proc.stdout)
        assert result["status"] == expected, result
        assert result["version"] == "0.0.3" and result["sha"] == SHA
        assert result["live_verified"] is False
        assert result.get("registration_line") == (3961 if proc.returncode == 0 else None)
        record["sha"] = "f" * 40


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("mode", "full", "read_only_required"),
        ("kind", "live", "unknown_origin"),
        ("root", "elsewhere", "root_mismatch"),
        ("project", "app", "project_mismatch"),
        ("run", "run-2", "run_mismatch"),
        ("instance", "other", "instance_mismatch"),
        ("sha", "", "unknown_revision"),
        ("sha", "f" * 40, "revision_mismatch"),
        ("observed_at", (NOW - timedelta(seconds=301)).isoformat(), "stale_observation"),
        ("observed_at", (NOW + timedelta(seconds=1)).isoformat(), "stale_observation"),
        ("observed_at", "2026-12-15", "invalid_evidence"),
        ("evidence", "../dump", "invalid_evidence"),
    ],
)
def test_unbound_observation_cannot_confirm_code(observation, field, value, reason):
    observation[2][field] = value
    result = correlate(*observation, lambda *_: pytest.fail("unexpected call"), now=NOW)
    assert result["status"] == reason
    assert "registration_line" not in result and not result["live_verified"]
    if reason == "revision_mismatch":
        assert result["observed_sha"] == value and result["sha"] == SHA


def test_partial_results_and_disconnects(observation):
    caps = {
        "success": True,
        "format": "concise",
        "ok": True,
        "processes": {"right": {"ok": True, "commands": [COMMAND]}},
    }
    handlers = {"success": True, "process": "right", "commands": [COMMAND]}

    def status(first, second=None):
        return inspect_command(lambda name, _: first if name == "capabilities" else second, "right", COMMAND)

    assert status(None) == "capabilities_unavailable"
    for reason in ("process_not_listed", "process_mismatch"):
        assert status({"success": False, "error": reason}) == reason
    assert status({"success": False, "error": "secret"}) == "capabilities_unavailable"
    assert status(dict(caps, ok=False)) == "incomplete_capabilities"
    assert status(dict(caps, processes={})) == "process_not_listed"
    assert status(caps) == "handlers_unavailable"
    assert status(caps, {"success": False, "result": handlers}) == "handlers_unavailable"
    assert status(caps, dict(handlers, process="left")) == "process_mismatch"
    assert status(caps, dict(handlers, commands=None)) == "incomplete_handlers"
    assert status(caps, dict(handlers, commands=[])) == "conflicting_observations"
    assert status(caps, handlers) == "listed"
    assert status(caps, dict(handlers, reconnected=True)) == "session_changed"
    assert status(dict(caps, reconnected=True)) == "session_changed"
    assert status(caps, {"success": True, "process": "left", "result": handlers}) == "process_mismatch"

    def disconnected(name, _):
        if name == "capabilities":
            return caps
        raise ConnectionError("secret")

    assert inspect_command(disconnected, "right", COMMAND) == "disconnected"
    bad = deepcopy(observation[2])
    bad["registration"]["process"] = "left"
    result = correlate(*observation[:2], bad, lambda name, _: caps if name == "capabilities" else handlers, now=NOW)
    assert result["status"] == "registration_unverified"
    card = caps["processes"]["right"]
    card["commands"] = []
    assert status(caps, dict(handlers, commands=[], router_handlers=[COMMAND])) == "handler_not_listed"
    card["missing_warning"] = "commands"
    assert status(caps) == "incomplete_capabilities"


def test_registration_must_be_unique_and_point_to_selected_method(observation):
    source = subprocess.check_output(["git", "-C", ROOT, "show", f"{SHA}:{FILE}"])
    address = observation[0]["answer"]
    assert _registration(source, address, "wire.deconfigure") is None
    assert _registration(source.replace(b'"wire.deconfigure"', b'"wire.configure"'), address, COMMAND) is None
    assert _registration(source, dict(address, line=3979), COMMAND) is None


@pytest.mark.parametrize(
    "extra",
    [
        "if alternate: cm.register_command('a', self.other)",
        "if alternate: cm.register_command(command_name='a', handler=self.other)",
        "cm = other",
    ],
)
def test_conditional_registration_is_ambiguous(extra):
    source = f"""
class Owner:
    def method(self): pass
    def setup(self):
        cm = self._services.command_manager
        {extra}
        cm.register_command('a', self.method)
"""
    address = {"id": "p.py::Owner.method", "line": 3, "kind": "method", "path": "p.py"}
    assert _registration(source.encode(), address, "a") is None
