# -*- coding: utf-8 -*-
"""F4 (device-signal-foundation) — слепые приёмочные тесты среза «код и субъект причины».

Контракт — ``plans/2026-11-30_device-signal-foundation/tasks/F4.md`` (ACCEPTANCE 1-13, решения лида Л1-Л6).
Тестируются НАСТОЯЩИЕ объекты: ``PluginOrchestrator``, ``ProcessHeartbeat``, ``ProcessMonitor`` / ``normalize_leaf``,
``run_state.evaluate``, ``apply_policy``. Подставные — только плагин (наследник ``ProcessModulePlugin``
с ``readiness()``),
носитель оркестратора (``MockProcessServices``), носитель heartbeat (минимальный: снимок + запись отправок) и процесс
монитора (``MagicMock`` с шпионом журнала, как у соседних тестов монитора). Ожидаемые значения — литералы из задания.

Импорты нового API (``known_reason``, ``DroppedKeys``, ``READINESS_REASON_OPTIONAL_KEYS``) — ВНУТРИ тестов: на коде
без реализации каждый тест падает отдельно и по своей причине (нет ключа ``code``, нет ``DroppedKeys``...).

Решения тестера на неоднозначных местах (``# ASSUMPTION``) вынесены в отчёт «Вопросы лиду».
Всё, что может блокировать (приём heartbeat монитором, push), зовётся в daemon-потоке с join-дедлайном (``_bounded``).
"""

from __future__ import annotations

import enum
import pickle
import threading
import time
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from multiprocess_framework.modules.process_manager_module.monitor.process_monitor import (
    ProcessMonitor,
    normalize_leaf,
)
from multiprocess_framework.modules.process_manager_module.process.run_state import (
    EvalInput,
    auto_restart_config_reason,
    evaluate,
    stop_unconfirmed_reason,
    unconfirmed_stop,
)
from multiprocess_framework.modules.process_module.generic.plugin_orchestrator import PluginOrchestrator
from multiprocess_framework.modules.process_module.health import FRAMEWORK_CODES
from multiprocess_framework.modules.process_module.health.readiness_policy import (
    NEVER_CLEAN,
    NodeMemory,
    ReadinessPolicy,
    apply_policy,
)
from multiprocess_framework.modules.process_module.heartbeat.process_heartbeat import ProcessHeartbeat
from multiprocess_framework.modules.process_module.plugins.base import PluginContext, ProcessModulePlugin
from multiprocess_framework.modules.process_module.plugins.testing import MockProcessServices

_THIS = "multiprocess_framework.modules.process_module.tests.test_reason_code_slice"
_PROC = "rc_proc"
_JOIN_S = 30.0
_FOUR = ("node", "severity", "reason", "source")


# --------------------------------------------------------------------------- #
# Плагины
# --------------------------------------------------------------------------- #


class _Plain(ProcessModulePlugin):
    category = "processing"

    def configure(self, ctx: PluginContext) -> None: ...

    def start(self, ctx: PluginContext) -> None: ...

    def process(self, items):
        return items


class RcScripted(_Plain):
    """Отдаёт то, что тест положил в ``script``; исключение из ``script`` — бросается из ``readiness()``."""

    name = "rc_script"
    script: Any = []

    def readiness(self, ctx: PluginContext) -> Any:
        value = RcScripted.script
        if isinstance(value, BaseException):
            raise value
        return value


class RcServo(_Plain):
    name = "robot_main"
    script: Any = []

    def readiness(self, ctx: PluginContext) -> Any:
        return RcServo.script


class RcConfigureBroken(_Plain):
    name = "rc_cfg_broken"

    def configure(self, ctx: PluginContext) -> None:
        raise RuntimeError("configure упал")


class RcNeedsMissing(_Plain):
    name = "rc_needs"
    REQUIRES = ("manager:rc_no_such_manager",)


class RcBadPause(_Plain):
    name = "rc_bad_pause"

    def pause(self, ctx: PluginContext) -> None:
        raise RuntimeError("pause упал")


class RcBadResume(_Plain):
    name = "rc_bad_resume"
    fail_resume = False

    def resume(self, ctx: PluginContext) -> None:
        if RcBadResume.fail_resume:
            raise RuntimeError("resume упал")


@pytest.fixture(autouse=True)
def _reset_scripts() -> Any:
    RcScripted.script = []
    RcServo.script = []
    RcBadResume.fail_resume = False
    yield
    RcScripted.script = []
    RcServo.script = []
    RcBadResume.fail_resume = False


class _StrCode(str, enum.Enum):
    SERVO_OFF = "servo.off"


class _StrSubject(enum.StrEnum):
    ROBOT = "robot_main"


class _MixinSubject(str, enum.Enum):
    ROBOT = "robot_main"


# --------------------------------------------------------------------------- #
# Обвязка
# --------------------------------------------------------------------------- #


def _boot(
    *classes: type,
    extra: dict[str, dict] | None = None,
    event: threading.Event | None = None,
) -> tuple[PluginOrchestrator, MockProcessServices]:
    """Настоящий оркестратор + поднятые плагины; процесс «объявил готовность»."""
    services = MockProcessServices(name=_PROC)
    services._current_process_status = "running"  # type: ignore[attr-defined]
    if event is not None:
        services._run_event = event  # type: ignore[attr-defined]
        services._run_watch_enabled = lambda: True  # type: ignore[attr-defined]
    orch = PluginOrchestrator(services=services)
    defs = [
        {"plugin_class": f"{_THIS}.{c.__name__}", "plugin_name": c.name, **(extra or {}).get(c.name, {})}
        for c in classes
    ]
    orch.load_and_configure_managers(defs)
    orch.boot()
    return orch, services


def _reasons(orch: PluginOrchestrator) -> list[dict]:
    return orch.readiness_snapshot()["reasons"]


def _one(orch: PluginOrchestrator) -> dict:
    reasons = _reasons(orch)
    assert len(reasons) == 1, reasons
    return reasons[0]


def _warnings(services: MockProcessServices, needle: str = "rc_script") -> list[str]:
    """WARNING оркестратора про плагин ``needle`` (текст содержит имя плагина — Л1)."""
    return [r["msg"] for r in services.logs if r["level"] == "WARNING" and needle in r["msg"]]


def _r(**extra: Any) -> dict:
    """Причина плагина: ``severity`` + ``reason`` и добавки."""
    return {"severity": "failure", "reason": "серво выключено", **extra}


def _full(**extra: Any) -> dict:
    """Причина «как у листа»: четыре обязательных ключа и добавки."""
    return {"node": "cam.p", "severity": "failure", "reason": "серво выключено", "source": "readiness", **extra}


def _leaf(*reasons: dict, **fields: Any) -> dict:
    leaf: dict[str, Any] = {"ready": False, "reasons": list(reasons), "paused": False, "at": time.time()}
    leaf.update(fields)
    return leaf


def _bounded(fn: Callable[[], Any]) -> Any:
    """Вызов в daemon-потоке с join-дедлайном: зависание — красный тест, а не вечный прогон."""
    box: dict[str, Any] = {}

    def _run() -> None:
        try:
            box["value"] = fn()
        except BaseException as exc:  # noqa: BLE001 — исключение возвращается зовущему
            box["error"] = exc

    thread = threading.Thread(target=_run, daemon=True, name="rc-bounded")
    thread.start()
    thread.join(_JOIN_S)
    assert not thread.is_alive(), "вызов завис"
    if "error" in box:
        raise box["error"]
    return box.get("value")


class _HbSvc:
    """Минимальный носитель ``ProcessHeartbeat``: снимок, запись отправок с монотонной меткой."""

    def __init__(self, snapshot: Any = None) -> None:
        self.name = "rc_hb_proc"
        self.worker_manager = None
        self._readiness_snapshot = snapshot
        self.sent: list[dict] = []
        self.sent_at: list[float] = []
        self.errors: list[str] = []
        self._config: dict[str, Any] = {"heartbeat_interval": 30.0}

    def send_message(self, target: str, message: dict) -> bool:
        self.sent_at.append(time.monotonic())
        self.sent.append(message)
        return True

    def get_config(self, key: str, default=None):
        return self._config.get(key, default)

    def log_info(self, msg: str, **kw) -> None: ...

    def log_debug(self, msg: str, **kw) -> None: ...

    def log_error(self, msg: str, **kw) -> None:
        self.errors.append(msg)


def _snap(*reasons: dict, ready: bool = False) -> dict:
    return {"ready": ready, "reasons": list(reasons), "paused": False, "at": 1.0}


def _monitor() -> tuple[ProcessMonitor, list[tuple[str, bool]]]:
    """Настоящий ``ProcessMonitor`` с процессом-``MagicMock``; шпион журнала пишет ``(текст, замок листов взят?)``."""
    process = MagicMock()
    logged: list[tuple[str, bool]] = []
    monitor = ProcessMonitor(process)
    process._log_warning = lambda msg, *a, **k: logged.append((str(msg), monitor._readiness_lock.locked()))
    return monitor, logged


def _heartbeat(monitor: ProcessMonitor, sender: str, readiness: dict) -> None:
    msg = {"sender": sender, "timestamp": time.time(), "readiness": readiness}
    _bounded(lambda: monitor._on_heartbeat_received(msg))


def _eval(**kw: Any) -> list[dict]:
    base: dict[str, Any] = {"expected": ["cam"], "leaves": {}, "alive": {"cam": True}, "now": 100.0, "stale_s": 15.0}
    base.update(kw)
    return evaluate(EvalInput(**base))[1]


# --------------------------------------------------------------------------- #
# Д1: схема и known_reason
# --------------------------------------------------------------------------- #


def test_schema_declares_optional_keys() -> None:
    """Д1: ``READINESS_REASON_OPTIONAL_KEYS == ("code", "subject")``; четыре обязательных не изменены."""
    from multiprocess_framework.modules.process_module.health.schema import (
        READINESS_REASON_KEYS,
        READINESS_REASON_OPTIONAL_KEYS,
        ReadinessReasonKey,
    )

    assert READINESS_REASON_OPTIONAL_KEYS == ("code", "subject")
    assert READINESS_REASON_KEYS == ("node", "severity", "reason", "source")
    assert (ReadinessReasonKey.CODE, ReadinessReasonKey.SUBJECT) == ("code", "subject")


def test_known_reason_keeps_valid_optional_and_reports_cut_keys() -> None:
    """Д1/Л3: годные ``code``/``subject`` остаются; лишние ключи срезаны и названы по алфавиту; вход не тронут."""
    from multiprocess_framework.modules.process_module.health.schema import known_reason

    raw = _full(code="servo.off", subject="robot_main", y=2, x=1)
    before = dict(raw)

    kept, cut = known_reason(raw)

    assert kept == _full(code="servo.off", subject="robot_main")
    assert cut == ("x", "y")
    assert kept is not raw
    assert raw == before


def test_known_reason_bad_optional_are_cut_and_named() -> None:
    """Л3: негодные ``code`` и ``subject`` срезаны и попадают в список (с лишним ``x``) по алфавиту."""
    from multiprocess_framework.modules.process_module.health.schema import known_reason

    kept, cut = known_reason(_full(code="Servo.Off", subject="", x=1))

    assert kept == _full()
    assert cut == ("code", "subject", "x")


def test_known_reason_four_keys_unchanged() -> None:
    """Причина из четырёх ключей: копия равна входу, срезанных нет."""
    from multiprocess_framework.modules.process_module.health.schema import known_reason

    kept, cut = known_reason(_full())

    assert kept == _full()
    assert cut == ()


def test_known_reason_non_str_key_is_cut_and_named_by_type() -> None:
    """Л1/Л3: нестроковый ключ срезан; в списке — ``type(k).__name__``.

    # ASSUMPTION (осторожно): порядок при смеси имён не зажат — проверяем только наличие имени типа.
    """
    from multiprocess_framework.modules.process_module.health.schema import known_reason

    kept, cut = known_reason({**_full(), 5: "v"})

    assert kept == _full()
    assert "int" in cut


_KNOWN_KEYS = ["code", "subject", "x", "y", "z"]
_VALUES = st.one_of(
    st.sampled_from(["servo.off", "Servo.Off", "", "robot_main", "a" * 129, "zz"]),
    st.integers(),
    st.none(),
)


@settings(max_examples=60, deadline=None)
@given(extra=st.dictionaries(st.sampled_from(_KNOWN_KEYS), _VALUES, max_size=5))
def test_known_reason_property_partition_and_idempotence(extra: dict) -> None:
    """Свойство: результат ⊆ допустимых ключей; срезанные не пересекаются с оставленными и покрывают весь вход;
    повторный вызов на результате ничего не режет и ничего не меняет (область — причины с четырьмя ``str``-ключами)."""
    from multiprocess_framework.modules.process_module.health.schema import known_reason

    raw = {**_full(), **extra}

    kept, cut = known_reason(raw)

    assert set(kept) <= {"node", "severity", "reason", "source", "code", "subject"}
    assert not set(cut) & set(kept)
    assert set(cut) | set(kept) == set(raw)
    assert list(cut) == sorted(cut)
    again, cut_again = known_reason(kept)
    assert again == kept and cut_again == ()


# --------------------------------------------------------------------------- #
# ACC 1 + сквозной путь: плагин -> оркестратор -> heartbeat -> normalize_leaf -> evaluate
# --------------------------------------------------------------------------- #


def test_plugin_code_reaches_run_reasons() -> None:
    """ACC 1 (реальные объекты): ``code``/``subject`` плагина доходят до причин ``evaluate``; ``x`` срезан.

    Путь: ``RcServo.readiness`` -> ``PluginOrchestrator.readiness_snapshot`` -> ``ProcessHeartbeat`` (сообщение)
    -> ``normalize_leaf`` -> ``run_state.evaluate``.
    """
    RcServo.script = [
        {
            "severity": "failure",
            "reason": "robot_main: серво выключено",
            "code": "servo.off",
            "subject": "robot_main",
            "x": 1,
        }
    ]
    orch, _ = _boot(RcServo)
    svc = _HbSvc(orch.readiness_snapshot())
    hb = ProcessHeartbeat(svc)  # type: ignore[arg-type]
    _bounded(lambda: hb._send_heartbeat({}))
    leaf = normalize_leaf(_PROC, svc.sent[-1]["readiness"])

    reasons = evaluate(
        EvalInput(expected=[_PROC], leaves={_PROC: leaf}, alive={_PROC: True}, now=time.time(), stale_s=15.0)
    )[1]

    assert reasons == [
        {
            "node": "rc_proc.robot_main",
            "severity": "failure",
            "reason": "robot_main: серво выключено",
            "source": "readiness",
            "code": "servo.off",
            "subject": "robot_main",
        }
    ]


# --------------------------------------------------------------------------- #
# Ребёнок: срез лишних ключей, счётчик, серия WARNING (ACC 8, 12; Л1)
# --------------------------------------------------------------------------- #


def test_child_cuts_extra_key() -> None:
    """ACC 8: лишний ключ ``x`` два такта подряд — срезан оба раза, счётчик ребёнка = 2, WARNING ровно одна."""
    RcScripted.script = [_r(code="servo.off", x="SECRET-VALUE")]
    orch, services = _boot(RcScripted)

    first = _one(orch)
    second = _one(orch)

    assert "x" not in first and "x" not in second
    assert first["code"] == "servo.off" and second["code"] == "servo.off"
    assert orch.readiness_keys_dropped == 2
    warnings = _warnings(services)
    assert len(warnings) == 1, warnings
    assert "SECRET-VALUE" not in warnings[0], "значение среза утекло в журнал"


def test_child_warning_names_plugin_and_keys_without_values() -> None:
    """Л1: текст WARNING — имя плагина и имена срезанных ключей, значений нет."""
    RcScripted.script = [_r(zz_extra="SECRET-VALUE")]
    orch, services = _boot(RcScripted)

    _reasons(orch)

    warnings = _warnings(services)
    assert len(warnings) == 1, warnings
    assert "zz_extra" in warnings[0]
    assert "SECRET-VALUE" not in warnings[0]


def test_child_counter_is_per_key_per_reason_per_recompute() -> None:
    """Л1: +1 за каждый срезанный ключ в каждой причине каждого пересчёта: две причины с ``x`` в одном такте = 2,
    ещё такт — 4; WARNING одна (набор имён тот же)."""
    RcScripted.script = [_r(x=1), _r(reason="вторая", x=2)]
    orch, services = _boot(RcScripted)

    reasons = _reasons(orch)
    assert [sorted(r) for r in reasons] == [sorted(_FOUR), sorted(_FOUR)], reasons
    assert orch.readiness_keys_dropped == 2
    _reasons(orch)
    assert orch.readiness_keys_dropped == 4
    assert len(_warnings(services)) == 1


def test_child_node_and_source_from_plugin_are_cut_and_counted() -> None:
    """Л1: ``node`` и ``source`` из причины плагина — «лишние»: оркестратор пересобирает их сам; срез считается."""
    RcScripted.script = [_r(node="evil.node", source="evil-source", x=1)]
    orch, _ = _boot(RcScripted)

    reason = _one(orch)

    assert reason["node"] == "rc_proc.rc_script"
    assert reason["source"] == "readiness"
    assert "x" not in reason
    assert orch.readiness_keys_dropped == 3


def test_child_nonstring_key_is_cut_and_counted() -> None:
    """Л1: нестроковый ключ причины срезан и посчитан; в WARNING — имя его типа (``int``)."""
    RcScripted.script = [{**_r(), 5: "v"}]
    orch, services = _boot(RcScripted)

    reason = _one(orch)

    assert set(reason) == set(_FOUR)
    assert orch.readiness_keys_dropped == 1
    warnings = _warnings(services)
    assert len(warnings) == 1 and "int" in warnings[0], warnings


def test_series_closes_on_clean_tick() -> None:
    """ACC 12: срез -> чистый такт -> срез = две WARNING; два среза подряд — одна."""
    orch, services = _boot(RcScripted)
    seen: list[int] = []
    for script in ([_r(x=1)], [_r(x=1)], [_r()], [_r(x=1)], [_r(x=1)]):
        RcScripted.script = script
        _reasons(orch)
        seen.append(len(_warnings(services)))

    assert seen == [1, 1, 1, 2, 2]
    assert orch.readiness_keys_dropped == 4


def test_series_new_key_set_gives_new_warning() -> None:
    """ACC 12: смена набора имён срезанных ключей — новая WARNING; тот же набор — нет."""
    orch, services = _boot(RcScripted)
    seen: list[int] = []
    for script in ([_r(x=1)], [_r(y=1)], [_r(x=1, y=1)], [_r(x=1, y=1)]):
        RcScripted.script = script
        _reasons(orch)
        seen.append(len(_warnings(services)))

    assert seen == [1, 2, 3, 3]


@pytest.mark.parametrize(
    ("interruption", "after", "total"),
    [
        pytest.param(RuntimeError("хук упал"), [_r(x=1)], 1, id="hook-raised-then-same-set"),
        pytest.param(RuntimeError("хук упал"), [_r(y=1)], 2, id="hook-raised-then-other-set"),
        pytest.param("не список", [_r(x=1)], 1, id="malformed-then-same-set"),
        pytest.param("не список", [_r(y=1)], 2, id="malformed-then-other-set"),
    ],
)
def test_failed_recompute_neither_closes_nor_continues_series(interruption: Any, after: list, total: int) -> None:
    """Л1: пересчёт со сбоем хука или неверной формой серию НЕ закрывает и не продолжает (набор не меняется)."""
    orch, services = _boot(RcScripted)
    RcScripted.script = [_r(x=1)]
    _reasons(orch)
    RcScripted.script = interruption
    _reasons(orch)
    RcScripted.script = after
    _reasons(orch)

    assert len(_warnings(services)) == total


@pytest.mark.parametrize(
    "code",
    [
        pytest.param("Servo.Off", id="upper"),
        pytest.param("", id="empty"),
        pytest.param("servo..off", id="empty-segment"),
        pytest.param(" servo.off", id="leading-space"),
        pytest.param("servo.off\n", id="trailing-newline"),
        pytest.param("1servo", id="digit-first"),
        pytest.param("a" * 65, id="65-chars"),
        pytest.param("a.b.c.d.e", id="five-segments"),
        pytest.param(5, id="int"),
        pytest.param(None, id="none"),
        pytest.param(["servo.off"], id="list"),
    ],
)
def test_bad_code_dropped_reason_kept(code: Any) -> None:
    """ACC 3, ребёнок: негодный ``code`` -> причина есть, ключа ``code`` нет, срез посчитан."""
    RcScripted.script = [_r(code=code)]
    orch, _ = _boot(RcScripted)

    reason = _one(orch)

    assert set(reason) == set(_FOUR), reason
    assert reason["reason"] == "серво выключено"
    assert orch.readiness_keys_dropped == 1


@pytest.mark.parametrize(
    "code",
    [
        pytest.param("Servo.Off", id="upper"),
        pytest.param("", id="empty"),
        pytest.param("servo.off\n", id="trailing-newline"),
        pytest.param("a" * 65, id="65-chars"),
        pytest.param(5, id="int"),
        pytest.param(None, id="none"),
        pytest.param(_StrCode.SERVO_OFF, id="str-subclass"),
    ],
)
def test_leaf_bad_code_dropped_reason_kept(code: Any) -> None:
    """ACC 3, монитор: негодный ``code`` (в т. ч. подкласс ``str``) -> причина в листе есть, ключа ``code`` нет,
    лист не заменён, срез посчитан."""
    from multiprocess_framework.modules.process_manager_module.monitor.process_monitor import DroppedKeys

    drops = DroppedKeys(emit=lambda text: None)
    leaf = _leaf(_full(code=code))

    got = normalize_leaf("cam", leaf, drops)

    assert got["reasons"] == [_full()], got
    assert drops.count == 1


@pytest.mark.parametrize(
    "code",
    [
        pytest.param("a", id="one-char"),
        pytest.param("servo.off", id="two-segments"),
        pytest.param("a.b.c.d", id="four-segments"),
        pytest.param("a" * 64, id="64-chars"),
    ],
)
def test_good_code_boundaries_kept_by_child_and_monitor(code: str) -> None:
    """Границы грамматики F3: годный ``code`` (1 символ, 4 сегмента, ровно 64) остаётся и у ребёнка, и у монитора."""
    from multiprocess_framework.modules.process_manager_module.monitor.process_monitor import DroppedKeys

    RcScripted.script = [_r(code=code)]
    orch, _ = _boot(RcScripted)
    child = _one(orch)
    drops = DroppedKeys(emit=lambda text: None)
    leaf = normalize_leaf("cam", _leaf(_full(code=code)), drops)

    assert child["code"] == code
    assert orch.readiness_keys_dropped == 0
    assert leaf["reasons"] == [_full(code=code)]
    assert drops.count == 0


# --------------------------------------------------------------------------- #
# subject (ACC 10, Л5)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "subject",
    [
        pytest.param("", id="empty"),
        pytest.param("x" * 129, id="129-chars"),
        pytest.param(5, id="int"),
        pytest.param(None, id="none"),
        pytest.param(b"robot", id="bytes"),
        pytest.param(["robot"], id="list"),
    ],
)
def test_subject_invalid_dropped(subject: Any) -> None:
    """ACC 10: ``subject`` пустой, 129 символов или не ``str`` -> ключа нет, причина есть (ребёнок и монитор)."""
    from multiprocess_framework.modules.process_manager_module.monitor.process_monitor import DroppedKeys

    RcScripted.script = [_r(subject=subject)]
    orch, _ = _boot(RcScripted)
    child = _one(orch)
    drops = DroppedKeys(emit=lambda text: None)
    leaf = normalize_leaf("cam", _leaf(_full(subject=subject)), drops)

    assert set(child) == set(_FOUR), child
    assert orch.readiness_keys_dropped == 1
    assert leaf["reasons"] == [_full()]
    assert drops.count == 1


@pytest.mark.parametrize(
    "subject",
    [
        pytest.param("a", id="one-char"),
        pytest.param("x" * 128, id="128-chars"),
        pytest.param("робот-1", id="cyrillic"),
    ],
)
def test_subject_valid_kept(subject: str) -> None:
    """ACC 10: годный ``subject`` (границы 1 и 128 символов, не-ASCII) сохраняется у ребёнка и у монитора."""
    from multiprocess_framework.modules.process_manager_module.monitor.process_monitor import DroppedKeys

    RcScripted.script = [_r(subject=subject)]
    orch, _ = _boot(RcScripted)
    child = _one(orch)
    drops = DroppedKeys(emit=lambda text: None)
    leaf = normalize_leaf("cam", _leaf(_full(subject=subject)), drops)

    assert child["subject"] == subject
    assert orch.readiness_keys_dropped == 0
    assert leaf["reasons"] == [_full(subject=subject)]
    assert drops.count == 0


@pytest.mark.parametrize("subject", [_StrSubject.ROBOT, _MixinSubject.ROBOT], ids=["StrEnum", "str-Enum"])
def test_str_subclass_subject_child_keeps_monitor_cuts(subject: Any) -> None:
    """ACC 10 / Л5: подкласс ``str`` в ``subject``: ребёнок приводит к ``str`` и сохраняет, монитор срезает."""
    from multiprocess_framework.modules.process_manager_module.monitor.process_monitor import DroppedKeys

    RcScripted.script = [_r(subject=subject)]
    orch, _ = _boot(RcScripted)
    child = _one(orch)
    drops = DroppedKeys(emit=lambda text: None)
    leaf = normalize_leaf("cam", _leaf(_full(subject=subject)), drops)

    assert child["subject"] == "robot_main" and type(child["subject"]) is str
    assert orch.readiness_keys_dropped == 0
    assert leaf["reasons"] == [_full()]
    assert drops.count == 1


# --------------------------------------------------------------------------- #
# Монитор: срез, счётчик, WARNING (ACC 2, 13; Л2)
# --------------------------------------------------------------------------- #


def test_leaf_extra_key_cut_and_counted() -> None:
    """ACC 2: лист с причиной ``{…4 ключа…, "code": "servo.off", "x": 1}`` -> ``x`` срезан, счётчик = 1, одна WARNING;
    повтор того же листа — WARNING нет, счётчик = 2."""
    from multiprocess_framework.modules.process_manager_module.monitor.process_monitor import DroppedKeys

    emitted: list[str] = []
    drops = DroppedKeys(emit=emitted.append)
    leaf = _leaf(_full(code="servo.off", x="SECRET-VALUE"))

    got = normalize_leaf("cam", leaf, drops)

    assert got["reasons"] == [_full(code="servo.off")]
    assert drops.count == 1
    assert len(emitted) == 1 and "'x'" in emitted[0] and "SECRET-VALUE" not in emitted[0], emitted

    normalize_leaf("cam", leaf, drops)

    assert drops.count == 2
    assert len(emitted) == 1, emitted


def test_leaf_drops_none_cuts_without_counting() -> None:
    """Л2: ``drops=None`` (и вызов без третьего аргумента) — срез без учёта."""
    leaf = _leaf(_full(code="servo.off", x=1))

    assert normalize_leaf("cam", leaf, None)["reasons"] == [_full(code="servo.off")]
    assert normalize_leaf("cam", leaf)["reasons"] == [_full(code="servo.off")]


def test_leaf_counts_per_key_and_warns_once_per_leaf() -> None:
    """Л2: лист из двух причин с ``x`` -> ``count == 2``, WARNING одна."""
    from multiprocess_framework.modules.process_manager_module.monitor.process_monitor import DroppedKeys

    emitted: list[str] = []
    drops = DroppedKeys(emit=emitted.append)

    normalize_leaf("cam", _leaf(_full(x=1), _full(reason="вторая", x=2)), drops)

    assert drops.count == 2
    assert len(emitted) == 1, emitted


def test_old_four_key_leaf_unchanged_and_not_counted() -> None:
    """ACC 7, монитор: лист из четырёхключевых причин (и с лишним ключом САМОГО листа) возвращается равным входу;
    срезов нет, WARNING нет."""
    from multiprocess_framework.modules.process_manager_module.monitor.process_monitor import DroppedKeys

    emitted: list[str] = []
    drops = DroppedKeys(emit=emitted.append)
    leaf = _leaf(_full(), _full(reason="вторая", severity="out_of_spec"), stale_after_s=5.0)

    got = normalize_leaf("cam", leaf, drops)

    assert got == leaf
    assert drops.count == 0 and emitted == []


def test_dropped_keys_series_is_per_process() -> None:
    """Л2: один ``emit`` на процесс при непустом отличном от прошлого наборе ЭТОГО процесса; ``note(p, ())`` закрывает
    серию; память — по одному набору на процесс; ``count`` копит ``len(keys)``."""
    from multiprocess_framework.modules.process_manager_module.monitor.process_monitor import DroppedKeys

    emitted: list[str] = []
    drops = DroppedKeys(emit=emitted.append)

    drops.note("a", ("x",))
    drops.note("a", ("x",))
    assert (len(emitted), drops.count) == (1, 2)
    drops.note("b", ("x",))
    assert len(emitted) == 2, "другой процесс — своя серия"
    drops.note("a", ("x", "y"))
    assert len(emitted) == 3, "смена набора — новая WARNING"
    drops.note("a", ())
    assert len(emitted) == 3 and drops.count == 5
    drops.note("a", ("x", "y"))
    assert len(emitted) == 4, "после чистого листа тот же набор — новая серия"
    drops.note("b", ("x",))
    assert len(emitted) == 4, "серия b не закрывалась чистым листом a"


def test_dropped_keys_message_limits_names() -> None:
    """Л2: не больше 8 имён в тексте, остальное — «и ещё N»; имя ключа обрезано до 40 символов."""
    from multiprocess_framework.modules.process_manager_module.monitor.process_monitor import DroppedKeys

    emitted: list[str] = []
    drops = DroppedKeys(emit=emitted.append)
    keys = tuple(f"key{i:02d}" for i in range(12))

    drops.note("cam", keys)

    assert len(emitted) == 1
    assert "и ещё 4" in emitted[0], emitted[0]
    assert sum(1 for k in keys if k in emitted[0]) == 8, emitted[0]
    assert drops.count == 12

    long_key = "k" * 100
    drops.note("cam2", (long_key,))
    assert long_key not in emitted[1] and "k" * 40 in emitted[1], emitted[1]


def test_monitor_exposes_leaf_drops_counter() -> None:
    """Л2: счётчик виден как ``ProcessMonitor.leaf_drops.count``; лист с лишним ключом через heartbeat считается."""
    from multiprocess_framework.modules.process_manager_module.monitor.process_monitor import DroppedKeys

    monitor, _ = _monitor()

    _heartbeat(monitor, "cam", _leaf(_full(code="servo.off", x=1)))

    assert isinstance(monitor.leaf_drops, DroppedKeys)
    assert monitor.leaf_drops.count == 1
    stored = monitor.readiness_snapshot()["cam"]["reasons"]
    assert stored == [_full(code="servo.off")]


def test_leaf_warn_not_under_lock() -> None:
    """ACC 13: запись в журнал не идёт, пока ``_readiness_lock`` взят; сообщение при этом не теряется
    (после возврата из приёма heartbeat запись в журнале есть, ровно одна; повтор того же листа — ни одной новой)."""
    monitor, logged = _monitor()
    leaf = _leaf(_full(zz_extra=1))

    _heartbeat(monitor, "cam", leaf)

    assert len(logged) == 1, logged
    text, lock_held = logged[0]
    assert lock_held is False, "запись в журнал под _readiness_lock"
    assert "zz_extra" in text

    _heartbeat(monitor, "cam", dict(leaf))

    assert len(logged) == 1, logged
    assert monitor.leaf_drops.count == 2


def test_leaf_warn_queue_drained_on_every_heartbeat() -> None:
    """ACC 13 (потеря): каждое новое сообщение серии уходит в журнал тем же приёмом heartbeat, а не копится в очереди
    до следующего; обе записи — вне замка."""
    monitor, logged = _monitor()

    _heartbeat(monitor, "cam", _leaf(_full(zz_one=1)))
    assert len(logged) == 1, logged
    _heartbeat(monitor, "cam", _leaf(_full(zz_two=1)))

    assert len(logged) == 2, logged
    assert "zz_two" in logged[1][0]
    assert [held for _text, held in logged] == [False, False]


def test_leaf_warn_not_lost_on_other_process_heartbeat() -> None:
    """ACC 13: срез у процесса ``a`` и чистый heartbeat процесса ``b``: запись про ``a`` уже в журнале, лишних нет."""
    monitor, logged = _monitor()

    _heartbeat(monitor, "a", _leaf(_full(zz_extra=1)))
    _heartbeat(monitor, "b", _leaf(_full()))

    assert len(logged) == 1, logged


# --------------------------------------------------------------------------- #
# Д3: политика (ACC 4)
# --------------------------------------------------------------------------- #


def test_policy_remap_keeps_code() -> None:
    """ACC 4: политика ``severity: {failure: out_of_spec}`` -> ``out_of_spec``, ``code`` и ``subject`` прежние."""
    RcScripted.script = [_r(code="servo.off", subject="robot_main")]
    orch, _ = _boot(RcScripted, extra={"rc_script": {"readiness": {"severity": {"failure": "out_of_spec"}}}})

    reason = _one(orch)

    assert reason["severity"] == "out_of_spec"
    assert reason["code"] == "servo.off"
    assert reason["subject"] == "robot_main"


def test_apply_policy_remap_changes_only_severity() -> None:
    """Д3: элементы ``(severity, *rest)`` — меняется только степень, остальные поля остаются на местах."""
    policy = ReadinessPolicy(remap=(("failure", "out_of_spec"),))

    items, _memory = apply_policy([("failure", "текст", "servo.off", "robot_main")], policy, NEVER_CLEAN, 10.0)

    assert items == [("out_of_spec", "текст", "servo.off", "robot_main")]


def test_apply_policy_hold_changes_only_severity() -> None:
    """Д3: удержание потери (блокирующая -> ``out_of_spec``) тоже не трогает остальные поля элемента."""
    policy = ReadinessPolicy(hold_s=1.0)
    memory = NodeMemory(clean_since=0.0, seen_at=0.0)

    items, memory_after = apply_policy([("failure", "текст", "servo.off", "robot_main")], policy, memory, 1.0)

    assert items == [("out_of_spec", "текст", "servo.off", "robot_main")]
    assert memory_after.held_since == 1.0


def test_apply_policy_pairs_still_work() -> None:
    """Д3 (охрана): пары ``(severity, reason)`` работают как прежде."""
    policy = ReadinessPolicy(remap=(("failure", "out_of_spec"),))

    items, _memory = apply_policy([("failure", "текст"), ("maintenance", "ТО")], policy, NEVER_CLEAN, 10.0)

    assert items == [("out_of_spec", "текст"), ("maintenance", "ТО")]


# --------------------------------------------------------------------------- #
# Д4: подпись heartbeat (ACC 5, Л6)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param(_full(code="servo.off"), _full(code="servo.fault"), id="code-changed"),
        pytest.param(_full(), _full(code="servo.off"), id="code-appeared"),
        pytest.param(_full(code="servo.off"), _full(), id="code-vanished"),
        pytest.param(_full(subject="robot_a"), _full(subject="robot_b"), id="subject-changed"),
        pytest.param(_full(), _full(subject="robot_main"), id="subject-appeared"),
    ],
)
def test_code_change_pushes_heartbeat(before: dict, after: dict) -> None:
    """ACC 5 / Л6: смена ``code`` (или ``subject``) при том же тексте -> внеочередной heartbeat; от вызова
    ``push_if_changed()`` до ``send_message`` не больше 0,2 с (первый push после тишины)."""
    svc = _HbSvc(_snap(before))
    hb = ProcessHeartbeat(svc)  # type: ignore[arg-type]
    hb._started = True
    _bounded(lambda: hb._send_heartbeat({}))
    sent_before = len(svc.sent)
    svc._readiness_snapshot = _snap(after)

    t0 = time.monotonic()
    pushed = _bounded(hb.push_if_changed)

    assert pushed is True
    assert len(svc.sent) == sent_before + 1
    assert svc.sent_at[-1] - t0 <= 0.2
    assert svc.sent[-1]["readiness"]["reasons"] == [after]


def test_unchanged_reason_with_code_does_not_push() -> None:
    """Охрана ACC 5: тот же текст, тот же ``code`` и ``subject`` — смены нет, push не уходит."""
    reason = _full(code="servo.off", subject="robot_main")
    svc = _HbSvc(_snap(reason))
    hb = ProcessHeartbeat(svc)  # type: ignore[arg-type]
    hb._started = True
    _bounded(lambda: hb._send_heartbeat({}))
    sent_before = len(svc.sent)
    svc._readiness_snapshot = _snap(dict(reason))

    assert _bounded(hb.push_if_changed) is False
    assert len(svc.sent) == sent_before


# --------------------------------------------------------------------------- #
# Свои причины: коды (ACC 9, 6)
# --------------------------------------------------------------------------- #


def _own_hook_failed() -> tuple[dict, str]:
    RcScripted.script = RuntimeError("секрет")
    orch, _ = _boot(RcScripted)
    return _one(orch), "readiness.hook_failed"


def _own_malformed() -> tuple[dict, str]:
    RcScripted.script = "не список"
    orch, _ = _boot(RcScripted)
    return _one(orch), "readiness.malformed"


def _own_truncated() -> tuple[dict, str]:
    RcScripted.script = [_r(severity="out_of_spec", reason=f"причина {i}") for i in range(40)]
    orch, _ = _boot(RcScripted)
    marker = [r for r in _reasons(orch) if r["reason"] == "причин больше 32"]
    assert len(marker) == 1, marker
    return marker[0], "readiness.truncated"


def _own_config_invalid() -> tuple[dict, str]:
    orch, _ = _boot(RcScripted, extra={"rc_script": {"readiness": "негодная политика"}})
    reasons = [r for r in _reasons(orch) if r["source"] == "config"]
    assert len(reasons) == 1, reasons
    return reasons[0], "config.invalid"


def _own_not_up() -> tuple[dict, str]:
    orch, _ = _boot(RcConfigureBroken)
    return _one(orch), "plugin.not_up"


def _own_requires_missing() -> tuple[dict, str]:
    orch, _ = _boot(RcNeedsMissing)
    return _one(orch), "plugin.requires_missing"


def _own_pause_failed() -> tuple[dict, str]:
    event = threading.Event()
    event.set()
    orch, _ = _boot(RcBadPause, event=event)
    event.clear()
    orch.reconcile_run_event()
    reasons = [r for r in _reasons(orch) if r["reason"].startswith("pause() упал")]
    assert len(reasons) == 1, _reasons(orch)
    return reasons[0], "plugin.pause_resume_failed"


def _own_resume_failed() -> tuple[dict, str]:
    event = threading.Event()
    event.set()
    orch, _ = _boot(RcBadResume, event=event)
    event.clear()
    orch.reconcile_run_event()  # пауза проходит (плагин -> PAUSED)
    RcBadResume.fail_resume = True
    event.set()
    orch.reconcile_run_event()  # resume() падает
    reasons = [r for r in _reasons(orch) if r["reason"].startswith("resume() упал")]
    assert len(reasons) == 1, _reasons(orch)
    return reasons[0], "plugin.pause_resume_failed"


@pytest.mark.parametrize(
    "scenario",
    [
        pytest.param(_own_hook_failed, id="hook_failed"),
        pytest.param(_own_malformed, id="malformed"),
        pytest.param(_own_truncated, id="truncated"),
        pytest.param(_own_config_invalid, id="config_invalid"),
        pytest.param(_own_not_up, id="not_up"),
        pytest.param(_own_requires_missing, id="requires_missing"),
        pytest.param(_own_pause_failed, id="pause_failed"),
        pytest.param(_own_resume_failed, id="resume_failed"),
    ],
)
def test_orchestrator_own_reasons_have_codes(scenario: Callable[[], tuple[dict, str]]) -> None:
    """ACC 9: собственные причины оркестратора несут код F3; ``type(code) is str``; код есть в ``FRAMEWORK_CODES``."""
    reason, expected_code = scenario()

    assert reason.get("code") == expected_code, reason
    assert type(reason["code"]) is str
    assert reason["code"] in FRAMEWORK_CODES


def test_own_reason_text_unchanged_by_code() -> None:
    """Охрана ACC 9: тексты собственных причин прежние (код добавляется, текст не меняется)."""
    RcScripted.script = RuntimeError("секрет")
    orch, _ = _boot(RcScripted)

    assert _one(orch)["reason"] == "readiness() упал: RuntimeError"


def test_own_codes_table() -> None:
    """ACC 6/9 (охрана словаря): все коды, которые F4 кладёт в причины, есть в ``FRAMEWORK_CODES`` (словарь F3)."""
    own = {
        "readiness.hook_failed",
        "readiness.malformed",
        "readiness.truncated",
        "config.invalid",
        "plugin.not_up",
        "plugin.requires_missing",
        "plugin.pause_resume_failed",
        "readiness.leaf_invalid",
        "process.restarting",
        "process.not_alive",
        "process.no_report",
        "process.not_ready",
        "process.restart_given_up",
        "process.restart_timeout",
        "process.restart_pending",
        "run.auto_restart_config",
        "process.stop_unconfirmed",
    }

    assert own <= set(FRAMEWORK_CODES)


def _pm_not_alive() -> tuple[dict, dict]:
    return _eval(alive={"cam": False})[0], {
        "node": "cam",
        "severity": "failure",
        "reason": "процесс не жив",
        "source": "liveness",
        "code": "process.not_alive",
    }


def _pm_restarting() -> tuple[dict, dict]:
    return _eval(restarting=frozenset({"cam"}))[0], {
        "node": "cam",
        "severity": "failure",
        "reason": "cam: перезапускается супервизором",
        "source": "liveness",
        "code": "process.restarting",
    }


def _pm_no_report() -> tuple[dict, dict]:
    return _eval()[0], {
        "node": "cam",
        "severity": "failure",
        "reason": "нет отчёта о готовности",
        "source": "liveness",
        "code": "process.no_report",
    }


def _pm_not_ready() -> tuple[dict, dict]:
    leaf = {"ready": False, "reasons": [], "paused": False, "at": 100.0}
    return _eval(leaves={"cam": leaf})[0], {
        "node": "cam",
        "severity": "failure",
        "reason": "cam не готов",
        "source": "report",
        "code": "process.not_ready",
    }


def _pm_restart_given_up() -> tuple[dict, dict]:
    got = _eval(running=True, auto_restart=frozenset({"cam"}), alive={"cam": False}, given_up=frozenset({"cam"}))
    return got[0], {
        "node": "cam",
        "severity": "failure",
        "reason": "cam: супервизор отказался от перезапуска",
        "source": "liveness",
        "code": "process.restart_given_up",
    }


def _pm_restart_timeout() -> tuple[dict, dict]:
    got = _eval(
        running=True, auto_restart=frozenset({"cam"}), alive={"cam": False}, down_since={"cam": 0.0}, grace_s=30.0
    )
    return got[0], {
        "node": "cam",
        "severity": "failure",
        "reason": "cam: перезапуск не завершён за 30 с",
        "source": "liveness",
        "code": "process.restart_timeout",
    }


def _pm_restart_pending() -> tuple[dict, dict]:
    got = _eval(
        running=True, auto_restart=frozenset({"cam"}), alive={"cam": False}, down_since={"cam": 90.0}, grace_s=30.0
    )
    assert len(got) == 1, got
    return got[0], {
        "node": "cam",
        "severity": "out_of_spec",
        "reason": "перезапуск cam",
        "source": "liveness",
        "code": "process.restart_pending",
    }


def _pm_auto_restart_config() -> tuple[dict, dict]:
    return auto_restart_config_reason("cam"), {
        "node": "cam",
        "severity": "failure",
        "reason": "cam: `run_auto_restart` требует `enabled: true`",
        "source": "config",
        "code": "run.auto_restart_config",
    }


def _pm_stop_unconfirmed() -> tuple[dict, dict]:
    _remaining, reasons = unconfirmed_stop(["cam"], {"cam": 0.5}, {}, {"cam": True})
    assert reasons == [stop_unconfirmed_reason("cam", 0.5)]
    return reasons[0], {
        "node": "cam",
        "severity": "failure",
        "reason": "cam не подтвердил остановку за 0.5 с",
        "source": "report",
        "code": "process.stop_unconfirmed",
    }


def _pm_leaf_invalid() -> tuple[dict, dict]:
    leaf = normalize_leaf("cam", {"at": time.time(), "reasons": [{"node": 5}], "ready": True, "paused": False})
    assert leaf["ready"] is False
    return leaf["reasons"][0], {
        "node": "cam",
        "severity": "failure",
        "reason": "лист готовности негоден: cam",
        "source": "report",
        "code": "readiness.leaf_invalid",
    }


@pytest.mark.parametrize(
    "scenario",
    [
        pytest.param(_pm_not_alive, id="not_alive"),
        pytest.param(_pm_restarting, id="restarting"),
        pytest.param(_pm_no_report, id="no_report"),
        pytest.param(_pm_not_ready, id="not_ready"),
        pytest.param(_pm_restart_given_up, id="restart_given_up"),
        pytest.param(_pm_restart_timeout, id="restart_timeout"),
        pytest.param(_pm_restart_pending, id="restart_pending"),
        pytest.param(_pm_auto_restart_config, id="auto_restart_config"),
        pytest.param(_pm_stop_unconfirmed, id="stop_unconfirmed"),
        pytest.param(_pm_leaf_invalid, id="leaf_invalid"),
    ],
)
def test_pm_reasons_have_codes(scenario: Callable[[], tuple[dict, dict]]) -> None:
    """ACC 6 / 9: причина PM целиком равна литералу с ``code`` (текст прежний); код есть в ``FRAMEWORK_CODES``."""
    got, expected = scenario()

    assert got == expected
    assert expected["code"] in FRAMEWORK_CODES


# --------------------------------------------------------------------------- #
# ACC 7: четырёхключевая причина «байт в байт»
# --------------------------------------------------------------------------- #


def test_old_four_key_reason_unchanged() -> None:
    """ACC 7, ребёнок + ``evaluate``: плагин без ``code``/``subject`` -> элемент снимка и причина ``evaluate`` — ровно
    четыре ключа в прежнем порядке, сериализация равна сериализации литерала (ни ``code: ""``, ни ``None``)."""
    RcScripted.script = [_r()]
    orch, _ = _boot(RcScripted)
    snap = orch.readiness_snapshot()
    literal = {"node": "rc_proc.rc_script", "severity": "failure", "reason": "серво выключено", "source": "readiness"}

    reason = snap["reasons"][0]
    evaluated = evaluate(
        EvalInput(
            expected=[_PROC],
            leaves={_PROC: normalize_leaf(_PROC, snap)},
            alive={_PROC: True},
            now=time.time(),
            stale_s=15.0,
        )
    )[1]

    assert list(reason) == ["node", "severity", "reason", "source"]
    assert pickle.dumps(reason) == pickle.dumps(literal)
    assert evaluated == [literal]
    assert orch.readiness_keys_dropped == 0


# --------------------------------------------------------------------------- #
# ACC 11: подкласс str не едет через границу
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("subject", [_StrSubject.ROBOT, _MixinSubject.ROBOT], ids=["StrEnum", "str-Enum"])
def test_enum_code_pickles_as_str(subject: Any) -> None:
    """ACC 11: ``code`` — ``class X(str, Enum)`` (ловушка ``str(x)``), ``subject`` — подкласс
    ``str`` -> в снимке ``code == "servo.off"``, ``type(...) is str`` у обоих; снимок и сообщение heartbeat проходят
    ``pickle.dumps`` -> ``loads``, и в байтах нет ссылки на класс плагина."""
    RcScripted.script = [_r(code=_StrCode.SERVO_OFF, subject=subject)]
    orch, _ = _boot(RcScripted)
    snap = orch.readiness_snapshot()
    reason = snap["reasons"][0]
    svc = _HbSvc(snap)
    hb = ProcessHeartbeat(svc)  # type: ignore[arg-type]
    _bounded(lambda: hb._send_heartbeat({}))

    assert reason["code"] == "servo.off" and type(reason["code"]) is str
    assert reason["subject"] == "robot_main" and type(reason["subject"]) is str
    for payload in (snap, svc.sent[-1]):
        dumped = pickle.dumps(payload)
        assert b"test_reason_code_slice" not in dumped, "в пикле ссылка на класс плагина"
        assert pickle.loads(dumped) == payload


def test_str_trap_premise_holds() -> None:
    """Охрана ловушки: у ``class X(str, Enum)`` ``str(x)`` не равен значению (иначе ACC 11 ничего не ловит)."""
    assert str(_StrCode.SERVO_OFF) != "servo.off"
    assert str.__str__(_StrCode.SERVO_OFF) == "servo.off"
