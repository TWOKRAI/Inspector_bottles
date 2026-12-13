"""y6: рука Virtual Robot в окне симулятора проекта (``Services.robot_comm.gui.sim_view``).

Читает суставы из регистров VRC (127.0.0.1:504, 0x0168) и подаёт их тем же видам, что рисуют
робота линии. Только чтение: в робота ничего не пишется, в ``Services/`` ничего не меняется.

Запуск из корня проекта (VRC должен быть открыт, двигать — Jog-ом или программой):

    .venv\\Scripts\\python.exe robot\\pc_platform_probe\\extra\\y6_vrc_view.py

Серво, ошибки и цель хода из VRC не читаются: соответствующие подписи окна не значат ничего.
Длины плеч 300 + 300 мм получены из регистров VRC (проба y5), с шильдиком робота не сверены.
"""

import argparse
import struct
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[2]), str(HERE)]

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from Services.robot_comm.core.params_v2 import PARAM_ID, PARAMS  # noqa: E402
from Services.robot_comm.core.protocol_v2 import REG  # noqa: E402
from Services.robot_comm.gui.line_source import LineRobotState  # noqa: E402
from Services.robot_comm.gui.sim_view import build_window  # noqa: E402
from Services.robot_comm.kinematics import ScaraModel  # noqa: E402
from y5_find_pose import Reader  # noqa: E402

ARM_MM = (300.0, 300.0)
Z_MIN_RAW = -2000  # шкала Z до -200 мм (рука VRC уходит ниже умолчания -150)
POLL_MS = 15
TITLE = "Virtual Robot — вид сверху (только чтение)"


def read_joints(reader):
    """(J1°, J2°, Z мм, J4°) из регистров VRC."""
    words = reader.read(0x0168, 8)
    if words is None:
        raise OSError("регистры суставов не читаются")
    return tuple(v / 1000 for v in struct.unpack("<4i", struct.pack("<8H", *words)))


def make_snapshot(model, joints, moving, t):
    """Снимок по схеме ``sim.robot.state``, которую понимает ``LineRobotState``."""
    x, y, z, rz = model.fk(joints)
    tlm = [0] * 32
    base = REG["TLM_PROTO_VER"]
    for name, value in (("TLM_X", x), ("TLM_Y", y), ("TLM_Z", z), ("TLM_RZ", rz)):
        tlm[REG[name] - base] = round(value * 10) & 0xFFFF
    tlm[REG["TLM_MOVING"] - base] = int(moving)
    tlm[REG["TLM_HAND"] - base] = 0 if joints[1] >= 0 else 1
    pmir = [0] * 128
    for pid, meta in PARAMS.items():
        if pid < len(pmir):
            pmir[pid] = int(meta["default"]) & 0xFFFF
    pmir[PARAM_ID["P_WS_Z_MIN"]] = Z_MIN_RAW & 0xFFFF
    return {
        "pose": [x, y, z, rz],
        "moving": moving,
        "hand": 0 if joints[1] >= 0 else 1,
        "joints": list(joints),
        "target": None,
        "model": "ScaraModel",
        "regs": {"res": [0] * 12, "tlm": tlm, "pmir": pmir},
        "t": t,
    }


class VrcFeed:
    """Опрос VRC по таймеру окна; при обрыве переподключается раз в секунду."""

    def __init__(self, port, window):
        self.port = port
        self.window = window
        self.source = LineRobotState()
        self.source.model = ScaraModel(l1=ARM_MM[0], l2=ARM_MM[1])
        self.reader = None
        self.retry_at = 0.0
        self.joints = None
        self.changed_at = 0.0
        self.reads = 0

    def tick(self):
        now = time.monotonic()
        try:
            if self.reader is None:
                if now < self.retry_at:
                    return
                self.reader = Reader(self.port)
                self.reader.sock.settimeout(0.3)
                self.window.setWindowTitle(TITLE)
            joints = read_joints(self.reader)
        except OSError as exc:
            self.reader = None
            self.retry_at = now + 1.0
            self.window.setWindowTitle(f"{TITLE} — нет связи с VRC: {exc}")
            return
        self.reads += 1
        if joints != self.joints:
            self.joints, self.changed_at = joints, now
        self.source.update(make_snapshot(self.source.model, joints, now - self.changed_at < 0.2, now))


def main(argv=None):
    parser = argparse.ArgumentParser(description="y6: рука VRC в окне симулятора")
    parser.add_argument("--port", type=int, default=504)
    parser.add_argument("--quit-after", type=float, help="закрыть окно через столько секунд")
    parser.add_argument("--shot", type=Path, help="перед выходом сохранить снимок окна (с --quit-after)")
    args = parser.parse_args(argv)

    app = QApplication(sys.argv[:1])
    # виды читают источник уже при создании: сначала источник, потом окно
    feed = VrcFeed(args.port, None)
    window = build_window(feed.source, writable=False)
    feed.window = window
    window.setWindowTitle(TITLE)

    timer = QTimer(window)
    timer.timeout.connect(feed.tick)
    timer.start(POLL_MS)
    window.show()

    if args.quit_after is not None:

        def _finish():
            if args.shot:
                window.grab().save(str(args.shot))
            print(f"чтений {feed.reads}; суставы {feed.joints}", flush=True)
            if feed.joints:
                x, y, z, rz = feed.source.model.fk(feed.joints)
                print(f"поза X={x:.3f} Y={y:.3f} Z={z:.3f} RZ={rz:.3f}", flush=True)
            app.quit()

        QTimer.singleShot(round(args.quit_after * 1000), _finish)

    return app.exec()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
