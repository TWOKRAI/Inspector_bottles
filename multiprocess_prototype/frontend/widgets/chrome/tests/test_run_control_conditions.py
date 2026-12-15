"""Purpose: Проверки 2.15b. Настоящие MainWindow, GuiStateBindings, Qt и прокси, без устройств."""

from __future__ import annotations

__all__ = []
from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton

from multiprocess_prototype.frontend.tests.test_main_window_run_control import _Stack
from multiprocess_prototype.frontend.widgets.chrome import run_control as rc
from multiprocess_prototype.frontend.windows.main_window import MainWindow


LABEL = "Серво ВКЛ"
OK = {"success": True, "result": {"status": "ok"}}


def _reason(subject="r1", **changes):
    return dict(
        {
            "node": "devices.device_hub",
            "severity": "failure",
            "reason": "любой текст",
            "source": "readiness",
            "code": "servo.off",
            "subject": subject,
        },
        **changes,
    )


def _entry(subject="r1", **changes):
    return dict(
        {"code": "servo.off", "command": "robot_servo", "args": {"device_id": subject, "on": True}, "label": LABEL},
        **changes,
    )


def _view(reasons, conditions, state="not_ready", cond_busy=False):
    return rc.build_view(
        {"state": state, "reasons": reasons, "start_allowed": False},
        busy=False,
        cond_busy=cond_busy,
        conditions=conditions,
    )


@pytest.mark.parametrize(
    ("state", "severity"),
    [
        ("not_ready", "failure"),
        ("fault", "failure"),
        ("running", "out_of_spec"),
        ("running", "maintenance"),
    ],
)
def test_code_with_leaf_shows_button(state, severity):
    reasons = [_reason(reason="<b>текст изменён</b>", severity=severity)]
    conditions = {"devices": {"r1": [_entry(code="servo.locked"), _entry()]}}
    view = _view(reasons, conditions, state)
    assert isinstance(view.cond_buttons, tuple) and len(view.cond_buttons) == 1
    assert view.cond_buttons[0].label == LABEL
    assert view.cond_enabled and not view.start_enabled
    busy = _view(reasons, conditions, state, cond_busy=True)
    assert busy.cond_buttons == view.cond_buttons and not busy.cond_enabled


@pytest.mark.parametrize(
    "conditions",
    [
        None,
        {},
        {"devices": {}},
        {"devices": {"r2": [_entry("r2")]}},
        {"elsewhere": {"r1": [_entry()]}},
        {"devices": {"r1": [_entry(code="servo.locked")]}},
    ],
)
def test_no_leaf_no_button(conditions):
    assert _view([_reason()], conditions).cond_buttons == ()


@pytest.mark.parametrize(
    "bad",
    [
        {"servo.off": _entry()},
        [_entry(), _entry()],
        [_entry(), _entry(label="")],
        [_entry(args=[1])],
        [_entry(args={"device_id": "r1", "on": [True]})],
        [_entry(args={"speed": float("inf")})],
        [_entry(label=" " * 2)],
        [_entry(label="Я" * 41)],
        [_entry(command="\n")],
        [_entry(process="hijack")],
        [{key: value for key, value in _entry().items() if key != "label"}],
    ],
)
def test_malformed_or_ambiguous_leaf_is_hidden(bad):
    assert _view([_reason()], {"devices": {"r1": bad}}).cond_buttons == ()


@pytest.mark.parametrize("state", ["ready", "stopping", "booting", "shutting_down"])
def test_hidden_in_ready_stopping_booting(state):
    assert _view([_reason()], {"devices": {"r1": [_entry()]}}, state).cond_buttons == ()


@pytest.mark.parametrize("field", ["code", "subject", "node"])
def test_text_without_code_hidden(field):
    r = _reason(reason="robot_main: серво выключено — нажмите «Серво ВКЛ»")
    if field == "node":
        r["node"] = "devices"
    else:
        del r[field]
    assert _view([None, 42, r], {"devices": {"r1": [_entry()]}}).cond_buttons == ()


class _Commands:
    def __init__(self):
        self.calls = []
        self.callbacks = []

    def run_status_async(self, on_result):
        pass

    def process_command_async(self, process_name, command, args, on_result):
        self.calls.append((process_name, command, dict(args)))
        self.callbacks.append(on_result)


class _Panel:
    def __init__(self, qtbot, *, replay=False, commands=None, reasons=None, leaves=None):
        self.window = MainWindow()
        qtbot.addWidget(self.window)
        self.stack = _Stack()
        self.commands = _Commands() if commands is None else commands
        self.window.set_run_commands(self.commands)
        if not replay:
            self.window.connect_bindings(self.stack.bindings)
        self.stack.leaf("state", "not_ready")
        self.stack.leaf("reasons", [_reason()] if reasons is None else reasons)
        for process, subject, entries in [("devices", "r1", [_entry()])] if leaves is None else leaves:
            self.publish(process, subject, entries)
        if replay:
            self.window.connect_bindings(self.stack.bindings)
        self.widget = self.window.findChild(rc.RunControlWidget, "RunControl")
        self.detail = self.widget.findChild(QLabel, "RunDetailLabel")
        self.start = self.widget.findChild(QPushButton, "RunStartButton")

    def publish(self, process, subject, entries):
        self.stack.bridge.dispatch(
            {
                "data_type": "state_delta",
                "path": f"{process}.conditions.{subject}",
                "value": entries,
                "deleted": entries is None,
            }
        )

    def buttons(self):
        return [b for b in self.widget.findChildren(QPushButton, "RunConditionButton") if not b.isHidden()]

    def button(self):
        buttons = self.buttons()
        assert len(buttons) == 1, [b.text() for b in buttons]
        return buttons[0]


@pytest.mark.parametrize("replay", [False, True])
def test_real_bindings_replay_delete_and_replacement(qtbot, replay):
    p = _Panel(qtbot, replay=replay)
    assert p.button().text() == LABEL and not p.start.isEnabled()
    assert p.stack.router.blocking_requests == []
    patterns = [m["data"]["pattern"] for m in p.stack.router.async_subscribes]
    assert "*.conditions.*" in patterns or "devices.conditions.*" in patterns
    old_button = p.button()
    with qtbot.waitSignal(old_button.destroyed, timeout=1000):
        p.publish("devices", "r1", None)
        assert p.buttons() == []
        p.publish("devices", "r1", [_entry(command="new_action", label="Новый")])
    assert p.button().text() == "Новый"
    assert not p.commands.calls
    p.button().click()
    assert p.commands.calls == [("devices", "new_action", {"device_id": "r1", "on": True})]
    p.stack.leaf("state", "stopping")
    assert not p.buttons()


def test_two_robots_one_button_two_calls(qtbot):
    p = _Panel(
        qtbot,
        reasons=[_reason(), _reason("r2"), _reason()],
        leaves=[("devices", "r2", [_entry("r2")]), ("devices", "r1", [_entry()])],
    )
    assert p.button().text() == LABEL
    assert not p.commands.calls
    p.button().click()
    assert p.commands.calls == [("devices", "robot_servo", {"device_id": s, "on": True}) for s in ("r1", "r2")]
    assert not p.button().isEnabled()
    p.commands.callbacks[1](OK)
    assert not p.button().isEnabled()
    p.commands.callbacks[0](OK)
    assert p.button().isEnabled()
    assert p.detail.text() == "любой текст"


@pytest.mark.parametrize(
    ("reply", "text"),
    [
        (
            {"success": True, "result": {"status": "error", "message": "робот выполняет задание"}},
            "робот выполняет задание",
        ),
        ({"success": True, "result": {"status": "error"}}, "нет ответа"),
        ({"success": False, "error": "timeout"}, "нет ответа"),
    ],
)
def test_refusal_and_timeout_text(qtbot, reply, text):
    p = _Panel(qtbot)
    p.button().click()
    p.commands.callbacks[0](reply)
    assert p.detail.textFormat() == Qt.TextFormat.PlainText
    assert p.detail.text() == f"{LABEL}: {text}"
    assert p.button().isEnabled()


@pytest.mark.parametrize("proc", ["devices", "new_hub"])
def test_gate_kind_button_zero_diff(qtbot, proc):
    entry = {"code": "gate.closed", "command": "gate_open", "args": {"device_id": "g1"}, "label": "Открыть"}
    reason = _reason("g1", node=f"{proc}.sub.gate", code="gate.closed", process="wrong", reason="совсем другое")
    p = _Panel(qtbot, reasons=[reason], leaves=[(proc, "g1", [entry])])
    assert p.button().text() == "Открыть"
    p.button().click()
    assert p.commands.calls == [(proc, "gate_open", {"device_id": "g1"})]


def test_two_processes_same_command_stay_separate(qtbot):
    p = _Panel(
        qtbot,
        reasons=[_reason(), _reason(node="remote.hub")],
        leaves=[("devices", "r1", [_entry()]), ("remote", "r1", [_entry()])],
    )
    assert len(p.buttons()) == 2
    p.buttons()[0].click()
    assert len(p.commands.calls) == 1 and all(not b.isEnabled() for b in p.buttons())
    p.commands.callbacks[0](OK)
    assert all(b.isEnabled() for b in p.buttons())


def test_park_failed_does_not_authorize_start(qtbot):
    entry = {"code": "park.failed", "command": "robot_park", "args": {"device_id": "r1"}, "label": "Домой"}
    p = _Panel(qtbot, reasons=[_reason(code="park.failed")], leaves=[("devices", "r1", [entry])])
    assert not p.commands.calls and p.button().text() == "Домой"
    p.button().click()
    assert p.commands.calls == [("devices", "robot_park", {"device_id": "r1"})]
    p.commands.callbacks[0](OK)
    assert not p.start.isEnabled()


def test_timeout_unlocks_and_late_result_does_not_complete_next_click(qtbot, monkeypatch):
    monkeypatch.setattr(rc, "BUSY_SAFETY_MS", 100)
    p = _Panel(qtbot)
    p.button().click()
    assert not p.button().isEnabled()
    qtbot.waitUntil(lambda: p.button().isEnabled(), timeout=1500)
    p.button().click()
    p.commands.callbacks[0]({"status": "error", "message": "предыдущий ответ"})
    assert not p.button().isEnabled()
    assert "предыдущий ответ" not in p.detail.text()
    p.commands.callbacks[1](OK)
    assert p.button().isEnabled()


@pytest.mark.parametrize("raises", [False, True])
def test_no_link_never_crashes(qtbot, raises):
    commands = SimpleNamespace(run_status_async=lambda callback: None)
    if raises:

        def fail(*args, **kwargs):
            raise OSError("no link")

        commands.process_command_async = fail
    p = _Panel(qtbot, commands=commands)
    p.button().click()
    assert p.detail.text() == "нет связи"


def test_button_left_of_start(qtbot):
    p = _Panel(qtbot)
    top = p.widget.layout().itemAt(0).layout()
    assert 0 <= top.indexOf(p.button()) < top.indexOf(p.start)


@pytest.mark.parametrize("remove", [True, False])
def test_changed_group_waits_for_inflight_member(qtbot, remove):
    p = _Panel(
        qtbot,
        reasons=[_reason(), _reason("r2")],
        leaves=[("devices", "r1", [_entry()]), ("devices", "r2", [_entry("r2")])],
    )
    p.button().click()
    p.commands.callbacks[0](OK)
    if remove:
        p.publish("devices", "r1", None)
    else:
        p.stack.leaf("reasons", [_reason("r2")])
    assert not p.button().isEnabled()
    p.button().click()
    assert len(p.commands.calls) == 2
    p.commands.callbacks[1]({"status": "error", "message": "устарело"})
    assert p.button().isEnabled()
    assert "устарело" not in p.detail.text()


def test_reentrant_change_cancels_unsent_members(qtbot):
    p = _Panel(
        qtbot,
        reasons=[_reason(), _reason("r2")],
        leaves=[("devices", "r1", [_entry()]), ("devices", "r2", [_entry("r2")])],
    )
    calls = []

    def send(process, command, args, cb):
        calls.append(args["device_id"])
        p.stack.leaf("state", "stopping")
        cb(OK)

    p.commands.process_command_async = send
    p.button().click()
    assert calls == ["r1"]
    assert not p.buttons()


def test_condition_cannot_retarget_another_device():
    assert not _view([_reason()], {"devices": {"r1": [_entry("r2")]}}).cond_buttons


def test_argument_type_change_replaces_action(qtbot):
    p = _Panel(qtbot)
    p.publish("devices", "r1", [_entry(args={"device_id": "r1", "on": 1})])
    p.button().click()
    assert type(p.commands.calls[0][2]["on"]) is int


def test_removing_condition_restores_current_reason_without_state_change(qtbot):
    p = _Panel(qtbot)
    p.button().click()
    p.commands.callbacks[0]({"status": "error", "message": "отказ"})
    assert p.detail.text() == f"{LABEL}: отказ"
    p.stack.leaf("reasons", [_reason("g1", code="gate.closed", reason="закрыто")])
    assert p.detail.text() == "закрыто"
