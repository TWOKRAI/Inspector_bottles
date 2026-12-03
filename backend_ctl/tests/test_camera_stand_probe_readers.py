# -*- coding: utf-8 -*-
"""К1: проба стенда камер берёт числа и со считывателей ID3013 (слепая приёмка, до реализации).

Источник ожиданий — задание ``docs/handoffs/2026-12-03_camera-prep-delegation-prompt.md``, раздел 4, К1.
Все ожидаемые значения — литералы.

Подменён только транспорт: ``ScriptedDriver`` — настоящий ``BackendDriver`` без сокета (``connect`` и
``request`` переопределены), ``send_command`` и ``introspect_telemetry`` настоящие. Форма блока
считывателя списана с ``CodeReaderSdkPlugin`` (``_publish_state`` публикует
``processes.<p>.state.code_reader_sdk``). Настоящий плагин и настоящее дерево состояния здесь не
подключены: бэкенда и прибора нет.
"""

from __future__ import annotations

import copy
import json
import re

import pytest

from backend_ctl.driver import BackendDriver
from backend_ctl.probes import camera_stand_probe as probe

QUAD = "camera_0,camera_1,reader_1,reader_2"
HEADER = [
    "process",
    "plugin",
    "samples",
    "failed_polls",
    "fps_mean",
    "fps_min",
    "frames",
    "dropped",
    "errors",
    "state",
    "link_state",
    "link_outages",
    "failures",
]
NO_DATA = "нет данных"
# Поля, которые считыватель не отдаёт: в JSON null, не 0.
READER_NULLS = (
    "fps_mean",
    "fps_min",
    "param_errors_count",
    "lost_frames",
    "incomplete",
    "lost_packets",
    "trigger_missed",
    "link_state",
    "link_outages",
    "link_attempts",
)
_ABSENT = object()


def camera_path(process: str) -> str:
    return f"processes.{process}.state.plugins"


def reader_path(process: str) -> str:
    return f"processes.{process}.state.code_reader_sdk"


# --- записанные ответы ------------------------------------------------------


def state_ok(value) -> dict:
    return {"success": True, "result": {"status": "ok", "request_id": "r1", "value": value}}


def state_error(path: str) -> dict:
    return {
        "success": False,
        "result": {"status": "error", "request_id": "r1", "error": f"Путь не существует: '{path}'"},
    }


def telemetry(plugins: dict) -> dict:
    return {
        "success": True,
        "result": {
            "success": True,
            "process": "x",
            "gate_active": True,
            "levels": {"workers": {}, "state": {"plugins": plugins}},
            "snapshot_ts": 1000.0,
        },
    }


TIMEOUT = {"success": False, "error": "timeout", "request_id": "r1"}
LEVELS_NONE = {"success": True, "result": {"success": True, "process": "x", "levels": None}}


def camera_block(serial: str = "SN-C0-0000", state: str = "grabbing") -> dict:
    return {
        "state": state,
        "device_held": True,
        "identity": {"serial": serial, "model": "SimCam", "ip": None},
        "link": {"state": "up", "outages": 0, "attempts": 0},
    }


def camera_metrics(frames: int, fps: float = 25.0) -> dict:
    return {
        "fps": fps,
        "frames": frames,
        "errors": 0,
        "dropped": 0,
        "incomplete": 3,
        "lost_packets": 4,
        "lost_frames": 5,
        "trigger_missed": 6,
        "param_errors_count": 0,
    }


def device(serial: str = "SN-R1-0001", ip: str = "192.168.1.10") -> dict:
    return {"ip": ip, "model": "MV-ID3013PM", "serial": serial}


def reader_block(
    frames=100,
    *,
    device_state="running",
    errors=0,
    dropped=0,
    dev=_ABSENT,
    held: bool = True,
    param_errors: str = "",
) -> dict:
    return {
        "device_state": device_state,
        "device": device() if dev is _ABSENT else dev,
        "device_held": held,
        "last_code": "4600000000001",
        "last_status": "ok",
        "last_quality": 90,
        "total_reads": 7,
        "no_reads": 2,
        "bad_reads": 1,
        "frames": frames,
        "errors": errors,
        "dropped": dropped,
        "last_error": "",
        "param_errors": param_errors,
        "pending": 0,
        "history": [],
    }


# --- подмена транспорта -----------------------------------------------------


class ScriptedDriver(BackendDriver):
    """Транспорт по сценарию: список — очередь ответов, не список — ответ на каждый вопрос.

    Вопрос без сценария (и исчерпанная очередь) отвечает отказом: ``state.get`` — «путь не существует»,
    ``introspect.telemetry`` — таймаут. Так у процесса только со считывателем нет ни камерного дерева,
    ни уровней.
    """

    def __init__(self, replies: dict) -> None:
        super().__init__(port=8765)
        self.replies = {k: (list(v) if isinstance(v, list) else v) for k, v in replies.items()}
        self.asked: list[str] = []

    def connect(self, timeout: float = 5.0) -> None:
        return None

    def request(self, message: dict, timeout: float | None = None) -> dict:
        if message["command"] == "state.get":
            assert message["targets"] == ["ProcessManager"]
            key = message["data"]["path"]
        else:
            assert message["command"] == "introspect.telemetry"
            key = f"telemetry:{message['targets'][0]}"
        self.asked.append(key)
        reply = self.replies.get(key)
        if isinstance(reply, list):
            reply = reply.pop(0) if reply else None
        if reply is None:
            reply = TIMEOUT if key.startswith("telemetry:") else state_error(key)
        if isinstance(reply, BaseException):
            raise reply
        return copy.deepcopy(reply)

    def left(self) -> dict:
        return {k: len(v) for k, v in self.replies.items() if isinstance(v, list) and v}


def camera_proc(process: str, frames=(100, 220), serial: str = "SN-C0-0000") -> dict:
    """Процесс только с камерой ``hikvision``; блока считывателя у него нет (state.get — отказ)."""
    blk = camera_block(serial)
    return {
        camera_path(process): state_ok({"hikvision": blk}),
        f"{camera_path(process)}.hikvision": [state_ok(blk) for _ in frames],
        f"telemetry:{process}": [telemetry({"hikvision": camera_metrics(f)}) for f in frames],
    }


def reader_proc(process: str, ticks: list, *, start=_ABSENT, end=_ABSENT) -> dict:
    """Процесс только со считывателем: очередь блока = определение в начале, такты, определение в конце.

    ``ticks`` — готовые ответы ``state.get``. Определения по умолчанию несут числа 1 и 999999: прими
    проба определение за опрос — строка отчёта разойдётся с литералом.
    """
    first = state_ok(reader_block(1)) if start is _ABSENT else start
    last = state_ok(reader_block(999999)) if end is _ABSENT else end
    return {reader_path(process): [first, *ticks, last]}


def ok_ticks(*frames: int, serial: str = "SN-R1-0001", **kw) -> list:
    return [state_ok(reader_block(f, dev=device(serial), **kw)) for f in frames]


def quad(**overrides) -> dict:
    replies: dict = {}
    replies.update(camera_proc("camera_0", serial="SN-C0-0000"))
    replies.update(camera_proc("camera_1", serial="SN-C1-0001"))
    replies.update(reader_proc("reader_1", ok_ticks(100, 220, serial="SN-R1-0001")))
    replies.update(reader_proc("reader_2", ok_ticks(300, 340, serial="SN-R2-0002")))
    replies.update(overrides)
    return replies


def run(monkeypatch, tmp_path, fake: ScriptedDriver, ticks: int, *extra: str, processes: str = "reader_1"):
    monkeypatch.setattr(probe, "BackendDriver", lambda port=None: fake)
    out = tmp_path / "stand.json"
    argv = ["--port", "8765", "--processes", processes, "--out", str(out)]
    argv += ["--seconds", str((ticks - 1) * 0.01), "--interval", "0.01", *extra]
    code = probe.main(argv)
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["exit_code"] == code
    return code, report


def plugins(report: dict, process: str) -> dict:
    return report["processes"][process]["plugins"]


def reader_row(report: dict, process: str = "reader_1") -> dict:
    found = plugins(report, process)
    assert "code_reader_sdk" in found, f"{process}: строки считывателя нет, errors={report['errors']}"
    return found["code_reader_sdk"]


def table(out: str) -> list[list[str]]:
    """Строки таблицы по ячейкам: колонки разделены двумя и более пробелами."""
    return [re.split(r"\s{2,}", line.strip()) for line in out.splitlines() if line and not line.startswith("ERROR ")]


def table_row(out: str, process: str, plugin: str) -> list[str]:
    rows = [r for r in table(out) if r[:2] == [process, plugin]]
    assert len(rows) == 1, f"строк {process}/{plugin}: {len(rows)} в\n{out}"
    return rows[0]


# --- приёмка К1 -------------------------------------------------------------


def test_quad_four_sources_all_growing_exit_0(monkeypatch, tmp_path):
    fake = ScriptedDriver(quad())

    code, report = run(monkeypatch, tmp_path, fake, 2, processes=QUAD)

    assert report["errors"] == []
    assert {p: sorted(plugins(report, p)) for p in report["processes"]} == {
        "camera_0": ["hikvision"],
        "camera_1": ["hikvision"],
        "reader_1": ["code_reader_sdk"],
        "reader_2": ["code_reader_sdk"],
    }
    assert [row["failures"] for p in report["processes"] for row in plugins(report, p).values()] == [[], [], [], []]
    assert code == 0
    assert fake.left() == {}


def test_reader_row_literal(monkeypatch, tmp_path):
    fake = ScriptedDriver(quad())

    _, report = run(monkeypatch, tmp_path, fake, 2, processes=QUAD)

    assert reader_row(report, "reader_2") == {
        "failures": [],
        "failed_polls": 0,
        "samples": 2,
        "fps_mean": None,
        "fps_min": None,
        "frames": 340,
        "dropped": 0,
        "errors": 0,
        "param_errors_count": None,
        "lost_frames": None,
        "incomplete": None,
        "lost_packets": None,
        "trigger_missed": None,
        "state": "running",
        "link_state": None,
        "link_outages": None,
        "link_attempts": None,
        "identity_serial": "SN-R2-0002",
    }
    assert reader_row(report, "reader_1")["frames"] == 220
    assert reader_row(report, "reader_1")["identity_serial"] == "SN-R1-0001"


def test_camera_rows_unchanged_next_to_readers(monkeypatch, tmp_path):
    fake = ScriptedDriver(quad())

    _, report = run(monkeypatch, tmp_path, fake, 2, processes=QUAD)

    reader_row(report)  # якорь: считыватель в этом же прогоне наблюдается
    row = plugins(report, "camera_1")["hikvision"]
    assert (row["fps_mean"], row["fps_min"], row["frames"], row["state"]) == (25.0, 25.0, 220, "grabbing")
    assert (row["link_state"], row["link_outages"], row["identity_serial"]) == ("up", 0, "SN-C1-0001")
    assert (row["lost_frames"], row["param_errors_count"]) == (5, 0)


@pytest.mark.parametrize("field", READER_NULLS)
def test_reader_missing_number_is_null_not_zero(monkeypatch, tmp_path, field):
    fake = ScriptedDriver(reader_proc("reader_1", ok_ticks(100, 220)))

    _, report = run(monkeypatch, tmp_path, fake, 2)

    row = reader_row(report)
    assert field in row
    assert row[field] is None


def test_reader_zero_stays_zero(monkeypatch, tmp_path):
    """Пара к null: отданный прибором ноль остаётся числом 0."""
    fake = ScriptedDriver(reader_proc("reader_1", ok_ticks(100, 220)))

    code, report = run(monkeypatch, tmp_path, fake, 2)

    row = reader_row(report)
    assert (row["dropped"], row["errors"]) == (0, 0)
    assert row["dropped"] is not None and row["errors"] is not None
    assert code == 0


def test_reader_device_none_gives_null_serial(monkeypatch, tmp_path):
    ticks = [state_ok(reader_block(f, dev=None)) for f in (100, 220)]
    fake = ScriptedDriver(reader_proc("reader_1", ticks))

    code, report = run(monkeypatch, tmp_path, fake, 2)

    assert reader_row(report)["identity_serial"] is None
    assert reader_row(report)["failures"] == []
    assert code == 0


def test_reader_param_errors_text_is_not_carried(monkeypatch, tmp_path, capsys):
    ticks = ok_ticks(100, 220, param_errors="TriggerMode: access-denied-marker")
    fake = ScriptedDriver(reader_proc("reader_1", ticks))

    code, report = run(monkeypatch, tmp_path, fake, 2)

    row = reader_row(report)
    assert row["param_errors_count"] is None
    assert "param_errors" not in row
    assert "access-denied-marker" not in (tmp_path / "stand.json").read_text(encoding="utf-8")
    assert "access-denied-marker" not in capsys.readouterr().out
    assert row["failures"] == []
    assert code == 0


@pytest.mark.parametrize(
    "levels",
    [TIMEOUT, LEVELS_NONE, ConnectionError("reset"), telemetry({})],
    ids=["refused", "levels_none", "raises", "no_plugin_levels"],
)
def test_reader_poll_does_not_need_telemetry_levels(monkeypatch, tmp_path, levels):
    replies = reader_proc("reader_1", ok_ticks(100, 220))
    replies["telemetry:reader_1"] = levels
    fake = ScriptedDriver(replies)

    code, report = run(monkeypatch, tmp_path, fake, 2)

    row = reader_row(report)
    assert (row["samples"], row["failed_polls"], row["failures"]) == (2, 0, [])
    assert report["errors"] == []
    assert code == 0


def test_mixed_process_levels_failure_hits_camera_only(monkeypatch, tmp_path):
    replies = camera_proc("combo")
    replies["telemetry:combo"] = [telemetry({"hikvision": camera_metrics(100)}), TIMEOUT]
    replies.update(reader_proc("combo", ok_ticks(100, 220)))
    fake = ScriptedDriver(replies)

    code, report = run(monkeypatch, tmp_path, fake, 2, processes="combo")

    assert sorted(plugins(report, "combo")) == ["code_reader_sdk", "hikvision"]
    row = reader_row(report, "combo")
    assert (row["samples"], row["failed_polls"], row["failures"]) == (2, 0, [])
    cam = plugins(report, "combo")["hikvision"]
    assert (cam["samples"], cam["failed_polls"]) == (1, 1)
    assert "failed_poll" in cam["failures"]
    assert code == 1


# --- признак источника-считывателя -------------------------------------------


def _without(key: str) -> dict:
    blk = reader_block(100)
    del blk[key]
    return blk


@pytest.mark.parametrize(
    "answer",
    [
        state_ok(_without("device_held")),
        state_ok(_without("device_state")),
        state_ok("running"),
        state_ok(["device_held", "device_state"]),
        state_ok(None),
        state_error(reader_path("reader_1")),
    ],
    ids=["no_device_held", "no_device_state", "string", "list", "none", "state_error"],
)
def test_reader_source_needs_a_dict_with_both_keys(monkeypatch, tmp_path, answer):
    """``reader_2`` — контрольная строка того же прогона: полный блок обязан дать источник."""
    replies = {
        camera_path("reader_1"): state_ok({"stats": {"count": 1}}),
        reader_path("reader_1"): answer,
        **reader_proc("reader_2", ok_ticks(100, 220)),
    }
    fake = ScriptedDriver(replies)

    code, report = run(monkeypatch, tmp_path, fake, 2, processes="reader_1,reader_2")

    assert reader_row(report, "reader_2")["failures"] == []
    assert plugins(report, "reader_1") == {}
    assert report["errors"] == ["no_camera_plugin:reader_1"]
    assert fake.asked.count(reader_path("reader_1")) == 2  # начало и конец, тактов у не-источника нет
    assert code == 1


def test_reader_source_is_chosen_by_keys_not_by_truth(monkeypatch, tmp_path):
    blk = reader_block(0, device_state="stopped", held=False, dev=None)
    fake = ScriptedDriver(reader_proc("reader_1", [state_ok(blk)] * 2, start=state_ok(blk), end=state_ok(blk)))

    code, report = run(monkeypatch, tmp_path, fake, 2)

    row = reader_row(report)
    assert (row["samples"], row["state"], row["frames"]) == (2, "stopped", 0)
    assert sorted(row["failures"]) == ["frames_stalled", "state_not_grabbing"]
    assert code == 1


# --- коды причин -------------------------------------------------------------


@pytest.mark.parametrize("state", ["stopped", "error", "grabbing", "Running", None])
def test_reader_not_running_is_state_not_grabbing(monkeypatch, tmp_path, state):
    ticks = [state_ok(reader_block(100)), state_ok(reader_block(220, device_state=state))]
    fake = ScriptedDriver(reader_proc("reader_1", ticks))

    code, report = run(monkeypatch, tmp_path, fake, 2)

    row = reader_row(report)
    assert row["state"] == state
    assert row["failures"] == ["state_not_grabbing"]
    assert code == 1


def test_reader_state_is_taken_from_last_poll(monkeypatch, tmp_path):
    ticks = [state_ok(reader_block(100, device_state="error")), state_ok(reader_block(220))]
    fake = ScriptedDriver(reader_proc("reader_1", ticks))

    code, report = run(monkeypatch, tmp_path, fake, 2)

    assert reader_row(report)["state"] == "running"
    assert reader_row(report)["failures"] == []
    assert code == 0


def _blocks(*pairs) -> list:
    return [state_ok(reader_block(f, **kw)) for f, kw in pairs]


def _missing(key: str) -> list:
    return [state_ok(reader_block(100)), state_ok(_without_at(220, key))]


def _without_at(frames: int, key: str) -> dict:
    blk = reader_block(frames)
    del blk[key]
    return blk


# id -> (такты, причины (отсортированы), samples, failed_polls)
_READER_FAILING = {
    "dropped": (_blocks((100, {}), (220, {"dropped": 1})), ["dropped"], 2, 0),
    "errors_grew": (_blocks((100, {"errors": 1}), (220, {"errors": 2})), ["errors_grew"], 2, 0),
    "frames_stalled": (_blocks((100, {}), (100, {})), ["frames_stalled"], 2, 0),
    "frames_reset": (_blocks((100, {}), (200, {}), (50, {}), (80, {})), ["frames_reset"], 4, 0),
    "too_few_samples": (_blocks((100, {})), ["too_few_samples"], 1, 0),
    "no_samples": ([TIMEOUT, TIMEOUT], ["failed_poll", "no_samples"], 0, 2),
    "poll_timeout": ([*_blocks((100, {}), (220, {})), TIMEOUT], ["failed_poll"], 2, 1),
    "poll_state_error": ([*_blocks((100, {}), (220, {})), state_error("x")], ["failed_poll"], 2, 1),
    "poll_raises": ([*_blocks((100, {}), (220, {})), ConnectionError("reset")], ["failed_poll"], 2, 1),
    "missing_dropped": (_missing("dropped"), ["missing_metric:dropped"], 2, 0),
    "missing_errors": (_missing("errors"), ["missing_metric:errors"], 2, 0),
    "missing_frames": (_missing("frames"), ["frames_stalled", "missing_metric:frames"], 2, 0),
    "dropped_nan": (_blocks((100, {}), (220, {"dropped": float("nan")})), ["missing_metric:dropped"], 2, 0),
    "dropped_string": (_blocks((100, {}), (220, {"dropped": "0"})), ["missing_metric:dropped"], 2, 0),
    "errors_none": (_blocks((100, {}), (220, {"errors": None})), ["missing_metric:errors"], 2, 0),
    "errors_bool": (_blocks((100, {}), (220, {"errors": False})), ["missing_metric:errors"], 2, 0),
}


@pytest.mark.parametrize("case", _READER_FAILING)
def test_reader_failure_codes(monkeypatch, tmp_path, case):
    ticks, reasons, samples, failed_polls = _READER_FAILING[case]
    replies = camera_proc("camera_0", frames=tuple(range(100, 100 + 100 * len(ticks), 100)))
    replies.update(reader_proc("reader_1", ticks))
    fake = ScriptedDriver(replies)

    code, report = run(monkeypatch, tmp_path, fake, len(ticks), processes="camera_0,reader_1")

    row = reader_row(report)
    assert sorted(row["failures"]) == reasons
    assert (row["samples"], row["failed_polls"]) == (samples, failed_polls)
    assert report["errors"] == []
    if len(ticks) > 1:  # при одном такте камера сама получает too_few_samples
        assert plugins(report, "camera_0")["hikvision"]["failures"] == []
    assert code == 1


def test_reader_constant_errors_are_not_a_failure(monkeypatch, tmp_path):
    fake = ScriptedDriver(reader_proc("reader_1", ok_ticks(100, 220, errors=3)))

    code, report = run(monkeypatch, tmp_path, fake, 2)

    assert reader_row(report)["errors"] == 3
    assert reader_row(report)["failures"] == []
    assert code == 0


# --- число чтений ------------------------------------------------------------


@pytest.mark.parametrize("ticks", [2, 3, 5])
def test_state_get_count_per_run(monkeypatch, tmp_path, ticks):
    frames = tuple(100 * (i + 1) for i in range(ticks))
    replies = camera_proc("camera_0", frames=frames)
    replies.update(reader_proc("reader_1", ok_ticks(*frames)))
    fake = ScriptedDriver(replies)

    code, report = run(monkeypatch, tmp_path, fake, ticks, processes="camera_0,reader_1")

    assert reader_row(report)["samples"] == ticks
    assert code == 0
    # считыватель найден: начало + по одному на такт + конец
    assert fake.asked.count(reader_path("reader_1")) == ticks + 2
    # считывателя нет: только два определения
    assert fake.asked.count(reader_path("camera_0")) == 2
    # камерное чтение делается всегда: начало и конец, и у процесса только со считывателем
    assert fake.asked.count(camera_path("camera_0")) == 2
    assert fake.asked.count(camera_path("reader_1")) == 2


# --- detect_failed: только когда неудачны оба чтения -------------------------


def test_process_with_both_reads_failing_is_detect_failed(monkeypatch, tmp_path):
    fake = ScriptedDriver(reader_proc("reader_1", ok_ticks(100, 220)))

    code, report = run(monkeypatch, tmp_path, fake, 2, processes="reader_1,nope")

    assert reader_row(report)["failures"] == []
    assert sorted(report["errors"]) == ["detect_failed:nope", "no_camera_plugin:nope"]
    assert fake.asked.count(reader_path("nope")) == 2
    assert code == 1


def test_both_final_reads_failing_for_found_reader(monkeypatch, tmp_path):
    fake = ScriptedDriver(reader_proc("reader_1", ok_ticks(100, 220), end=TIMEOUT))

    code, report = run(monkeypatch, tmp_path, fake, 2)

    assert reader_row(report)["failures"] == []
    assert reader_row(report)["samples"] == 2
    assert report["errors"] == ["detect_failed:reader_1"]
    assert code == 1


def test_final_reader_read_failing_with_camera_read_ok_is_accepted(monkeypatch, tmp_path):
    """Принятая дыра задания: в конце камерное чтение удачно, чтение считывателя нет — ошибки нет."""
    replies = reader_proc("reader_1", ok_ticks(100, 220), end=TIMEOUT)
    replies[camera_path("reader_1")] = state_ok({"stats": {"count": 1}})
    fake = ScriptedDriver(replies)

    code, report = run(monkeypatch, tmp_path, fake, 2)

    assert reader_row(report)["failures"] == []
    assert report["errors"] == []
    assert code == 0


def test_final_camera_read_failing_with_reader_read_ok_is_not_detect_failed(monkeypatch, tmp_path):
    replies = camera_proc("combo")
    replies[camera_path("combo")] = [state_ok({"hikvision": camera_block()}), TIMEOUT]
    replies.update(reader_proc("combo", ok_ticks(100, 220)))
    fake = ScriptedDriver(replies)

    code, report = run(monkeypatch, tmp_path, fake, 2, processes="combo")

    assert reader_row(report, "combo")["failures"] == []
    assert plugins(report, "combo")["hikvision"]["failures"] == []
    assert report["errors"] == []
    assert code == 0


# --- считыватель появился только в конце -------------------------------------


@pytest.mark.parametrize("camera_answer", [state_ok({"stats": {"count": 1}}), None], ids=["camera_ok", "camera_fail"])
def test_reader_that_appears_only_at_end_gets_no_samples(monkeypatch, tmp_path, camera_answer):
    replies = camera_proc("camera_0")
    replies[reader_path("reader_1")] = [state_error(reader_path("reader_1")), state_ok(reader_block(500))]
    if camera_answer is not None:
        replies[camera_path("reader_1")] = camera_answer
    fake = ScriptedDriver(replies)

    code, report = run(monkeypatch, tmp_path, fake, 2, processes="camera_0,reader_1")

    row = reader_row(report)
    assert row["failures"] == ["no_samples"]
    assert (row["samples"], row["failed_polls"]) == (0, 0)
    assert (row["frames"], row["state"], row["identity_serial"]) == (None, None, None)
    assert plugins(report, "camera_0")["hikvision"]["failures"] == []
    assert report["errors"] == []
    assert fake.asked.count(reader_path("reader_1")) == 2
    assert code == 1


# --- фильтр --plugins --------------------------------------------------------


def _quad_with_reader_camera_trees(**overrides) -> dict:
    """Как ``quad``, но камерное чтение процессов считывателей удачно (без камерных плагинов)."""
    return quad(
        **{
            camera_path("reader_1"): state_ok({"stats": {"count": 1}}),
            camera_path("reader_2"): state_ok({"stats": {"count": 1}}),
        },
        **overrides,
    )


def test_plugins_both_names_give_four_sources(monkeypatch, tmp_path):
    fake = ScriptedDriver(quad())

    code, report = run(monkeypatch, tmp_path, fake, 2, "--plugins", "hikvision,code_reader_sdk", processes=QUAD)

    assert report["errors"] == []
    assert {p: sorted(plugins(report, p)) for p in report["processes"]} == {
        "camera_0": ["hikvision"],
        "camera_1": ["hikvision"],
        "reader_1": ["code_reader_sdk"],
        "reader_2": ["code_reader_sdk"],
    }
    assert code == 0


def test_plugins_without_reader_name_does_not_read_reader_block(monkeypatch, tmp_path):
    """Сторож: зелёный и до реализации (старый код блок считывателя не читает вовсе)."""
    fake = ScriptedDriver(_quad_with_reader_camera_trees())

    code, report = run(monkeypatch, tmp_path, fake, 2, "--plugins", "hikvision", processes=QUAD)

    assert sorted(report["errors"]) == ["no_camera_plugin:reader_1", "no_camera_plugin:reader_2"]
    assert plugins(report, "reader_1") == {}
    assert [k for k in fake.asked if k.endswith(".state.code_reader_sdk")] == []
    assert code == 1


def test_plugins_without_reader_name_camera_read_decides_detect_failed(monkeypatch, tmp_path):
    """Сторож: зелёный и до реализации. Непроведённое чтение считывателя не в счёт."""
    fake = ScriptedDriver(quad())

    code, report = run(monkeypatch, tmp_path, fake, 2, "--plugins", "hikvision", processes="camera_0,reader_1")

    assert sorted(report["errors"]) == ["detect_failed:reader_1", "no_camera_plugin:reader_1"]
    assert fake.asked.count(reader_path("reader_1")) == 0
    assert code == 1


def test_plugins_reader_only_keeps_camera_read_but_takes_no_camera(monkeypatch, tmp_path):
    fake = ScriptedDriver(quad())

    code, report = run(monkeypatch, tmp_path, fake, 2, "--plugins", "code_reader_sdk", processes=QUAD)

    assert reader_row(report, "reader_1")["failures"] == []
    assert reader_row(report, "reader_2")["failures"] == []
    assert plugins(report, "camera_0") == {}
    assert plugins(report, "camera_1") == {}
    assert sorted(report["errors"]) == ["no_camera_plugin:camera_0", "no_camera_plugin:camera_1"]
    for p in ("camera_0", "camera_1", "reader_1", "reader_2"):
        assert fake.asked.count(camera_path(p)) == 2, p
    assert fake.asked.count(f"{camera_path('camera_0')}.hikvision") == 0
    assert code == 1


def test_plugins_reader_only_on_reader_processes_is_green(monkeypatch, tmp_path):
    fake = ScriptedDriver(quad())

    code, report = run(monkeypatch, tmp_path, fake, 2, "--plugins", "code_reader_sdk", processes="reader_1,reader_2")

    assert report["errors"] == []
    assert reader_row(report, "reader_1")["frames"] == 220
    assert reader_row(report, "reader_2")["frames"] == 340
    assert code == 0


def test_plugins_reader_name_is_not_searched_among_camera_blocks(monkeypatch, tmp_path):
    trap = state_ok({"code_reader_sdk": camera_block()})
    fake = ScriptedDriver(
        {
            camera_path("reader_1"): trap,
            f"{camera_path('reader_1')}.code_reader_sdk": state_ok(camera_block()),
            "telemetry:reader_1": telemetry({"code_reader_sdk": camera_metrics(100)}),
        }
    )

    code, report = run(monkeypatch, tmp_path, fake, 2, "--plugins", "code_reader_sdk")

    assert plugins(report, "reader_1") == {}
    assert sorted(report["errors"]) == ["no_camera_plugin:reader_1", "plugin_not_found:code_reader_sdk"]
    assert fake.asked.count(f"{camera_path('reader_1')}.code_reader_sdk") == 0
    assert code == 1


def test_plugins_reader_row_comes_from_reader_block_not_from_camera_blocks(monkeypatch, tmp_path):
    replies = reader_proc("reader_1", ok_ticks(100, 220))
    replies[camera_path("reader_1")] = state_ok({"code_reader_sdk": camera_block()})
    replies[f"{camera_path('reader_1')}.code_reader_sdk"] = state_ok(camera_block())
    fake = ScriptedDriver(replies)

    code, report = run(monkeypatch, tmp_path, fake, 2, "--plugins", "code_reader_sdk")

    row = reader_row(report)
    assert (row["state"], row["frames"], row["samples"], row["failures"]) == ("running", 220, 2, [])
    assert list(plugins(report, "reader_1")) == ["code_reader_sdk"]
    assert fake.asked.count(f"{camera_path('reader_1')}.code_reader_sdk") == 0
    assert report["errors"] == []
    assert code == 0


# --- таблица на stdout -------------------------------------------------------


def test_table_reader_row_says_no_data(monkeypatch, tmp_path, capsys):
    fake = ScriptedDriver(quad())

    run(monkeypatch, tmp_path, fake, 2, processes=QUAD)

    out = capsys.readouterr().out
    assert table(out)[0] == HEADER
    assert table_row(out, "reader_1", "code_reader_sdk") == [
        "reader_1",
        "code_reader_sdk",
        "2",
        "0",
        NO_DATA,
        NO_DATA,
        "220",
        "0",
        "0",
        "running",
        NO_DATA,
        NO_DATA,
        "ok",
    ]
    assert table_row(out, "camera_0", "hikvision") == [
        "camera_0",
        "hikvision",
        "2",
        "0",
        "25.0",
        "25.0",
        "220",
        "0",
        "0",
        "grabbing",
        "up",
        "0",
        "ok",
    ]


def test_table_camera_without_fps_and_outages_says_no_data(monkeypatch, tmp_path, capsys):
    blk = camera_block()
    del blk["link"]["outages"]
    levels = []
    for frames in (100, 220):
        metrics = camera_metrics(frames)
        del metrics["fps"]
        levels.append(telemetry({"hikvision": metrics}))
    fake = ScriptedDriver(
        {
            camera_path("camera_0"): state_ok({"hikvision": blk}),
            f"{camera_path('camera_0')}.hikvision": state_ok(blk),
            "telemetry:camera_0": levels,
        }
    )

    code, _ = run(monkeypatch, tmp_path, fake, 2, processes="camera_0")

    assert table_row(capsys.readouterr().out, "camera_0", "hikvision") == [
        "camera_0",
        "hikvision",
        "2",
        "0",
        NO_DATA,
        NO_DATA,
        "220",
        "0",
        "0",
        "grabbing",
        "up",
        NO_DATA,
        "ok",
    ]
    assert code == 0


def test_table_camera_without_samples_has_no_dash_cells(monkeypatch, tmp_path, capsys):
    fake = ScriptedDriver(
        {
            camera_path("camera_0"): state_ok({"hikvision": camera_block()}),
            f"{camera_path('camera_0')}.hikvision": state_ok(camera_block()),
        }
    )

    run(monkeypatch, tmp_path, fake, 2, processes="camera_0")

    out = capsys.readouterr().out
    cells = table_row(out, "camera_0", "hikvision")
    assert cells[:-1] == ["camera_0", "hikvision", "0", "2", *[NO_DATA] * 8]
    assert sorted(cells[-1].split(",")) == ["failed_poll", "no_samples"]
    assert "-" not in [cell for row in table(out) for cell in row]
