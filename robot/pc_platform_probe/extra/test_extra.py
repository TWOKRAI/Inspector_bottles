"""Тесты проб VRC.2a: настоящие ``x*.lua`` в Lua 5.1/5.2/5.4 (lupa) на маленьких подделках.

Что доказывает: программы грузятся, ничего не делают без GO, пишут результат в блок 0x1600
по раскладке, которую читает ``extra_read.py``; клиент сокета проходит с программой x3 весь
обмен. Что НЕ доказывает: поведение контроллера Delta и VRC. Подделки знают только то, что
в них записано. Настоящих соединений тесты не открывают.

Ожидаемые значения и адреса — литералы, не вычисляются из проверяемого кода.

Запуск:
    uv run --no-project --with lupa --with pymodbus==3.15.0 --with pytest \\
        python -m pytest robot/pc_platform_probe/extra/test_extra.py -q
"""

from __future__ import annotations

import importlib
import importlib.util
import io
import itertools
import json
import re
import sys
from pathlib import Path

import pytest

pytest.importorskip("lupa")
HERE = Path(__file__).resolve().parent
PROGRAMS = ("x1_calls.lua", "x2_task_error.lua", "x3_socket.lua")

PROBE_ID, STATE, STEP, HEARTBEAT, GO = 0x1600, 0x1601, 0x1602, 0x1603, 0x1604
IN1, IN2, IN3 = 0x1605, 0x1606, 0x1607


def _reader():
    spec = importlib.util.spec_from_file_location("extra_read", HERE / "extra_read.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["extra_read"] = mod
    spec.loader.exec_module(mod)
    return mod


class Stop(Exception):
    """Подделка «оператор нажал Stop»: выход из вечного цикла программы."""


class ProjectStop(Exception):
    """Подделка «ошибка задачи остановила весь проект»."""


class Fake:
    """Регистры, таймер и вызовы платформы. ``on_delay`` — «ПК», действующий между тиками."""

    def __init__(self, version: str = "52", *, signed: bool = True, task_error: str = "kill_task") -> None:
        runtime = importlib.import_module(f"lupa.lua{version}").LuaRuntime
        self.lua = runtime(unpack_returned_tuples=True)
        self.regs: dict[int, int] = {}
        self.ms = 0.0
        self.delays = 0
        self.limit = 20000
        self.signed = signed
        self.task_error = task_error
        self.tasks: list = []
        self.prints: list[str] = []
        self.calls: list[tuple[str, int]] = []  # (имя вызова, STEP в момент вызова)
        self.on_delay = None
        self.stop_after_end = True
        self.end_ticks = 0
        self.multi_cap = 10**6  # сколько слов реально переносит Multi*
        self._install()

    # ---- платформа ----
    def _note(self, name: str) -> None:
        self.calls.append((name, self.regs.get(STEP, 0)))

    def read(self, addr, _typ):
        addr = int(addr)
        value = self.regs.get(addr, 0)
        if addr in (0x1605, 0x1606):
            self._note(f"Read{addr:04X}")
        if not 0x1600 <= addr <= 0x1604:
            self._note("ReadModbus")
            self.ms += 2
        return value - 65536 if self.signed and value >= 32768 else value

    def write(self, addr, _typ, value):
        addr = int(addr)
        self.regs[addr] = int(value) % 65536
        if addr >= 0x1700:
            self._note("WriteModbus")
            self.ms += 3

    def multi_read(self, addr, n, _typ):
        self._note(f"MultiReadModbus{int(n)}")
        self.ms += int(n) // 10
        return self.lua.table_from([self.regs.get(int(addr) + i, 0) for i in range(min(int(n), self.multi_cap))])

    def multi_write(self, addr, n, _typ, values):
        self._note(f"MultiWriteModbus{int(n)}")
        self.ms += int(n) // 5
        for i in range(min(int(n), self.multi_cap)):
            self.regs[int(addr) + i] = int(values[i + 1]) % 65536

    def lua_print(self, *args):
        self.prints.append(" ".join(str(a) for a in args))

    def timer_on(self):
        self._t0 = self.ms

    def timer_read(self):
        return round(self.ms - self._t0)

    def delay(self, seconds):
        self.delays += 1
        self.ms += float(seconds) * 1000
        for task in list(self.tasks):
            try:
                task()
            except Exception as exc:
                if self.task_error == "kill_project":
                    raise ProjectStop(str(exc)) from exc
                if self.task_error == "kill_task":
                    self.tasks.remove(task)
        if self.on_delay:
            self.on_delay()
        if self.stop_after_end and self.regs.get(STATE) in (3, 4, 5):
            self.end_ticks += 1
        if self.delays >= self.limit or self.end_ticks >= 3:
            raise Stop

    def multitask(self, first, *others):
        self.tasks = list(others)
        first()

    def _install(self) -> None:
        g = self.lua.globals()
        g.ReadModbus = self.read
        g.WriteModbus = self.write
        g.MultiReadModbus = self.multi_read
        g.MultiWriteModbus = self.multi_write
        g.DELAY = self.delay
        g.TimerOn = self.timer_on
        g.TimerRead = self.timer_read
        g.MultiTask = self.multitask
        g.print = self.lua_print

    # ---- прогон ----
    def run(self, program: str) -> None:
        source = (HERE / program).read_text(encoding="utf-8")
        try:
            self.lua.execute(source)
        except (Stop, ProjectStop):
            pass

    def send_go(self, in1: int = 0, in2: int = 0, in3: int = 0) -> None:
        """«ПК»: как только программа ждёт GO, записать входы и GO (один раз)."""
        previous = self.on_delay

        def act() -> None:
            if self.regs.get(STATE) == 1 and not self.regs.get(GO):
                self.regs[IN1], self.regs[IN2], self.regs[IN3] = in1, in2, in3
                self.regs[GO] = 1
            if previous:
                previous()

        self.on_delay = act

    def block(self) -> list[int]:
        return [self.regs.get(0x1600 + i, 0) for i in range(256)]

    def names(self) -> set[str]:
        return {name for name, _ in self.calls}


class FakeSockets:
    """SocketServer контроллера и TCP-клиент ПК, соединённые в памяти.

    ``order``: какой порядок аргументов подделка считает верным. "syntax" — (port, spacing,
    delimiter, cmd, timeout); "example" — (port, spacing, cmd, delimiter, timeout); на чужом
    порядке бросает ошибку.
    """

    def __init__(
        self, fake: Fake, order: str = "syntax", line_cap: int = 1024, chunk: int = 0, busy: tuple = ()
    ) -> None:
        self.sticky = False  # неудачный вызов оставляет порт занятым
        self.spoiled: set[int] = set()
        self.on_block = None  # задано — SocketServer не возвращается, пока никто не подключился
        self.fake = fake
        self.order = order
        self.line_cap = line_cap
        self.servers: dict[int, dict] = {}
        self.hosts: list[int] = []
        make = fake.lua.eval(
            "function(recv, send, status) return { Receive = function(self) return recv() end,"
            " Send = function(self, d) return send(d) end,"
            " CheckStatus = function(self) return status() end } end"
        )

        def server(port, _spacing, a, b, timeout):
            fake._note("SocketServer")
            delimiter, cmd = (a, b) if order == "syntax" else (b, a)
            if int(port) in self.spoiled:
                raise OSError("0x0010 bind failed")
            if delimiter is None or cmd is not None:
                if self.sticky:
                    self.spoiled.add(int(port))
                raise ValueError("wrong arguments")
            if int(port) in busy:
                raise OSError("0x0010 bind failed")
            state = {"port": int(port), "timeout": float(timeout), "delimiter": delimiter, "clients": [], "rest": ""}
            self.servers[int(port)] = state

            def recv():
                fake._note("Receive")
                if state["rest"]:  # остаток живёт в сервере и переживает переподключение
                    part, state["rest"] = state["rest"][:chunk], state["rest"][chunk:]
                    fake.ms += 1
                    return part
                for client in state["clients"]:
                    if client.inbox:
                        line = client.inbox.pop(0)
                        fake.ms += 1
                        line = line[: self.line_cap]
                        if chunk:
                            line, state["rest"] = line[:chunk], line[chunk:]
                        return line
                fake.ms += state["timeout"] * 1000
                return None

            def send(data):
                fake._note("Send")
                fake.ms += 100
                for client in state["clients"]:
                    client.outbox += (str(data) + state["delimiter"]).encode()

            def status():
                fake._note("CheckStatus")
                return state["port"], "Connected" if state["clients"] else "DisConnected", 0

            if self.on_block:
                for _ in range(100):
                    if state["clients"]:
                        break
                    self.on_block()
                else:
                    del self.servers[int(port)]
                    raise RuntimeError("SocketServer так и не дождался клиента")
            return make(recv, send, status)

        g = fake.lua.globals()
        g.SocketServer = server
        g.CheckAllStatus = lambda: self._all_status()

    def _all_status(self):
        self.fake._note("CheckAllStatus")
        ports = self.fake.lua.table_from(sorted(self.servers))
        return ports, self.fake.lua.table_from([]), self.fake.lua.table_from([])

    def connect(self, port: int):
        sockets = self

        class Client:
            def __init__(self) -> None:
                self.inbox: list[str] = []
                self.outbox = b""
                self.partial = b""

            def sendall(self, data: bytes) -> None:
                self.partial += data
                while b"\r\n" in self.partial:
                    line, self.partial = self.partial.split(b"\r\n", 1)
                    self.inbox.append(line.decode())

            def recv(self, _size: int) -> bytes:
                if not self.outbox:
                    raise TimeoutError
                data, self.outbox = self.outbox, b""
                return data

            def settimeout(self, _value) -> None:
                pass

            def close(self) -> None:
                for server in sockets.servers.values():
                    if self in server["clients"]:
                        server["clients"].remove(self)

        self.hosts.append(port)
        if port not in self.servers:
            raise ConnectionRefusedError(port)
        client = Client()
        self.servers[port]["clients"].append(client)
        return client


class FakeLink:
    """Modbus-клиент ПК поверх регистров подделки."""

    def __init__(self, regs: dict[int, int]) -> None:
        self.regs = regs

    def read(self, addr: int, count: int = 1) -> list[int]:
        return [self.regs.get(addr + i, 0) for i in range(count)]

    def write(self, addr: int, value: int) -> None:
        self.regs[addr] = value % 65536


def _run_x3(
    order: str = "syntax",
    *,
    wrap=None,
    blocking: bool = False,
    timer: bool = True,
    timeout_reply=None,
    sticky=False,
    **fake_sockets,
):
    reader = _reader()
    fake = Fake()
    if not timer:
        fake.lua.globals().TimerOn = None
    sockets = FakeSockets(fake, order=order, **fake_sockets)
    sockets.sticky = sticky
    if timeout_reply:  # Receive по таймауту отвечает не nil, а rep(были_ли_данные)
        g = fake.lua.globals()
        lua_wrap = fake.lua.eval(
            "function(real, rep) return function(...) local obj = real(...) local old = obj.Receive"
            " local seen = false obj.Receive = function(self) local v = old(obj)"
            " if v == nil then return rep(seen) end seen = true return v end return obj end end"
        )
        g.SocketServer = lua_wrap(g.SocketServer, fake.lua.eval(timeout_reply))
    connect = (lambda port: wrap(sockets, port)) if wrap else sockets.connect
    ticks = itertools.count()  # «часы» ПК: одна единица на обращение, отказ после ~20 попыток
    driver = reader.SocketDriver(FakeLink(fake.regs), connect=connect, sleep=lambda _s: None, clock=lambda: next(ticks))
    if blocking:
        sockets.on_block = driver.step
    fake.on_delay = driver.step
    fake.send_go()
    fake.run("x3_socket.lua")
    return reader, fake, sockets, driver


# =====================  REDS  =================================================


@pytest.mark.parametrize("version", ["51", "52", "54"])
def test_all_programs_load_on_lua51_52_54(version):
    for number, program in enumerate(PROGRAMS, start=1):
        fake = Fake(version)
        FakeSockets(fake)
        fake.limit = 400
        fake.run(program)
        assert fake.regs[PROBE_ID] == number, program
        assert fake.regs[STATE] == 1, program


@pytest.mark.parametrize("program", PROGRAMS)
def test_nothing_runs_before_go(program):
    fake = Fake()
    sockets = FakeSockets(fake)
    for addr in range(0x1600, 0x1700):
        fake.regs[addr] = 0x5A5A  # мусор прошлого прогона, включая старый GO
    fake.limit = 600
    fake.run(program)
    assert fake.regs[STATE] == 1
    assert fake.regs[GO] == 0
    assert fake.regs[STEP] in (0, 1)  # 1 — только вход в MultiTask у x2/x3
    assert fake.regs[HEARTBEAT] > 0
    assert sockets.servers == {}
    assert not [n for n in fake.names() if n.startswith(("Multi", "WriteModbus", "Socket", "Receive", "Send"))]
    assert not [line for line in fake.prints if "намеренная ошибка" in line]
    if program == "x2_task_error.lua":
        assert fake.regs.get(0x1616, 0) == 0  # ошибка не брошена


@pytest.mark.parametrize("signed, value_a, value_b, code", [(True, -32768, -1, 2), (False, 32768, 65535, 1)])
def test_calls_reports_sign_and_timings(signed, value_a, value_b, code):
    reader = _reader()
    fake = Fake(signed=signed)
    fake.send_go(32768, 65535, 100)  # N = 100
    fake.run("x1_calls.lua")
    got = reader.decode(1, fake.block())
    assert got["state"] == 3
    assert (got["s9_a_value"], got["s9_b_value"]) == (value_a, value_b)
    assert (got["s9_a_code"], got["s9_b_code"]) == (code, code)
    assert [got[f"s9_back_{i}"] for i in range(5)] == [65535, 32768, 32767, 32768, 65535]
    assert got["timer_cal_ms"] == 200
    assert (got["n_fast"], got["n_multi"], got["n_print"]) == (100, 20, 20)
    # подделка: чтение 2 мс, запись 3 мс, MultiRead n//10 мс, MultiWrite n//5 мс
    expected = {
        "empty": 0,
        "read": 200,
        "write": 300,
        "mread30": 60,
        "mread60": 120,
        "mread120": 240,
        "mwrite30": 120,
        "mwrite60": 240,
        "mwrite120": 480,
        "print": 0,
    }
    for op, ms in expected.items():
        assert got[f"{op}_code"] == 1, op
        assert [got[f"{op}_ms{s}"] for s in (1, 2, 3)] == [ms, ms, ms], op
    assert got["mread120_extra"] == 120
    assert got["mwrite120_extra"] == 1
    assert any("MultiReadModbus" in line for line in fake.prints)
    assert any(line.startswith("read: 2.0000 мс на вызов") for line in reader.summary(1, got))


def test_calls_missing_function_is_a_result_code():
    reader = _reader()
    fake = Fake()
    fake.lua.globals().MultiReadModbus = None
    fake.send_go(32768, 65535, 100)
    fake.run("x1_calls.lua")
    got = reader.decode(1, fake.block())
    assert got["state"] == 3
    assert got["mread30_code"] == 3
    assert got["mread30_ms1"] == -1
    assert got["mwrite30_code"] == 1


@pytest.mark.parametrize(
    "mode, state, after_c1, after_c2, after_c3",
    [("kill_task", 3, 200, 0, 201), ("keep", 3, 200, 200, 201), ("kill_project", 2, 0, 0, 0)],
)
def test_task_error_counters_reported(mode, state, after_c1, after_c2, after_c3):
    reader = _reader()
    fake = Fake(task_error=mode)
    fake.send_go()
    fake.run("x2_task_error.lua")
    got = reader.decode(2, fake.block())
    assert got["state"] == state
    assert got["err_raised"] == 1
    assert got["err_kind"] == 1
    assert (got["idle_ms"], got["idle_c1"], got["idle_c2"], got["idle_c3"]) == (2000, 200, 200, 200)
    assert got["at_err_c2"] > 200
    assert (got["after_c1"], got["after_c2"], got["after_c3"]) == (after_c1, after_c2, after_c3)
    if mode == "kill_project":
        assert got["step"] == 20
    else:
        assert got["verdict"] == 1


def test_task_error_f2_never_ticks_is_a_result_code():
    reader = _reader()
    fake = Fake()
    fake.lua.globals().MultiTask = lambda first, *_others: first()
    fake.send_go()
    fake.run("x2_task_error.lua")
    got = reader.decode(2, fake.block())
    assert (got["state"], got["err_raised"], got["verdict"]) == (3, 0, 2)
    assert (got["idle_c2"], got["idle_c3"]) == (0, 0)


@pytest.mark.parametrize("order, used, try_syntax, try_example", [("syntax", 1, 1, 0), ("example", 2, 2, 1)])
def test_socket_records_working_argument_order(order, used, try_syntax, try_example):
    reader, fake, sockets, driver = _run_x3(order)
    got = reader.decode(3, fake.block())
    assert got["state"] == 3, got
    assert (got["order_used"], got["try_syntax"], got["try_example"]) == (used, try_syntax, try_example)
    # клиент ПК увидел на проводе признак конца строки подделки
    assert any(entry.get("data") == "b'ping*'" for entry in driver.log)
    # главный сервер (таймаут 0.5 с) и три своих сервера под другие таймауты
    assert [got[f"rx{i}_timeout_ms"] for i in range(4)] == [500, 1, 50, 2000]
    assert [got[f"rx{i}_call0_ms"] for i in range(4)] == [500, 1, 50, 2000]
    assert [got[f"rx{i}_call0_kind"] for i in range(4)] == [3, 3, 3, 3]  # вернул nil
    # подделка режет строку до 1024
    assert [got[f"line{n}_len"] for n in (64, 256, 1024, 4096)] == [64, 256, 1024, 1024]
    assert [got[f"two_read{i}_first"] for i in range(2)] == [ord("A"), ord("B")]
    assert (got["dis_status_before"], got["dis_status_after"]) == (2, 2)
    assert (got["dis_recv_kind"], got["reco_kind"], got["reco_len"]) == (3, 1, 4)
    assert (got["noclient_server"], got["noclient_kind"], got["noclient_ms"]) == (1, 3, 500)
    assert (got["main_port"], min(sockets.hosts)) == (5300, 5300)
    assert [got[f"line{n}_end"] for n in (64, 256, 1024, 4096)] == [1, 1, 1, 2]
    assert got["reco_first"] == ord("R")


def test_socket_neither_order_is_a_result_code():
    reader = _reader()
    fake2 = Fake()
    FakeSockets(fake2)

    def refuse(*_args):
        raise ValueError("нет такого вызова")

    fake2.lua.globals().SocketServer = refuse
    fake2.send_go()
    fake2.run("x3_socket.lua")
    got = reader.decode(3, fake2.block())
    assert (got["state"], got["order_used"], got["try_syntax"], got["try_example"]) == (3, 0, 2, 2)
    assert "Порядок аргументов: ни один, сервер не создан." in reader.summary(3, got)
    assert got["err_text"]


def test_socket_silent_pc_ends_with_error_state():
    reader = _reader()
    fake = Fake()
    FakeSockets(fake)
    fake.send_go()
    fake.run("x3_socket.lua")
    got = reader.decode(3, fake.block())
    assert (got["state"], got["fail_code"]) == (5, 1)


def _refusing(allowed: int):
    def wrap(sockets, port):
        if len(sockets.servers.get(port, {}).get("clients", [])) >= allowed:
            raise ConnectionRefusedError("занято")
        return sockets.connect(port)

    return wrap


def test_socket_pc_cannot_connect_marks_rows_not_measured():
    reader, fake, _sockets, driver = _run_x3(wrap=_refusing(0))
    got = reader.decode(3, fake.block())
    assert got["state"] == 3
    assert (got["send_pc_status"], got["send_code"]) == (2, 4)
    assert [got[f"rx{i}_pc"] for i in range(4)] == [2, 2, 2, 2]
    assert [got[f"rx{i}_call0_kind"] for i in range(4)] == [7, 7, 7, 7]
    assert [got[f"rx{i}_call0_ms"] for i in range(4)] == [-1, -1, -1, -1]
    assert [got[f"line{n}_end"] for n in (64, 256, 1024, 4096)] == [6, 6, 6, 6]
    assert (got["two_connect_pc"], got["two_read0_kind"], got["two_send"]) == (2, 7, 4)
    assert (got["dis_status_before"], got["dis_recv_kind"], got["reco_kind"]) == (7, 7, 7)
    assert any("ConnectionRefusedError" in entry.get("error", "") for entry in driver.log)
    text = "\n".join(reader.summary(3, got))
    assert "Два клиента: не измерено" in text and "таймаут 2000 мс: не измерено" in text


def test_socket_second_client_refused_is_a_result():
    reader, fake, _sockets, _driver = _run_x3(wrap=_refusing(1))
    got = reader.decode(3, fake.block())
    assert (got["state"], got["two_pc_status"], got["two_read0_first"]) == (3, 4, ord("A"))
    assert "Два клиента: второго не приняли." in reader.summary(3, got)


def test_socket_pc_send_failure_is_not_a_platform_result():
    def wrap(sockets, port):
        client = sockets.connect(port)
        send = client.sendall

        def sendall(data):
            if len(data) > 4000:
                raise OSError("сеть ПК")
            send(data)

        client.sendall = sendall
        return client

    reader, fake, _sockets, _driver = _run_x3(wrap=wrap, line_cap=100000)
    got = reader.decode(3, fake.block())
    assert (got["line1024_end"], got["line1024_len"]) == (1, 1024)
    assert (got["line4096_pc"], got["line4096_end"], got["line4096_first_kind"]) == (2, 6, 7)
    assert "Строка 4096: не измерено: действие ПК не вышло." in reader.summary(3, got)


def test_socket_chunked_receive_reads_whole_lines():
    reader, fake, _sockets, _driver = _run_x3(chunk=100, line_cap=100000)
    got = reader.decode(3, fake.block())
    assert [got[f"line{n}_len"] for n in (64, 256, 1024, 4096)] == [64, 256, 1024, 4096]
    assert [got[f"line{n}_end"] for n in (64, 256, 1024, 4096)] == [1, 1, 1, 1]
    assert (got["two_read0_first"], got["two_read0_len"], got["two_read1_first"]) == (65, 4, 66)


def test_socket_call_cap_is_flagged_and_leftovers_are_drained():
    reader, fake, _sockets, _driver = _run_x3(chunk=3, line_cap=100000)
    got = reader.decode(3, fake.block())
    assert [got[f"line{n}_end"] for n in (64, 256, 1024, 4096)] == [3, 3, 3, 3]
    assert (got["line64_calls"], got["line64_len"], got["line64_drained"]) == (12, 36, 28)
    assert (got["line1024_clean"], got["line4096_clean"]) == (1, 0)
    # не остаток строки: AAAA кусками по 3 байта — это два чтения, затем BBBB
    assert [got[f"two_read{i}_first"] for i in range(3)] == [65, 65, 66]
    assert [got[f"two_read{i}_len"] for i in range(3)] == [3, 1, 3]
    assert any("предел вызовов пробы" in line for line in reader.summary(3, got))


def test_socket_dirty_buffer_invalidates_the_next_row():
    reader, fake, _sockets, _driver = _run_x3(chunk=1, line_cap=100000)
    got = reader.decode(3, fake.block())
    assert (got["line1024_end"], got["line1024_clean"]) == (3, 0)
    assert (got["line4096_end"], got["line4096_first_kind"]) == (5, 7)


def test_socket_busy_port_is_not_a_wrong_argument_order():
    reader, fake, _sockets, _driver = _run_x3(busy=(5300,))
    got = reader.decode(3, fake.block())
    assert (got["state"], got["order_used"], got["main_port"]) == (3, 1, 5301)
    assert (got["base_syntax"], got["base_example"], got["base1_syntax"]) == (2, 2, 1)
    assert "0x0010 bind failed" in got["create_err_text"]


def test_socket_blocking_server_creation_still_gets_a_client():
    reader, fake, _sockets, _driver = _run_x3(blocking=True)
    got = reader.decode(3, fake.block())
    assert (got["state"], got["order_used"], got["send_code"]) == (3, 1, 1)
    assert [got[f"rx{i}_call0_kind"] for i in range(4)] == [3, 3, 3, 3]
    assert got["noclient_server"] == 2  # без клиента подделка не отпускает — ожидаемо


def test_socket_without_timer_reports_minus_one():
    reader, fake, _sockets, _driver = _run_x3(timer=False)
    got = reader.decode(3, fake.block())
    assert [got[f"line{n}_ms"] for n in (64, 256, 1024, 4096)] == [-1, -1, -1, -1]


@pytest.mark.parametrize(
    "reply",
    [
        "function() return function() return 'timeout' end end",
        "function() return function() return {} end end",
        "function() return function() return {''} end end",
        "function() return function() return '' end end",
        # на пустом входе nil, а после данных — пустая таблица: узнаётся только по длине 0
        "function() return function(seen) if seen then return {} end return nil end end",
    ],
)
def test_socket_non_nil_timeout_reply_ends_the_data(reply):
    reader, fake, _sockets, _driver = _run_x3(timeout_reply=f"({reply})()", line_cap=100000)
    got = reader.decode(3, fake.block())
    assert got["state"] == 3
    assert [got[f"line{n}_end"] for n in (64, 256, 1024, 4096)] == [1, 1, 1, 1]
    assert (got["two_drain_clean"], got["two_read0_first"], got["two_read1_first"]) == (1, 65, 66)
    assert fake.ms < 30000


def test_socket_idle_reply_is_published_and_stops_a_short_line():
    reply = "(function() return function() return 'timeout' end end)()"
    reader, fake, _sockets, _driver = _run_x3(timeout_reply=reply)  # подделка режет строку до 1024
    got = reader.decode(3, fake.block())
    assert (got["idle_kind"], got["idle_len"], got["idle_first"]) == (1, 7, ord("t"))
    assert (got["line4096_len"], got["line4096_end"]) == (1024, 2)  # не «чужие байты»


def test_socket_drain_is_bounded_by_time():
    """Ответ по таймауту каждый раз новый: ни длина 0, ни память о пустом входе не помогают."""
    reply = (
        "(function() local n = 0 return function() n = n + 1 return 'timeout ' .. n .. string.rep('.', n) end end)()"
    )
    reader, fake, _sockets, _driver = _run_x3(timeout_reply=reply)
    got = reader.decode(3, fake.block())
    assert got["state"] == 3
    drains = [step for name, step in fake.calls if name == "Receive" and step == 40]
    assert len(drains) == 20  # 20 вызовов по 500 мс = 10 с
    assert (got["line64_end"], got["two_drain_clean"]) == (5, 0)


@pytest.mark.parametrize(
    "state, step, codes, expected",
    [
        (1, 1, 0, "не дошли."),
        (2, 10, 0, "не дошли."),
        (2, 11, 2, "не дошли."),
        (0, 0, 0, "не дошли."),
        (3, 15, 0, "не дошли."),
        (3, 15, 2, "ни один, сервер не создан."),
    ],
)
def test_summary_x3_says_none_only_after_all_attempts(state, step, codes, expected):
    reader = _reader()
    regs = [0] * 256
    regs[0x00], regs[0x01], regs[0x02] = 3, state, step
    regs[0xF7] = codes  # base_syntax
    assert reader.summary(3, reader.decode(3, regs))[1] == f"Порядок аргументов: {expected}"


def test_socket_port_kept_busy_after_failed_call_is_still_found():
    reader, fake, _sockets, _driver = _run_x3("example", sticky=True)
    got = reader.decode(3, fake.block())
    assert (got["order_used"], got["main_port"]) == (2, 5301)
    assert (got["base_syntax"], got["base_example"]) == (2, 2)


def test_calls_print_repeats_grow_with_n():
    reader = _reader()
    fake = Fake()
    fake.send_go(32768, 65535, 5000)
    fake.run("x1_calls.lua")
    got = reader.decode(1, fake.block())
    assert (got["n_fast"], got["n_print"]) == (5000, 100)


def _x1_fields(**overrides):
    fields = {"state": 3, "step": 0, "timer_cal_ms": 200, "n_fast": 100, "n_multi": 20, "n_print": 20}
    for op in (
        "empty",
        "read",
        "write",
        "mread30",
        "mread60",
        "mread120",
        "mwrite30",
        "mwrite60",
        "mwrite120",
        "print",
    ):
        median = overrides.get(op, 100 if op == "empty" else 300)
        fields.update({f"{op}_code": 1, f"{op}_ms1": median, f"{op}_ms2": median, f"{op}_ms3": median})
    fields["timer_cal_ms"] = overrides.get("timer_cal_ms", 200)
    return fields


def test_summary_x1_subtracts_empty_loop_and_refuses_bad_timer():
    reader = _reader()
    lines = reader.summary(1, _x1_fields(mread30=80, write=90, print=9))
    assert any(line.startswith("read: 2.0000 мс") for line in lines)  # (300 - 100) / 100
    assert any(line.startswith("mread30: 3.0000 мс") for line in lines)  # (80 - 100 * 20 / 100) / 20
    assert any(line.startswith("write: не измерено, не дороже пустого цикла") for line in lines)
    assert any(line.startswith("print: не измерено, медиана 9 мс ниже разрешения") for line in lines)
    for cal in (0, 149, 301, -1):
        lines = reader.summary(1, _x1_fields(timer_cal_ms=cal))
        assert not any("мс на вызов" in line for line in lines), cal
        assert "не измерено" in lines[1], cal


def test_summary_x2_names_who_ticks_and_uses_heartbeat():
    reader = _reader()
    fields = {"state": 3, "step": 30, "idle_ms": 2000, "idle_c1": 200, "idle_c2": 100, "idle_c3": 0}
    fields |= {"err_raised": 1, "after_c1": 200, "after_c2": 0, "after_c3": 201}
    text = "\n".join(reader.summary(2, fields, True))
    assert "f1 100.0, f2 50.0, f3 0.0" in text
    assert "f1 тикает" in text and "f2 НЕ тикает" in text and "f3 тикает" in text
    assert "уже не работает" not in text
    assert "уже не работает" in "\n".join(reader.summary(2, fields, False))
    fields["state"] = 2
    assert "повтори read x2" in "\n".join(reader.summary(2, fields, True))
    stopped = "\n".join(reader.summary(2, fields, False))
    assert "проект стоит" in stopped and "тикает" not in stopped


class Recording(FakeLink):
    def __init__(self, regs):
        super().__init__(regs)
        self.written: list[int] = []

    def read(self, addr, count=1):
        self.regs[HEARTBEAT] = self.regs.get(HEARTBEAT, 0) + 1
        return super().read(addr, count)

    def write(self, addr, value):
        self.written.append(addr)
        super().write(addr, value)


def test_write_order_inputs_before_go_and_status_before_ack():
    reader = _reader()
    link = Recording({PROBE_ID: 1, STATE: 1})
    reader.cmd_go(link, 1, sleep=lambda _s: None)
    assert link.written == [IN1, IN2, IN3, GO]
    link = Recording({0x1608: 4, 0x1609: 5})
    assert reader.SocketDriver(link, connect=None, sleep=lambda _s: None).step() is True
    assert link.written == [IN2, IN1]
    assert (link.regs[IN1], link.regs[IN2]) == (4, 1)


def test_reader_go_waits_in_idle_window_and_refuses_bad_numbers():
    reader = _reader()
    link = Recording({PROBE_ID: 2, STATE: 0})
    with pytest.raises(reader.ReaderError, match="Подожди"):
        reader.cmd_go(link, 2, sleep=lambda _s: None)
    for kwargs in ({"n": 70000}, {"n": 20001}, {"n": -1}, {"port_base": 70000}, {"port_base": 80}):
        link = Recording({PROBE_ID: 1, STATE: 1})
        with pytest.raises(reader.ReaderError, match="допустимо"):
            reader.cmd_go(link, 1, sleep=lambda _s: None, **kwargs)
        assert link.written == [], kwargs


def test_tcp_port_range_is_checked(monkeypatch):
    reader = _reader()
    seen: list = []
    monkeypatch.setattr(reader.socket, "create_connection", lambda address, **_kw: seen.append(address))
    for port in (0, 504, 2999, 10001):
        with pytest.raises(reader.ReaderError):
            reader.tcp_connect(port)
    assert seen == []


class Scripted(Recording):
    """Программа x3 по сценарию: GO, один запрос «подключись», затем конец или обрыв связи."""

    def __init__(self, reader, dies: bool):
        super().__init__({PROBE_ID: 3, STATE: 1})
        self.reader, self.dies, self.dead, self.turn = reader, dies, False, 0

    def read(self, addr, count=1):
        if self.dead:
            raise self.reader.ReaderError("симулятор оборвал соединение")
        return super().read(addr, count)

    def sleep(self, seconds):
        if seconds != 0.02:
            return
        self.turn += 1
        if self.turn == 1:
            self.regs.update({STATE: 2, STEP: 12, 0x1608: 1, 0x1609: 1, 0x160A: 5300})
        elif self.turn == 3:
            if self.dies:
                self.dead = True
            else:
                self.regs[STATE] = 3


class Quiet:
    def close(self):
        pass


@pytest.mark.parametrize("dies", [False, True])
def test_cmd_socket_writes_report_even_when_modbus_dies(tmp_path, monkeypatch, dies):
    reader = _reader()
    monkeypatch.setattr(reader, "REPORTS", tmp_path)
    link = Scripted(reader, dies)

    def run():
        reader.cmd_socket(link, connect=lambda _port: Quiet(), sleep=link.sleep, clock=lambda: 0.0)

    if dies:
        with pytest.raises(reader.ReaderError):
            run()
    else:
        run()
    (folder,) = tmp_path.iterdir()
    saved = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert [entry["action"] for entry in saved["pc_log"]] == [1]
    assert saved["fields"]["step"] == 12  # блок, прочитанный до обрыва
    assert saved["fields"]["state"] == (2 if dies else 3)
    assert ("aborted" in saved, "stale_block" in saved) == (dies, dies)
    assert (folder / "report.md").exists()


def test_console_output_survives_replacement_character(tmp_path, monkeypatch):
    reader = _reader()
    monkeypatch.setattr(reader, "REPORTS", tmp_path)

    class Link(FakeLink):
        def close(self):
            pass

    monkeypatch.setattr(reader, "ModbusLink", lambda: Link({PROBE_ID: 1, 0x16C0: 0xFF00}))
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1251"))
    assert reader.main(["read", "x1"]) == 0
    sys.stdout.flush()
    assert "\ufffd" in raw.getvalue().decode("utf-8")


def test_calls_short_multi_blocks_are_flagged_and_scratch_is_cleared():
    reader = _reader()
    fake = Fake()
    fake.multi_cap = 60
    fake.send_go(32768, 65535, 100)
    fake.run("x1_calls.lua")
    got = reader.decode(1, fake.block())
    assert (got["mread60_code"], got["mread120_code"], got["mread120_extra"]) == (1, 4, 60)
    assert (got["mwrite60_code"], got["mwrite120_code"], got["mwrite120_extra"]) == (1, 4, 2)
    assert [fake.regs.get(0x1700 + i, 0) for i in range(120)] == [0] * 120


def test_step_marker_precedes_risky_call():
    fake = Fake()
    fake.send_go(32768, 65535, 10)
    fake.run("x1_calls.lua")
    steps = {name: step for name, step in reversed(fake.calls)}  # STEP первого вызова
    assert (steps["Read1605"], steps["Read1606"]) == (10, 10)
    assert steps["MultiReadModbus30"] == 131
    assert steps["MultiReadModbus120"] == 151
    assert steps["MultiWriteModbus30"] == 161

    fake = Fake(task_error="kill_project")
    fake.send_go()
    fake.run("x2_task_error.lua")
    assert fake.regs[STEP] == 20

    _reader_mod, fake, _sockets, _driver = _run_x3()
    risky = [(n, s) for n, s in fake.calls if n in ("SocketServer", "Receive", "Send", "CheckStatus", "CheckAllStatus")]
    assert risky[0] == ("SocketServer", 10)
    assert all(step >= 10 for _, step in risky)
    assert ("Send", 20) in risky
    assert ("CheckAllStatus", 55) in risky
    assert risky[-1] == ("Receive", 71)


def test_reader_host_is_loopback_only(monkeypatch):
    reader = _reader()
    assert reader.HOST == "127.0.0.1"
    assert (reader.PORT, reader.UNIT) == (504, 2)
    for argv in (
        ["read", "x1", "--host", "192.168.1.7"],
        ["--host", "10.0.0.1", "go", "x1"],
        ["socket", "--host", "x"],
    ):
        with pytest.raises(SystemExit):
            reader.build_parser().parse_args(argv)

    seen: list = []

    class Client:
        def __init__(self, host, **kwargs):
            seen.append((host, kwargs.get("port")))

        def connect(self):
            return True

        def close(self):
            pass

    monkeypatch.setattr(reader, "ModbusTcpClient", Client)
    reader.ModbusLink().close()
    monkeypatch.setattr(reader.socket, "create_connection", lambda address, **_kw: seen.append(address))
    reader.tcp_connect(5300)
    assert seen == [("127.0.0.1", 504), ("127.0.0.1", 5300)]

    source = (HERE / "extra_read.py").read_text(encoding="utf-8")
    assert set(re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", source)) == {"127.0.0.1"}


def test_reader_decodes_result_block(tmp_path, monkeypatch):
    reader = _reader()
    regs = [0] * 256
    regs[0x00], regs[0x01], regs[0x02], regs[0x03] = 1, 3, 999, 7
    regs[0x08], regs[0x09] = 0x8000, 0xFFFF  # i32 -32768 = [lo, hi]
    regs[0x0A], regs[0x0B] = 0xFFFF, 0x0000  # i32 65535
    regs[0x20] = 1  # empty_code
    regs[0x28] = 1  # read_code
    regs[0x29], regs[0x2A] = 0x86A0, 0x0001  # read_ms1 = 100000
    regs[0x2B], regs[0x2C] = 0xFFFF, 0xFFFF  # read_ms2 = -1
    got = reader.decode(1, regs)
    assert (got["probe_id"], got["state"], got["step"], got["heartbeat"]) == (1, 3, 999, 7)
    assert (got["s9_a_value"], got["s9_b_value"]) == (-32768, 65535)
    assert (got["read_code"], got["read_ms1"], got["read_ms2"]) == (1, 100000, -1)

    monkeypatch.setattr(reader, "REPORTS", tmp_path)
    link = FakeLink({0x1600 + i: v for i, v in enumerate(regs)})
    folder = reader.cmd_read(link, 1, sleep=lambda _s: None)
    assert folder.parent == tmp_path and re.fullmatch(r"\d{4}-\d\d-\d\d_\d{6}_x1", folder.name)
    saved = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    assert saved["fields"]["s9_a_value"] == -32768
    assert saved["heartbeat_grows"] is False
    assert len(saved["raw"]) == 256
    assert "s9_a_value" in (folder / "report.md").read_text(encoding="utf-8")


def test_reader_go_refuses_wrong_or_dead_program():
    reader = _reader()

    class Live(FakeLink):
        def read(self, addr, count=1):
            self.regs[HEARTBEAT] = self.regs.get(HEARTBEAT, 0) + 1
            return super().read(addr, count)

    for regs in ({PROBE_ID: 2, STATE: 1}, {PROBE_ID: 1, STATE: 3}):
        link = Live(dict(regs))
        with pytest.raises(reader.ReaderError):
            reader.cmd_go(link, 1, sleep=lambda _s: None)
        assert GO not in link.regs
    dead = FakeLink({PROBE_ID: 1, STATE: 1})
    with pytest.raises(reader.ReaderError):
        reader.cmd_go(dead, 1, sleep=lambda _s: None)
    live = Live({PROBE_ID: 1, STATE: 1})
    reader.cmd_go(live, 1, sleep=lambda _s: None)
    assert (live.regs[IN1], live.regs[IN2], live.regs[IN3], live.regs[GO]) == (32768, 65535, 0, 1)
