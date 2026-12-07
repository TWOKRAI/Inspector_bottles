"""Сухой прогон пары probe.lua ↔ pc_probe.py: настоящий Lua (lupa, 5.1 и 5.4) и настоящий TCP.

Что доказывает: файл probe.lua грузится и исполняется в обеих версиях Lua, каждый тест
пробы отвечает по каналу 0x1400, ПК правильно разбирает ответы, защитные правила пробы
срабатывают на сценариях, которые нашло ревью 2026-09-27.
Что НЕ доказывает: поведение контроллера Delta — заглушки знают только факты v1 и мануала RL.
Ожидаемые значения — литералы поведения заглушек dry_run.FakeRobot.

Запуск (lupa не входит в зависимости проекта):
    uv run --no-project --with lupa --with pymodbus==3.15.0 --with pytest \\
        python -m pytest robot/pc_platform_probe -q -c /dev/null
"""

from __future__ import annotations

import importlib.util
import io
import socket
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("lupa")
HERE = Path(__file__).resolve().parent


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, HERE / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


dry_run = _load("dry_run")
pc_probe = _load("pc_probe")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _start(servo: bool = True, **flags):
    run = dry_run.DryRun(port=_free_port(), **flags)
    run.start()
    p = pc_probe.Probe("127.0.0.1", run.port, dry_run.UNIT)
    p.connect()
    p.wait_alive()
    if servo:  # без флага серво проба отказывает в любом движении
        assert p.run(20, [1]).ok
    return run, p


@pytest.fixture(scope="module", params=["51", "54"])
def env(request):
    run, p = _start(lua=request.param)
    p.write(0x1000, 777)  # ненулевое исходное значение: проверка восстановления не пустая
    yield run, p
    p.close()
    run.stop()


@pytest.fixture(scope="module")
def safe(env):
    return pc_probe.run_safe(env[1])


@pytest.fixture(scope="module")
def motion(env):
    mp = pytest.MonkeyPatch()
    mp.setattr("builtins.input", lambda _prompt: "yes")
    try:
        return pc_probe.run_motion(env[1])
    finally:
        mp.undo()
        env[1].run(20, [1])  # набор выключает серво в конце, а следующие тесты двигают


# ---------------- набор без движения ----------------


def test_lua_version_and_api_dump(env, safe):
    assert f"Lua 5.{env[0].lua_version[1]}" in safe.data["lua_info"]
    assert "probe_rev=6" in safe.data["lua_info"]
    names = safe.globals_text.splitlines()
    assert "MovL function" in names and "ReadPoint function" in names
    assert not safe.errors


def test_mirror_idle_and_boot_facts(safe):
    # Заглушка MultiTask зовёт Mirror только во время хода — как на контроллере v1.
    assert safe.data["loop"]["mirror_idle_hz"] == 0
    assert safe.data["boot"] == {"vfd_boot_stop": "подтверждён", "pose_ok": True}


def test_clock_verdicts(safe):
    clocks = safe.data["clocks"]
    assert clocks["TimerRead"]["verdict"] == "годны (миллисекунды)"
    # Заглушка os.clock — процессорное время (стоит во время DELAY): проверяется, что вердикт ПК
    # такие часы отвергает. Настоящий os.clock на Windows и в VRC идёт и во время DELAY.
    assert clocks["os.clock"]["verdict"].startswith("НЕ реальное время")
    assert "шаг 1 с" in clocks["os.time"]["verdict"]


def test_clock_verdict_units():
    assert pc_probe.clock_verdict(2_010_000, 2.01) == "годны (микросекунды)"
    # os.time за 400 DELAY, когда DELAY длиннее заданного (6.3 с ПК): шаг всё равно 1 с.
    assert pc_probe.clock_verdict(7.0, 6.266) == "реальное время, но шаг 1 с — грубо для таймера"
    assert pc_probe.clock_verdict(201, 2.01) == "годны (1/100 с)"
    assert pc_probe.clock_verdict(0.01, 2.0).startswith("НЕ реальное время")


def test_addresses_full_access_restored_and_missing(env, safe):
    table = safe.data["addresses"]
    full = {"pc_read": True, "pc_write": True, "lua_sees_pc": True, "pc_sees_lua": True, "restored": True}
    assert table["0x1000"] == full and table["0x3FFF"] == full
    assert table["0x4000"] == {"pc_read": False, "ro": True}
    assert env[1].read(0x1000) == [777]


def test_blocks_dw_and_second_connection(safe):
    assert safe.data["blocks"]["pc_fc16"][123] is True
    assert safe.data["blocks"]["lua_multi"][125] is True
    assert safe.data["dw_order"] == "little [lo, hi]"
    assert safe.data["atomic_lua_write"]["torn"] == 0  # заглушка пишет срезом — атомарно
    assert safe.data["second_connection"]["accepted"] is True


def test_points_axes_and_runtime_setglobal(safe):
    axes = safe.data["axes"]
    assert "RZ: принято, ReadPoint RZ=12.5 → ЗАПИСАНО" in axes
    assert "R: ошибка" in axes  # по мануалу пункта «R» нет; v1 пишет именно его
    assert safe.data["setglobal_runtime"]["all_match"] is True
    assert safe.data["local_point"]["ok"] is False and "not established" in safe.data["local_point"]["text"]


def test_rsmaster_and_vfd_bridge(env, safe):
    assert safe.data["rsmaster"]["status"] == "пропущен"  # без --rsmaster тест 22 не зовётся
    assert [pc_probe.u16(v) for v in env[1].run(22, [1]).vals] == [0x2100, 0x2101, 0x2102, 0x2103]
    assert safe.data["vfd_timing"]["ok"] == 20 and safe.data["vfd_timing"]["fail"] == 0
    # Эмулятор ПЧ отвечает на FC3 значением «адрес регистра»: ответ прошёл CRC и разбор Lua.
    assert safe.data["vfd_p14"] == [0x0E00, 0x0E01, 0x0E02, 0x0E03, 0x0E04, 0x0E05]
    assert safe.data["port_reopen"]["vfd_answers"] is True


def test_error_text_and_refusals(env):
    p = env[1]
    res = p.run(17, [0x0E00, 99], text=True)
    assert res.status == 5 and res.text == "qty 1..16"
    res = p.run(4, pc_probe.text_regs("NoSuchFunction"), text=True)
    assert res.status == 4 and res.text == "NoSuchFunction: nil"


def test_answer_marker_written_last(env):
    run, p = env
    p.run(9, [pc_probe.SCRATCH, 3, 5])
    last = {item: i for i, item in enumerate(run.robot.writes)}
    assert last[("M", pc_probe.VAL0)] < last[("W", pc_probe.RES_N)] < last[("W", pc_probe.RES_STATUS)]
    assert last[("W", pc_probe.RES_STATUS)] < last[("W", pc_probe.RES_SEQ)]


def test_repeated_seq_is_not_executed_twice(env):
    p = env[1]
    seq = p.send(8, [0x1700, 111])
    assert p.wait(seq, 5).status == 1
    p.write_many(pc_probe.ARG0, [0x1700, 222])
    p.write(pc_probe.CMD_FLAG, 1)  # тот же seq, другое значение
    time.sleep(0.3)
    assert p.read(0x1700) == [111]
    p.write(0x1700, 0)


def test_new_client_never_reuses_last_answered_seq(env, monkeypatch):
    # send() сначала увеличивает seq: опасен стартовый seq = last − 1 (первый отправленный = last).
    run, p = env
    last = p.read(pc_probe.RES_SEQ)[0]
    picks = iter([(last - 2) % 60000 + 1, 4242])
    monkeypatch.setattr(pc_probe.random, "randint", lambda a, b: next(picks))
    q = pc_probe.Probe("127.0.0.1", run.port, dry_run.UNIT)
    q.connect()
    assert q.seq == 4242
    assert q.wait(q.send(8, [0x1701, 5]), 5).status == 1 and q.read(0x1701) == [5]
    q.write(0x1701, 0)
    q.close()


def test_retain_marker_roundtrip(env, tmp_path, monkeypatch):
    monkeypatch.setattr(pc_probe, "REPORTS", tmp_path)
    p = env[1]
    assert pc_probe.retain(p, "retain-write") == 0
    assert pc_probe.retain(p, "retain-check") == 0


# ---------------- движение ----------------


def test_motion_stop_really_stops(motion):
    assert not motion.errors
    assert motion.data["stop"]["mirror_saw_stop"] is True
    assert motion.data["stop"]["moved_mm_of_45"] < 45  # робот ОСТАНОВИЛСЯ, а не доехал
    assert motion.data["stop_fast"]["decl_in_mirror"] == "DecL из Mirror ок"
    assert motion.data["stop"]["moved_mm_of_45_settled"] < 45


def test_motion_override_shared_state_unwind(motion):
    assert motion.data["override_in_mirror"]["result"] == "ок"
    speeds = motion.data["override_in_mirror"]["speed_mm_s"]
    assert speeds["после"] > 3 * speeds["до"]  # 3 % → 20 %: скорость реально выросла
    assert motion.data["shared_state"] == {"local_seen": True, "global_seen": True}
    assert motion.data["unwind"] == {"caught": True, "move_after": True, "err": ""}


def test_motion_pass_chain_and_stop_inside(motion):
    assert all(isinstance(v, float) for v in motion.data["pass_chain_s"].values())
    assert motion.data["pass_stop"]["stop_seen"] is True
    assert motion.data["pass_stop"]["interrupted"] is True
    assert motion.data["pass_stop"]["stopped_off_start_mm"] > 0.5


def test_motion_axis4(motion):
    axis = motion.data["axis4"]
    assert axis["SetGlobalPoint"]["d_rz_deg"] == 5.0 and axis["SetGlobalPoint"]["rz_after_deg"] == 0.0
    assert axis["WritePoint RZ"]["d_rz_deg"] == 5.0 and axis["WritePoint RZ"]["back_ok"] is True
    assert axis["WritePoint R"]["status"] == "ошибка теста"
    for way in ("SetGlobalPoint", "WritePoint RZ"):
        assert axis[way]["d_rz_settled_deg"] == 5.0 and axis[way]["rz_after_settled_deg"] == 0.0
        assert axis[way]["settled"] is True


def test_motion_envelope_and_limits(env, motion):
    p = env[1]
    assert p.run(29).ok  # якорь в текущей позе
    assert pc_probe.move_rel(p, 400, spd=10).vals[:1] == [1]
    res = pc_probe.move_rel(p, 400, spd=10)  # цель +80 мм от якоря
    assert res.status == 5 and res.text == "цель дальше 50 мм от якоря"
    assert pc_probe.move_rel(p, -400, spd=10).vals[:1] == [1]
    res = pc_probe.move_rel(p, 10, spd=31)
    assert res.status == 5 and res.text == "скорость вне 1..30 %"


def test_override_above_limit_refused_in_mirror(env, motion):
    p = env[1]
    assert p.run(29).ok
    start = p.live()
    seq = p.send(30, [300, 0, 0, 3])
    res, _ = pc_probe.watch_move(p, seq, action_at=0.2, action=lambda: p.write(pc_probe.CTRL + 1, 100))
    assert res.ok
    assert p.read(pc_probe.CTRL + 4) == [3]  # «выше лимита»: Override не применён
    pc_probe.go_back(p, start)


# ---------------- варианты контроллера из ревью ----------------


def test_nil_pose_forbids_motion():
    run, p = _start(nil_pose=True)
    try:
        res = p.run(29, text=True)
        assert res.status == 5 and res.text == "поза не читается — якорь не поставлен"
        res = pc_probe.move_rel(p, 200)
        assert res.status == 5 and res.text.startswith("поза не читается")
    finally:
        p.close()
        run.stop()


def test_silent_writepoint_is_caught_by_readpoint():
    # WritePoint не падает, но и не пишет: без сверки ход ушёл бы в старые координаты точки.
    run, p = _start(drop_point_writes=True)
    try:
        assert p.run(29).ok
        res = pc_probe.move_rel(p, 200)
        assert res.status == 5 and res.text.startswith("точка GL_PROBE X=")
    finally:
        p.close()
        run.stop()


def test_tearing_controller_is_reported_not_atomic():
    run, p = _start(tearing=True)
    try:
        rep = pc_probe.Report()
        pc_probe.check_atomic(p, rep)
        assert rep.data["atomic_lua_write"]["torn"] > 0
    finally:
        p.close()
        run.stop()


# ---------------- ПК-сторона ----------------


def test_report_saved_when_a_check_fails(env, tmp_path, monkeypatch):
    run, _p = env
    monkeypatch.setattr(pc_probe, "REPORTS", tmp_path)

    def boom(*_a):
        raise pc_probe.ProbeError("имитация обрыва")

    monkeypatch.setattr(pc_probe, "check_blocks", boom)
    code = pc_probe.main(["--host", "127.0.0.1", "--port", str(run.port), "--unit", str(dry_run.UNIT), "safe"])
    assert code == 3
    md = next(tmp_path.glob("*_safe/report.md")).read_text(encoding="utf-8")
    assert "## Незавершённые проверки" in md and "блоки: ProbeError: имитация обрыва" in md


def test_call_denies_motion_and_outputs(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _p: "yes")
    for name in ("RobotServoOn", "MovL", "DO", "CVT_VelIn", "MotionStop", "WriteModbus"):
        assert pc_probe.call_allowed(name) is not None
    assert pc_probe.call_allowed("os.clock") is None


def test_text_paging_joins_bytes_before_utf8_decode(monkeypatch):
    # Кириллица — 2 байта; граница страницы в 60 байт режет букву пополам.
    text = "Ф" + "ё" * 40 + " конец"
    data = text.encode("utf-8")
    pages = [data[i : i + pc_probe.PAGE_CHARS] for i in range(0, len(data), pc_probe.PAGE_CHARS)]
    p = pc_probe.Probe("127.0.0.1", 1, 1)
    calls = []

    def fake_send(test, args=None):
        calls.append(args[0])
        return args[0]

    def fake_wait(page, _timeout):
        chunk = pages[page] + b"\0" * (len(pages[page]) % 2)
        regs = [chunk[i] * 256 + chunk[i + 1] for i in range(0, len(chunk), 2)]
        return pc_probe.Result(1, [len(data) & 0xFFFF, len(data) >> 16] + regs)

    monkeypatch.setattr(p, "send", fake_send)
    monkeypatch.setattr(p, "wait", fake_wait)
    assert p.fetch_text() == text
    assert calls == [0, 1]


def test_rz_drift_forbids_motion():
    # Точки объявлены со стартовой RZ; ушёл RZ — ход повернул бы кисть обратно без спроса.
    run, p = _start()
    try:
        assert p.run(29).ok
        run.robot.pose["R"] = -90.0  # +10° от стартовых −100°
        res = pc_probe.move_rel(p, 100)
        assert res.status == 5 and res.text == "RZ ушёл от стартового больше чем на 1°"
    finally:
        p.close()
        run.stop()


def test_go_back_aborts_suite_when_return_fails(monkeypatch):
    class FakeProbe:
        def live_fresh(self):
            return {"x": 3200, "y": -2100, "z": -400, "rz": -1000}

    refused = pc_probe.Result(5, [], text="цель дальше 50 мм от якоря")
    monkeypatch.setattr(pc_probe, "move_rel", lambda *a, **k: refused)
    with pytest.raises(pc_probe.MotionAbort, match="возврат в исходную позу не выполнен"):
        pc_probe.go_back(FakeProbe(), {"x": 3000, "y": -2100, "z": -400, "rz": -1000})


def test_motion_suite_returns_robot_to_start(env, motion):
    # Каждый go_back обязан реально вернуть робота: устаревший LIVE пропускал возврат после PASS.
    run, p = env
    assert abs(run.robot.pose["X"] - 300.0) < 0.2 and abs(run.robot.pose["R"] - (-100.0)) < 0.2


def test_rotation_refused_when_point_not_written():
    # WritePoint не пишет, оператор отвёл руку на 80 мм от стартовой позы: поворот не должен
    # ехать в старые координаты точки (−80 мм мимо оболочки).
    run, p = _start(drop_point_writes=True)
    try:
        run.robot.pose["X"] = 380.0
        assert p.run(29).ok
        res = p.run(34, pc_probe.text_regs("RZ"), text=True)
        assert res.status == 5 and res.text.startswith("до хода: точка GL_PROBE X=")
        assert run.robot.pose["X"] == 380.0
    finally:
        p.close()
        run.stop()


def test_continuous_jog_and_timer_in_mirror(motion):
    jog = motion.data["jog_cont"]
    assert jog["started"] is True and jog["text"] == "остановлено: время"
    assert 7.0 < jog["dx_mm"] < 12.0 and jog["dy_mm"] == 0.0  # 15 мм/с × 0.6 с ≈ 9 мм
    assert motion.data["timer_in_mirror"] is True


def test_continuous_jog_limits(env, motion):
    p = env[1]
    assert p.run(29).ok
    cases = (
        ([1, 25, 500], "скорость 1..20 мм/с, время 50..1000 мс"),
        ([1, 10, 2000], "скорость 1..20 мм/с, время 50..1000 мс"),
        ([3, 10, 500], "направление 1 (X+) или 2 (X-)"),
    )
    for args, text in cases:
        res = p.run(35, args, text=True)
        assert res.status == 5 and res.text == text


# ---------------- дефекты прогона на VRC 2026-12-07 ----------------


def _tick(hb: int, x: int, moving: int = 1) -> dict:
    return {"hb_mirror": hb, "x": x, "moving": moving}


def test_freeze_needs_distinct_mirror_ticks():
    # ПК читает чаще, чем Mirror публикует позу: повтор одного тика — не остановка робота.
    repeats = [(0.00, _tick(1, 100)), (0.01, _tick(1, 100)), (0.02, _tick(1, 100)), (0.03, _tick(1, 100))]
    assert pc_probe._freeze_time(repeats, 0.0) is None
    three = [(0.0, _tick(1, 100)), (0.1, _tick(2, 100)), (0.2, _tick(3, 100)), (0.3, _tick(3, 100))]
    assert pc_probe._freeze_time(three, 0.0) is None
    four = [
        (0.0, _tick(1, 100)),
        (0.1, _tick(2, 120)),
        (0.2, _tick(3, 130)),
        (0.3, _tick(4, 130)),
        (0.35, _tick(4, 130)),
        (0.4, _tick(5, 130)),
        (0.5, _tick(6, 130)),
    ]
    assert pc_probe._freeze_time(four, 0.0) == 0.2
    # После конца хода Mirror тикает, а позу не публикует: такие сэмплы не считаются.
    idle = [(0.1 * i, _tick(i, 100, moving=0)) for i in range(1, 7)]
    assert pc_probe._freeze_time(idle, 0.0) is None


def test_movl_return_time_is_the_moving_flag_not_the_answer():
    # Ответ теста 30 приходит после ожидания успокоения позы: время возврата MovL — по флагу moving.
    samples = [
        (0.10, _tick(1, 100)),
        (0.30, {"event": "action"}),
        (0.35, _tick(2, 110)),
        (0.42, _tick(3, 111, moving=0)),
        (0.60, _tick(4, 111, moving=0)),
    ]
    assert pc_probe._movl_return_time(samples, 0.9) == 0.42
    assert pc_probe._movl_return_time(samples[:3], 0.9) == 0.9


def test_motion_suite_resets_override_request(monkeypatch):
    # 0x1451 с прошлого прогона держал 20: Mirror не видел изменения и Override «не вызывался».
    run, p = _start()
    try:
        p.write(pc_probe.CTRL + 1, 20)
        p.write(pc_probe.CTRL + 7, 1)
        real_send, real_run = p.send, p.run
        at_first_move: list[list[int]] = []

        def send(test, args=None):
            if test == 30 and not at_first_move:
                at_first_move.append(p.read(pc_probe.CTRL + 1) + p.read(pc_probe.CTRL + 7))
            return real_send(test, args)

        def run_until_unwind(test, *a, **k):
            if test == 32:
                raise pc_probe.MotionAbort("конец проверки")
            return real_run(test, *a, **k)

        p.send, p.run = send, run_until_unwind
        # Вместо стоп-тестов — чужая запись в 0x1451 между шагами: шаг override обязан обнулить сам.
        monkeypatch.setattr(pc_probe, "_stop_test", lambda pr, *a, **k: pr.write(pc_probe.CTRL + 1, 20))
        monkeypatch.setattr("builtins.input", lambda _p: "yes")
        rep = pc_probe.run_motion(p)
        assert at_first_move == [[0, 0]]
        assert rep.data["override_in_mirror"]["result"] == "ок"
    finally:
        p.close()
        run.stop()


def test_pass_chain_restores_mirror_pose_flag():
    run, p = _start()
    try:
        assert p.run(29).ok
        for before, mode in ((1, 0), (1, 2), (0, 1)):
            p.write(pc_probe.CTRL + 2, before)
            assert p.run(31, [4, 20, 10, mode], timeout=30).vals[:1] == [1]
            assert p.read(pc_probe.CTRL + 2) == [before]
    finally:
        p.close()
        run.stop()


def test_move_reports_settled_pose(monkeypatch):
    # MovL возвращается за 2 мм (на повороте — за 2°) до цели, остаток доезжает во время DELAY.
    run, p = _start(early_mm=2.0)
    try:
        assert p.run(29).ok
        res = pc_probe.move_rel(p, 200, spd=10)
        assert [pc_probe.s16(v) for v in res.vals[2:6]] == [3180, -2100, -400, -1000]
        assert [pc_probe.s16(v) for v in res.vals[7:12]] == [3200, -2100, -400, -1000, 1]
        assert pc_probe.move_rel(p, -200, spd=10).ok
        rot = [pc_probe.s16(v) for v in p.run(33, timeout=30).vals]
        assert (rot[1], rot[6]) == (30, 20)  # dRZ в момент возврата MovL: вперёд и обратно
        assert (rot[7], rot[11], rot[12]) == (50, 0, 1)  # после успокоения позы

        def stop_here(*_a, **_k):
            raise pc_probe.MotionAbort("конец проверки")

        monkeypatch.setattr(pc_probe, "_stop_test", stop_here)
        monkeypatch.setattr("builtins.input", lambda _p: "yes")
        rep = pc_probe.run_motion(p)
        move = rep.data["move_20mm"]
        assert (move["at_return_x10"][0], move["settled_x10"][0], move["settled"]) == (3180, 3200, True)
        assert rep.errors == {"движение": "конец проверки"}  # go_back вернул робота, не прервав набор
    finally:
        p.close()
        run.stop()


def test_go_back_waits_for_settled_pose(monkeypatch):
    class Creeping:
        xs = [3170, 3185, 3200, 3200, 3200]

        def live_fresh(self):
            x = self.xs.pop(0) if len(self.xs) > 1 else self.xs[0]
            return {"x": x, "y": -2100, "z": -400, "rz": -1000}

    def no_move(*_a, **_k):
        raise AssertionError("ход по позе, которая ещё меняется")

    monkeypatch.setattr(pc_probe, "move_rel", no_move)
    pc_probe.go_back(Creeping(), {"x": 3200, "y": -2100, "z": -400, "rz": -1000})


def test_stretched_arm_start_refuses_motion():
    # SetGlobalPoint отвергает руку при J2 = 0: проба обязана жить и отказывать в движении.
    run, p = _start(stretched_arm=True)
    try:
        assert any("J2" in line for line in run.robot.console)
        res = p.run(29, text=True)
        why = "точки не объявлены (рука вытянута? выполни `pc_probe.py back` или отверни J2 и перезапусти)"
        assert res.status == 5 and res.text == why
        res = pc_probe.move_rel(p, 200)
        assert res.status == 5 and res.text == why + " — движение запрещено"
        assert run.robot.pose["X"] == 600.0
    finally:
        p.close()
        run.stop()


def test_hanging_setters_not_run_by_default(capsys):
    run, p = _start()
    try:
        rep = pc_probe.Report()
        pc_probe.check_robot(p, rep)
        assert "HIGH" in run.robot.accur_calls and "ROUGH" not in run.robot.accur_calls
        assert run.robot.rsmaster_calls == 0
        assert p.run(22).status == 5  # и сама проба без явного ARG0=1 мастер RS-485 не зовёт
        assert run.robot.rsmaster_calls == 0
        args = ["--host", "127.0.0.1", "--port", str(run.port), "--unit", str(dry_run.UNIT)]
        seen: list[dict] = []
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(pc_probe, "run_safe", lambda _p, _rep, **kw: seen.append(kw))
            capsys.readouterr()
            assert pc_probe.main(args + ["safe", "--accur-rough", "--rsmaster"]) == 0
        assert seen == [{"accur_rough": True, "rsmaster": True}]
        out = capsys.readouterr().out
        assert "ВНИМАНИЕ: --accur-rough" in out and "ВНИМАНИЕ: --rsmaster" in out
        pc_probe.check_robot(p, rep, accur_rough=True, rsmaster=True)
        assert "ROUGH" in run.robot.accur_calls and run.robot.rsmaster_calls == 1
    finally:
        p.close()
        run.stop()


def test_mb_read_reports_raw_value(env):
    run, p = env
    p.write(0x1700, 0x8000)
    res = p.run(7, [0x1700], text=True)
    expected = {"51": "tostring=32768|type=number", "54": "tostring=32768|type=number|math.type=integer"}
    assert res.vals == [0x8000] and res.text == expected[run.lua_version]
    assert p.run(8, [0x1700, 0x8000]).ok and run.robot.raw_writes[0x1700] == -32768
    assert p.run(8, [0x1700, 0x8000, 1]).ok and run.robot.raw_writes[0x1700] == 32768
    p.write(0x1700, 0)


def test_main_switches_console_to_utf8(monkeypatch):
    # Консоль cp1251 не печатает «≈ → ↔» и обрывала проверки на середине.
    out = io.TextIOWrapper(io.BytesIO(), encoding="cp1251")
    err = io.TextIOWrapper(io.BytesIO(), encoding="cp1251")
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)

    def no_link(_self):
        raise pc_probe.ProbeError("нет соединения (имитация)")

    monkeypatch.setattr(pc_probe.Probe, "connect", no_link)
    monkeypatch.setattr(pc_probe, "save", lambda *a: None)
    assert pc_probe.main(["--host", "127.0.0.1", "--port", "1", "globals"]) == 2
    assert (out.encoding, err.encoding) == ("utf-8", "utf-8")


# ---------------- ревью, раунд 1: стоп с ПК во время доезда ----------------


def _wait_moving(p, value: int) -> None:
    deadline = time.monotonic() + 10
    while p.live()["moving"] != value:
        assert time.monotonic() < deadline, f"LIVE moving так и не стал {value}"


def _pc_stop(p) -> None:
    p.write(pc_probe.CTRL, p.read(pc_probe.CTRL)[0] + 1)


def test_pc_stop_during_settle_stops_the_arm():
    # MovL вернулся за 20 мм до цели: стоп в этот момент обязан остановить доезжающую руку.
    run, p = _start(early_mm=20.0)
    try:
        assert p.run(29).ok
        seq = p.send(30, [400, 0, 0, 10])
        _wait_moving(p, 1)
        _wait_moving(p, 0)
        _pc_stop(p)
        res = p.wait(seq, 15)
        assert res.vals[1] == 1  # stop_seen
        assert run.robot.motion_log == ["MovL", "MotionStop"]
        assert 320.0 <= run.robot.pose["X"] < 335.0  # цель 340.0
    finally:
        p.close()
        run.stop()


def test_pc_stop_in_rotation_return_tail():
    run, p = _start(early_mm=4.0)
    try:
        run.robot.tail_speed = 4.0  # °/с: доезд 4° длится 1 с
        assert p.run(29).ok
        seq = p.send(33)
        _wait_moving(p, 1)
        _wait_moving(p, 0)  # возврат: MovL уже вернулся, рука доезжает
        _pc_stop(p)
        res = p.wait(seq, 20)
        assert run.robot.motion_log == ["MovL", "MovL", "MotionStop"]
        assert run.robot.pose["R"] > -99.0  # цель возврата -100.0
        assert res.vals[5] == 0 and "стоп с ПК во время возврата" in p.fetch_text()
    finally:
        p.close()
        run.stop()


def test_pc_stop_cancels_rotation_return():
    run, p = _start()
    try:
        assert p.run(29).ok
        seq = p.send(33)
        _wait_moving(p, 1)
        _pc_stop(p)
        res = p.wait(seq, 20)
        res.text = p.fetch_text()
        assert run.robot.motion_log == ["MovL", "MotionStop"]  # возврата после стопа нет
        assert -100.0 < run.robot.pose["R"] < -95.0
        assert run.robot.points["GL_PROBE"]["R"] == -100.0  # точка всё равно возвращена
        assert res.vals[5] == 0 and "возврат НЕ выполнен: стоп с ПК" in res.text
        record, note = pc_probe._axis4_record("SetGlobalPoint", res)
        assert record["back_ok"] is False and "возврат НЕ выполнен: стоп с ПК" in note
    finally:
        p.close()
        run.stop()


def test_unsettled_rotation_does_not_command_return():
    run, p = _start(early_mm=5.0)
    try:
        run.robot.tail_speed = 1.0  # °/с: 5° доезжают 5 с — дольше, чем 100 чтений по 20 мс
        assert p.run(29).ok
        res = p.run(33, timeout=30, text=True)
        assert run.robot.motion_log == ["MovL"]
        assert res.vals[5] == 0 and res.vals[12] == 0
        assert "возврат НЕ выполнен: поза не успокоилась" in res.text
        assert run.robot.points["GL_PROBE"]["R"] == -100.0
    finally:
        p.close()
        run.stop()


def test_axis4_note_says_not_settled():
    vals = [1, 32, 0, 0, 0, 1, 0, 32, 0, 0, 0, 0, 0]  # settled = 0, «после успокоения» ΔRZ 3.2°
    record, note = pc_probe._axis4_record("SetGlobalPoint", pc_probe.Result(1, vals, text=""))
    assert record["settled"] is False and record["d_rz_settled_deg"] is None
    assert "не успокоилась" in note and "после успокоения ΔRZ" not in note
    vals[12] = 1
    record, note = pc_probe._axis4_record("SetGlobalPoint", pc_probe.Result(1, vals, text=""))
    assert record["d_rz_settled_deg"] == 3.2 and "после успокоения ΔRZ 3.2°" in note


def test_freeze_needs_time_span():
    # Быстрый Mirror (в простое VRC — тысячи Гц): много тиков за миллисекунды ещё не остановка.
    burst = [(0.002 * i, _tick(i, 100)) for i in range(20)]
    assert pc_probe._freeze_time(burst, 0.0) is None
    slow3 = [(0.0, _tick(1, 100)), (0.2, _tick(2, 100)), (0.4, _tick(3, 100))]
    assert pc_probe._freeze_time(slow3, 0.0) is None
    long = [(0.05 * i, _tick(i, 100)) for i in range(7)]  # 7 тиков, 0.3 с
    assert pc_probe._freeze_time(long, 0.0) == 0.0


# ---------------- ревью, раунд 2: стоп в доезде тестов 31 и 32 ----------------


def test_pc_stop_in_pass_chain_tail():
    run, p = _start(early_mm=1.5)
    try:
        run.robot.tail_speed = 1.5  # мм/с: доезд 1.5 мм длится 1 с
        assert p.run(29).ok
        seq = p.send(31, [4, 20, 10, 0])
        _wait_moving(p, 1)
        _wait_moving(p, 0)  # цепочка выдана, последний MovL вернулся, рука доезжает
        _pc_stop(p)
        res = p.wait(seq, 20)
        assert res.vals[1] == 1 and run.robot.motion_log[-1] == "MotionStop"
        assert run.robot.pose["X"] > 300.3  # цепочка кончается в 300.0
        assert pc_probe.s16(res.vals[3]) > 3  # ×0.1: отклонение от старта — по позе покоя
    finally:
        p.close()
        run.stop()


def test_pass_chain_time_is_taken_at_movl_return():
    run, p = _start(early_mm=1.5)
    try:
        run.robot.tail_speed = 1.5  # ответ пробы приходит на ≈1 с позже возврата MovL
        assert p.run(29).ok
        res, movl_s = pc_probe._run_chain(p, [4, 20, 10, 0])
        assert res.vals[:1] == [1] and movl_s is not None
        assert res.wall_s - movl_s > 0.5
    finally:
        p.close()
        run.stop()


def test_pass_chain_times_record_movl_return(monkeypatch):
    class Still:
        def live_fresh(self):
            return {}

    answer = pc_probe.Result(1, [1, 0, 20, 0], wall_s=9.0)
    monkeypatch.setattr(pc_probe, "_run_chain", lambda _p, _args: (answer, 1.25))
    monkeypatch.setattr(pc_probe, "go_back", lambda _p, _start: None)
    assert pc_probe._pass_chain_times(Still()) == {
        "без записей": 1.25,
        "Mirror пишет позу": 1.25,
        "Motion пишет между точками": 1.25,
    }


def test_pc_stop_cancels_unwind_return():
    run, p = _start()
    try:
        assert p.run(29).ok
        seq = p.send(32)
        _wait_moving(p, 1)
        _pc_stop(p)
        res = p.wait(seq, 20)
        res.text = p.fetch_text()
        assert run.robot.motion_log == ["MovL", "MotionStop"]
        assert res.vals == [1, 0, 1] and res.text == "стоп с ПК: возврат не командуется"
        data, note = pc_probe._unwind_record(res)
        assert data == {"caught": True, "move_after": False, "err": "стоп с ПК: возврат не командуется"}
        assert "возврат не командовался: стоп с ПК" in note and "НЕ работает" not in note
    finally:
        p.close()
        run.stop()


def test_unsettled_unwind_does_not_command_return():
    run, p = _start()
    try:
        assert p.run(29).ok
        run.robot.shake = 0.2
        res = p.run(32, timeout=30, text=True)
        assert run.robot.motion_log == ["MovL"]
        assert res.vals == [1, 0, 1] and res.text == "поза не успокоилась после хода вперёд"
    finally:
        p.close()
        run.stop()


def test_pc_stop_in_unwind_return_tail():
    run, p = _start(early_mm=1.5)
    try:
        run.robot.tail_speed = 1.5
        assert p.run(29).ok
        seq = p.send(32)
        deadline = time.monotonic() + 15
        while not (run.robot.motion_log.count("MovL") == 2 and run.robot.tail is not None):
            assert time.monotonic() < deadline, "хода назад не было"
            time.sleep(0.005)
        _pc_stop(p)
        p.wait(seq, 20)
        assert run.robot.motion_log == ["MovL", "MovL", "MotionStop"]
        assert run.robot.pose["X"] > 300.2  # цель возврата 300.0
    finally:
        p.close()
        run.stop()


def test_pass_stop_verdict_needs_shorter_time():
    interrupted, text = pc_probe._pass_stop_verdict(3.0, 0.4, 1.4)
    assert interrupted is True and text.startswith("стоп ПРЕРЫВАЕТ")
    # Встал не в старте, но шёл столько же, сколько полная цепочка: это мог быть недоезд.
    interrupted, text = pc_probe._pass_stop_verdict(3.0, 1.35, 1.4)
    assert interrupted is None and "сказать нельзя" in text and "ПРЕРЫВАЕТ" not in text
    assert pc_probe._pass_stop_verdict(3.0, 0.4, "ошибка 2")[0] is None
    assert pc_probe._pass_stop_verdict(3.0, None, 1.4)[0] is None
    assert pc_probe._pass_stop_verdict(0.0, 1.4, 1.4)[0] is False


# ---------------- раунд 4: серво по команде и отвод J2 из вытянутой позы ----------------

NO_SERVO = "серво не включено командой `pc_probe.py servo on` — движение запрещено"


def _args(run) -> list[str]:
    return ["--host", "127.0.0.1", "--port", str(run.port), "--unit", str(dry_run.UNIT)]


MOTION_CALLS = (
    (30, [200, 0, 0, 5]),
    (31, [4, 20, 10, 0]),
    (32, []),
    (33, []),
    (34, pc_probe.text_regs("RZ")),
    (35, [1, 10, 100]),
)


def test_motion_refused_without_servo():
    run, p = _start(servo=False)
    try:
        assert p.run(29).ok
        for test, args in MOTION_CALLS:
            res = p.run(test, args, text=True)
            assert (test, res.status, res.text) == (test, 5, NO_SERVO)
        assert run.robot.motion_log == []
    finally:
        p.close()
        run.stop()


def test_servo_off_refuses_again():
    run, p = _start()
    try:
        assert p.run(29).ok
        assert pc_probe.move_rel(p, 100).ok
        assert p.run(20, [0]).ok
        res = pc_probe.move_rel(p, -100)
        assert (res.status, res.text) == (5, NO_SERVO)
        assert run.robot.motion_log == ["MovL"]
    finally:
        p.close()
        run.stop()


def _back(p, move: bool):
    res = p.run(36, [1 if move else 0], timeout=60, text=True)
    return res, [pc_probe.s16(v) for v in res.vals]


def test_back_from_stretched_arm():
    run, p = _start(stretched_arm=True)
    try:
        assert p.run(29).status == 5
        res, vals = _back(p, True)
        assert res.ok, res.text
        assert run.robot.motion_log == ["MovP"] and run.robot.movp_calls == [("GL_BACK", ("SPD10",))]
        assert run.robot.points["GL_BACK"] == {"X": 500.0, "Y": 0.0, "Z": -40.0, "R": -100.0}
        assert run.robot.pose == {"X": 500.0, "Y": 0.0, "Z": -40.0, "R": -100.0}
        # нужен был, X, Y, Z, RZ ×0.1 после, рука после, цель X, двигал, точки объявлены, способ
        assert vals == [1, 5000, 0, -400, -1000, 1, 5000, 1, 1, 2]
        assert p.run(29).ok and pc_probe.move_rel(p, 100).vals[:1] == [1]
    finally:
        p.close()
        run.stop()


def test_back_preview_reads_only():
    run, p = _start(servo=False, stretched_arm=True)
    try:
        res, vals = _back(p, False)
        assert res.ok and vals == [1, 6000, 0, -400, -1000, -1, 5000, 0, 0, 2]
        assert "точка-точка (MovP)" in res.text
        assert run.robot.motion_log == [] and run.robot.servo_calls == []
        assert run.robot.points == {}
    finally:
        p.close()
        run.stop()


def test_back_not_needed_inside_zone():
    run, p = _start(stretched_arm=True)
    try:
        run.robot.pose.update(X=400.0, Y=100.0)  # оператор увёл сам: двигать нечего, точки объявить
        res, vals = _back(p, True)
        assert res.ok and (vals[0], vals[7], vals[8], vals[9]) == (0, 0, 1, 0)
        assert run.robot.motion_log == [] and p.run(29).ok
    finally:
        p.close()
        run.stop()


def test_back_target_in_100_mm_steps_keeps_the_sign():
    run, p = _start(servo=False)
    try:
        for (x, y), target in (((-600.0, 0.0), -5000), ((590.0, 200.0), 3900), ((60.0, 530.0), 0)):
            run.robot.pose.update(X=x, Y=y)
            res, vals = _back(p, False)
            assert res.ok and (vals[0], vals[6]) == (1, target)
        assert run.robot.motion_log == []
    finally:
        p.close()
        run.stop()


def test_back_refused_when_even_x0_is_too_far():
    run, p = _start()
    try:
        run.robot.pose.update(X=100.0, Y=580.0)
        for move in (False, True):
            res, _ = _back(p, move)
            assert res.status == 5 and "даже при X = 0" in res.text
        assert run.robot.motion_log == []
    finally:
        p.close()
        run.stop()


def test_back_without_servo():
    run, p = _start(servo=False, stretched_arm=True)
    try:
        res, _ = _back(p, True)
        assert (res.status, res.text) == (5, NO_SERVO)
        assert run.robot.motion_log == []
    finally:
        p.close()
        run.stop()


@pytest.mark.parametrize("hand", [1, 0])
def test_back_linear_when_hand_known(hand):
    # Рука читается 0 или 1 — прямой отвод вдоль X (MovL, Override 10 %), без MovP.
    run, p = _start()
    try:
        run.robot.fixed_hand = hand
        run.robot.pose.update(X=580.0, Y=0.0)
        res, vals = _back(p, False)
        assert res.ok and (vals[6], vals[9]) == (4800, 1) and "прямая (MovL)" in res.text
        assert run.robot.motion_log == []
        res, vals = _back(p, True)
        assert res.ok, res.text
        assert run.robot.motion_log == ["MovL"] and run.robot.movp_calls == []
        assert run.robot.move_overrides == [10] and run.robot.override == 100
        assert run.robot.point_hands["GL_BACK"] == hand
        assert run.robot.pose == {"X": 480.0, "Y": 0.0, "Z": -40.0, "R": -100.0}
        assert (vals[7], vals[8], vals[9]) == (1, 1, 1) and p.run(29).ok
    finally:
        p.close()
        run.stop()


@pytest.mark.parametrize(("x", "target", "kind"), [(580.0, 480.0, "MovL"), (600.0, 500.0, "MovP")])
def test_back_keeps_y_z_rz_exactly(x, target, kind):
    # -6.401 * 10 / 10 даёт другое число: цель обязана брать то, что отдал геттер, без пересчёта.
    run, p = _start()
    try:
        assert (-6.401 * 10) / 10 != -6.401
        run.robot.pose.update(X=x, Y=6.401, Z=-6.401, R=-100.001)  # на X = 600 рука читается -1
        assert _back(p, True)[0].ok
        assert run.robot.motion_log == [kind]
        assert run.robot.points["GL_BACK"] == {"X": target, "Y": 6.401, "Z": -6.401, "R": -100.001}
    finally:
        p.close()
        run.stop()


@pytest.mark.parametrize(("hand", "expected"), [(None, 1), (0, 0)])
def test_back_point_hand(hand, expected):
    # Вытянутая рука читается как -1 — точка объявляется с рукой 1; настоящая 0 или 1 сохраняется.
    run, p = _start(stretched_arm=True)
    try:
        run.robot.fixed_hand = hand
        assert _back(p, True)[0].ok
        assert run.robot.point_hands["GL_BACK"] == expected
    finally:
        p.close()
        run.stop()


@pytest.mark.parametrize(("x", "kind"), [(600.0, "MovP"), (580.0, "MovL")])
def test_pc_stop_during_back(x, kind):
    run, p = _start(stretched_arm=True)
    try:
        run.robot.pose["X"] = x
        seq = p.send(36, [1])
        _wait_moving(p, 1)
        _pc_stop(p)
        res = p.wait(seq, 20)
        assert res.status == 5 and "стоп с ПК" in p.fetch_text()
        assert run.robot.motion_log == [kind, "MotionStop"] and run.robot.pose["X"] > x - 100.0
        assert "GL_PROBE" not in run.robot.points
        assert p.run(29).status == 5 and pc_probe.move_rel(p, 100).status == 5
    finally:
        p.close()
        run.stop()


@pytest.mark.parametrize(
    ("fault", "why", "x"),
    [("movp_error", "MovP", 600.0), ("movl_error", "MovL", 580.0), ("shake", "не успокоилась", 600.0)],
)
def test_failed_back_drops_old_points(fault, why, x):
    # Точки были объявлены при старте, потом руку вытянули: после неудачного отвода ими не двигаться.
    run, p = _start()
    try:
        assert p.run(29).ok
        run.robot.pose.update(X=x, Y=0.0)
        setattr(run.robot, fault, 0.2 if fault == "shake" else True)
        res, _ = _back(p, True)
        assert res.status == 5 and why in res.text
        run.robot.shake, run.robot.movl_error = 0.0, False
        moves = list(run.robot.motion_log)
        assert p.run(29).status == 5 and pc_probe.move_rel(p, 100).status == 5
        assert run.robot.motion_log == moves  # после неудачного отвода новых ходов нет
    finally:
        p.close()
        run.stop()


@pytest.mark.parametrize(("x", "y", "kind"), [(500.0, 300.0, "MovL"), (600.0, 0.0, "MovP")])
def test_back_refused_when_arm_did_not_move(x, y, kind):
    # Контроллер принял ход и не поехал: это не «отведена» — точки и якорь не принимаются.
    run, p = _start()
    try:
        run.robot.pose.update(X=x, Y=y)
        run.robot.frozen = True
        res, vals = _back(p, True)
        assert res.status == 5 and "рука не пришла в цель отвода" in res.text and vals[8] == 0
        run.robot.frozen = False
        assert p.run(29).status == 5 and pc_probe.move_rel(p, 100).status == 5
        assert run.robot.motion_log == [kind]
    finally:
        p.close()
        run.stop()


@pytest.mark.parametrize("axis", ["X", "Y", "Z", "R"])
def test_back_arrival_checks_each_axis(axis):
    run, p = _start()
    try:
        run.robot.pose.update(X=580.0, Y=0.0)
        run.robot.miss = {axis: 1.2}  # дальше допуска 1 мм (1°)
        res, vals = _back(p, True)
        assert res.status == 5 and "рука не пришла в цель отвода" in res.text and vals[8] == 0
        assert p.run(29).status == 5
    finally:
        p.close()
        run.stop()


def test_back_arrival_within_1_mm_is_accepted():
    run, p = _start()
    try:
        run.robot.pose.update(X=580.0, Y=0.0)
        run.robot.miss = {"X": 0.8, "Y": -0.8, "Z": 0.8, "R": -0.8}
        assert _back(p, True)[0].ok and p.run(29).ok
    finally:
        p.close()
        run.stop()


@pytest.mark.parametrize("hand", ["nil", 2])
def test_back_refused_when_hand_unreadable(hand):
    # MovP — только при руке -1. Не читается или чужое число — движения нет, и уже чтение это говорит.
    run, p = _start(stretched_arm=True)
    try:
        if hand == "nil":
            run.robot.nil_hand = True
        else:
            run.robot.fixed_hand = hand
        for move in (False, True):
            res, vals = _back(p, move)
            assert res.status == 5 and "RobotHand" in res.text and vals[9] == 0
        assert run.robot.motion_log == [] and run.robot.movp_calls == []
    finally:
        p.close()
        run.stop()


def test_motion_refused_when_hand_changed():
    # Точки объявлены с рукой 1: сменилась — ни один тест с движением не начинается.
    run, p = _start()
    try:
        assert p.run(29).ok
        run.robot.fixed_hand = 0
        for test, args in MOTION_CALLS:
            res = p.run(test, args, text=True)
            assert (test, res.status) == (test, 5) and "RobotHand" in res.text
        assert run.robot.motion_log == []
        run.robot.fixed_hand = None
        assert pc_probe.move_rel(p, 100).vals[:1] == [1]
    finally:
        p.close()
        run.stop()


def test_go_back_never_commands_z():
    # Старт Z = 0, после хода поза -0.1 мм: возврат не командует Z вверх.
    run, p = _start()
    try:
        run.robot.pose["Z"] = 0.0
        assert p.run(29).ok
        start = pc_probe.live_settled(p)
        run.robot.pose.update(X=run.robot.pose["X"] + 45.0, Z=-0.1)
        pc_probe.go_back(p, start)
        assert run.robot.points["GL_PROBE"]["Z"] == -0.1
        assert (run.robot.pose["X"], run.robot.pose["Z"]) == (300.0, -0.1)
    finally:
        p.close()
        run.stop()


def test_probe_has_no_joint_motion():
    lines = (HERE / "probe.lua").read_text(encoding="utf-8").splitlines()
    code = [line.split("--")[0] for line in lines]
    assert not [line for line in code if "MovJ" in line]


def test_motion_suite_from_stretched_arm(monkeypatch, capsys):
    run, p = _start(servo=False, stretched_arm=True)
    try:
        at_prompt: list[tuple] = []

        def prompt(answer):
            out = capsys.readouterr().out
            shown = "цель X 500.0" in out and "точка-точка (MovP)" in out
            at_prompt.append((list(run.robot.servo_calls), list(run.robot.motion_log), shown))
            return answer

        monkeypatch.setattr("builtins.input", lambda _text: prompt("no"))
        pc_probe.run_motion(p)
        assert run.robot.servo_calls == [] and run.robot.motion_log == []
        monkeypatch.setattr("builtins.input", lambda _text: prompt("yes"))
        rep = pc_probe.run_motion(p)
        assert at_prompt == [([], [], True), ([], [], True)]
        assert rep.errors == {}
        assert run.robot.motion_log[0] == "MovP" and run.robot.motion_log.count("MovP") == 1
        assert "MovJ" not in run.robot.motion_log
        assert rep.data["back"]["target_x_mm"] == 500.0 and "WritePoint RZ" in rep.data["axis4"]
    finally:
        p.close()
        run.stop()


def test_motion_suite_does_not_ask_when_back_impossible(monkeypatch):
    run, p = _start(servo=False)
    try:
        run.robot.pose.update(X=100.0, Y=580.0)

        def no_prompt(_text):
            raise AssertionError("спрашивать yes нечего: отвод невозможен")

        monkeypatch.setattr("builtins.input", no_prompt)
        rep = pc_probe.run_motion(p)
        assert "даже при X = 0" in rep.errors["движение"]
        assert run.robot.servo_calls == [] and run.robot.motion_log == []
    finally:
        p.close()
        run.stop()


def test_motion_suite_servo_off_only_on_success(monkeypatch):
    run, p = _start(servo=False)
    try:
        monkeypatch.setattr("builtins.input", lambda _p: "yes")
        monkeypatch.setattr(pc_probe, "_motion_suite", lambda _p, _rep: None)
        rep = pc_probe.run_motion(p)
        assert run.robot.servo_calls == ["on", "off"]
        assert not any("ОСТАЛОСЬ" in line for line in rep.findings)
        for error in (pc_probe.MotionAbort("имитация"), pc_probe.ProbeError("имитация обрыва")):
            run.robot.servo_calls.clear()

            def fail(_p, _rep, error=error):
                raise error

            monkeypatch.setattr(pc_probe, "_motion_suite", fail)
            rep = pc_probe.Report()
            try:
                pc_probe.run_motion(p, rep)
            except pc_probe.ProbeError:
                pass
            assert run.robot.servo_calls == ["on"]
            assert any("СЕРВО ОСТАЛОСЬ ВКЛЮЧЁННЫМ" in line for line in rep.findings)
    finally:
        p.close()
        run.stop()


@pytest.mark.parametrize(
    ("x", "target", "kind", "words"),
    [(600.0, "500.0", "MovP", "точка-точка (MovP)"), (580.0, "480.0", "MovL", "прямая (MovL)")],
)
def test_back_command_asks_yes(monkeypatch, capsys, x, target, kind, words):
    run, p = _start(stretched_arm=True)
    try:
        run.robot.pose["X"] = x
        shown: list[str] = []

        def prompt(answer):
            shown.append(capsys.readouterr().out)
            return answer

        monkeypatch.setattr("builtins.input", lambda _p: prompt("no"))
        assert pc_probe.main(_args(run) + ["back"]) == 1
        assert run.robot.motion_log == []
        assert f"X {x} Y 0.0" in shown[0] and f"цель X {target}" in shown[0] and words in shown[0]
        monkeypatch.setattr("builtins.input", lambda _p: prompt("yes"))
        capsys.readouterr()
        assert pc_probe.main(_args(run) + ["back"]) == 0
        assert run.robot.motion_log == [kind]
        assert f"X {target} Y 0.0" in capsys.readouterr().out
    finally:
        p.close()
        run.stop()


def test_axis_status_reads_and_moves_nothing(capsys):
    run, p = _start(servo=False)
    try:
        capsys.readouterr()
        assert pc_probe.main(_args(run) + ["axis"]) == 0
        out = capsys.readouterr().out
        for axis in (1, 2, 3, 4):
            assert f"ось {axis}: ок GetAxisStatus={axis}|0|nil|nil; GetMotionStatus=3" in out
        for bad in (0, 5):
            res = p.run(37, [bad], text=True)
            assert (res.status, res.text) == (5, "ось 1..4")
        assert run.robot.motion_log == [] and run.robot.servo_calls == []
    finally:
        p.close()
        run.stop()
