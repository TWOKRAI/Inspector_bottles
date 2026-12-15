"""Purpose: Проверить через конверты PM, какие свидетельства хаба разрешают смену F7a."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from multiprocess_prototype.backend import device_change
from multiprocess_prototype.backend.device_change import DeviceChanges

__all__ = []


class _Hub:
    """ПЧ без асинхронных окон. Изменяем один ответ, затем возвращаем штатные."""

    subject = "belt"
    kind = "vfd"

    def __init__(self, phases, inject):
        self.phases = iter(phases)
        self.inject = inject
        self.sent = []
        self.steps = []
        self.key = uuid4().hex
        self.run = SimpleNamespace(value="running")
        pm = SimpleNamespace(
            name="pm",
            router_manager=self,
            _run_snapshot=lambda: (self.run, 0),
            _log_warning=lambda msg: None,
            _cmd_system_run_stop=lambda: setattr(self.run, "value", "stopping"),
        )
        self.pm = DeviceChanges(pm, timeout=1)

    def request(self, message, **kwargs):
        if message["command"] == "hub_migration":
            self.sent.append(message["data"]["change_id"])
            return dict(success=True, result=dict(status="ok", phase="pending"))
        assert message["command"] == "device_list"
        if "sync_preview" in message["data"]:
            return dict(success=True, result=dict(status="ok", affected=[self.subject]))
        phase = next(self.phases, "applied")
        self.steps.append(phase)
        state = self.pm.get(change_id=self.key)
        status = dict(
            phase=phase,
            revision=state["revision"] if phase == "applied" else "A",
            boot="hub1",
            running=True,
            change_id=self.key if phase != "idle" else "",
            subjects=[self.subject],
            awaiting_tick=[],
            routes={},
            reason="",
        )
        response = dict(status="ok", device_sync=status)
        self.inject(response)
        return dict(success=True, result=response)

    def migrate(self):
        target = dict(
            processes=[dict(name="hub", plugins=[dict(plugin_name="device_hub")])],
            devices=[dict(id=self.subject, name=self.subject, kind=self.kind)],
        )
        return self.pm.migrate(target, change_id=self.key, expected_revision="A")


def _assert_held(hub, result, *, decided):
    assert hub.sent == [hub.key]
    assert not result["success"], (hub.steps, result)
    assert result["device_sync"]["status"] == "hold"
    assert hub.pm.prevents_start()
    state = hub.pm.get(change_id=hub.key)
    assert (state.get("decision") == "commit") is decided, state
    assert hub.migrate() == result
    assert hub.sent == [hub.key]


def test_complete_evidence_allows_switch_with_repeated_observations():
    hub = _Hub(["idle", "paused", "paused", "ready", "ready", "applied"], lambda _: None)
    result = hub.migrate()
    assert result["success"], result
    assert hub.pm.get(change_id=hub.key)["decision"] == "commit"
    assert not hub.pm.prevents_start()
    assert hub.sent == [hub.key]


@pytest.mark.parametrize(
    "phases",
    [
        ["idle", "ready", "paused", "ready", "applied"],
        ["idle", "applied", "paused", "ready", "applied"],
        ["idle", "paused", "applied", "ready", "applied"],
        ["idle", "paused", "draining", "ready", "applied"],
    ],
)
def test_no_commit_for_impossible_hub_transition(phases):
    hub = _Hub(phases, lambda _: None)
    _assert_held(hub, hub.migrate(), decided=False)


@pytest.mark.parametrize(
    ("phase", "fields"),
    [
        ("paused", dict(revision="foreign")),
        ("ready", dict(revision="foreign")),
        ("ready", dict(subjects=["other"])),
        ("ready", dict(routes={"belt": "other"})),
        ("ready", dict(boot="prior-boot")),
        ("applied", dict(boot="prior-boot")),
        ("applied", dict(subjects=[])),
        ("applied", dict(routes={"belt": "other"})),
    ],
)
def test_reject_inconsistent_participant_even_if_next_status_looks_valid(phase, fields):
    def inject(reply):
        status = reply["device_sync"]
        if status["phase"] == phase:
            status.update(fields)

    hub = _Hub(["idle", "paused", "ready", "applied"], inject)
    _assert_held(hub, hub.migrate(), decided=phase == "applied")


@pytest.mark.parametrize("phase", ["paused", "ready", "applied"])
def test_error_reply_cannot_confirm_phase(phase):
    def inject(reply):
        if reply["device_sync"]["phase"] == phase:
            reply["status"] = "error"

    hub = _Hub(["idle", "paused", "ready", "applied"], inject)
    _assert_held(hub, hub.migrate(), decided=phase == "applied")


class _Line(_Hub):
    """У хаба один маршрут. Локальные команды дошли, состояния возвращает раскладка."""

    subject = "rv2"
    kind = "robot"

    def __init__(self, *, stop_at=None, foreign_snapshot=False, terminal=None):
        super().__init__(["idle", "paused", "ready", "applied"], self._route)
        self.stop_at = stop_at
        self.foreign_snapshot = foreign_snapshot
        self.terminal = terminal or {}
        self.calls = []
        self.local = {}

    def _route(self, reply):
        reply["device_sync"]["routes"] = {self.subject: "line"}

    def request(self, message, **kwargs):
        command = message["command"]
        if command not in ("io_migration", "layout_migration"):
            return super().request(message, **kwargs)
        step = message["data"]["step"]
        self.calls.append((command, step))
        value = True
        if step == "status":
            value = self._status()
        else:
            self.local[command] = step
            if (command, step) == ("layout_migration", "begin"):
                value = dict(
                    subject=self.subject,
                    change_id=uuid4().hex if self.foreign_snapshot else self.key,
                    owner="line",
                    arm="old",
                    pending=[],
                    boundary=dict(execution=3, transfer=4),
                )
        if self.stop_at == (command, step):
            self.run.value = "stopping"
        return dict(success=True, result=dict(status="ok", value=value))

    def _status(self):
        step = self.local["layout_migration"]
        if step == "commit":
            released = self.pm.get(change_id=self.key)["phase"] == "release"
            return (
                dict(
                    phase="committed",
                    arm="new",
                    committed=True,
                    ready=True,
                    drained=False,
                    paused=False,
                    released=released,
                )
                | self.terminal
            )
        phase = {"begin": "draining", "pause": "paused", "resume": "rearming"}[step]
        return dict(
            phase=phase,
            drained=step == "begin",
            paused=step == "pause",
            ready=step == "resume",
            sender_committed=self.local["io_migration"] == "commit",
            pending=[],
        )


def test_complete_evidence_confirms_layout_once():
    line = _Line()
    result = line.migrate()
    assert result["success"], result
    assert line.calls.count(("layout_migration", "commit")) == 1
    assert line.sent == [line.key]


def test_cannot_forward_another_migration_snapshot_to_sender():
    line = _Line(foreign_snapshot=True)
    result = line.migrate()
    assert ("io_migration", "begin") not in line.calls
    assert not line.sent
    assert not result["success"] and line.pm.prevents_start()
    assert not line.pm.get(change_id=line.key).get("decision")


@pytest.mark.parametrize("terminal", [dict(phase="inactive"), dict(ready=False), dict(committed="false")])
def test_final_status_requires_consistent_confirmation(terminal):
    line = _Line(terminal=terminal)
    _assert_held(line, line.migrate(), decided=True)
    assert line.calls.count(("layout_migration", "commit")) == 1


@pytest.mark.parametrize("command", ["io_migration", "layout_migration"])
@pytest.mark.parametrize("step", ["begin", "pause", "resume", "commit"])
def test_stop_during_local_transition_prevents_next_command(command, step):
    line = _Line(stop_at=(command, step))
    result = line.migrate()
    assert not result["success"] and line.pm.prevents_start()
    assert line.calls[-1] == (command, step)
    assert line.sent == ([] if step == "begin" or (command, step) == ("io_migration", "pause") else [line.key])


def test_late_sender_confirmation_names_the_route_and_preserves_hold(monkeypatch):
    line = _Line()
    clock = SimpleNamespace(now=0.0)
    request = line.request

    def reply_at_deadline(message, **kwargs):
        reply = request(message, **kwargs)
        if message["command"] == "io_migration" and message["data"]["step"] == "resume":
            clock.now = line.pm._current["deadline"]
        return reply

    monkeypatch.setattr(device_change, "time", SimpleNamespace(monotonic=lambda: clock.now, sleep=lambda _: None))
    monkeypatch.setattr(line, "request", reply_at_deadline)
    result = line.migrate()
    _assert_held(line, result, decided=True)
    assert line.calls[-1] == ("io_migration", "resume")
    state = line.pm.get(change_id=line.key)
    assert state["execution"] == "unknown" and not state.get("release_authorized")
    assert state["reason"] == "line: не подтверждён io_migration resume в установленный срок"
