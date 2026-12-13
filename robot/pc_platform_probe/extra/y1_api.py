"""y1: подключается ли официальный C# API Delta к Virtual Robot и отдаёт ли позу.

Только чтение: ни движения, ни записи, ни управления серво и проектом. Адрес — только 127.0.0.1.

Запуск (первый аргумент — папка bin из распакованного API/DROE_API_CS.zip):
    uv run --no-project --python 3.12 --with pythonnet python -I y1_api.py <bin> [--list]
"""

import os
import sys
import time

HOST = "127.0.0.1"
READS = 50  # сколько раз читать позу, чтобы оценить частоту

bin_dir = os.path.abspath(sys.argv[1])
os.add_dll_directory(bin_dir)
sys.path.append(bin_dir)

import clr  # noqa: E402  (pythonnet: импорт после настройки путей)

clr.AddReference("RABD.Lib")
clr.AddReference("RABD.DROE.SystemDefine")

from RABD.DROE.SystemDefine import eAxisName, eRobotType  # noqa: E402
from RABD.Lib import Robot  # noqa: E402

PC_PORT = 11000  # порт ПК из примера мануала


def say(text: str) -> None:
    print(text, flush=True)


def call(name, fn):
    """Вызов API с печатью результата или ошибки."""
    t0 = time.perf_counter()
    try:
        result = fn()
    except Exception as exc:  # ошибки .NET приходят разными типами, нужны все
        say(f"{name}: ОШИБКА {type(exc).__name__}: {exc}")
        return None
    say(f"{name} = {result!r}  ({(time.perf_counter() - t0) * 1000:.0f} мс)")
    return result


robot = Robot()
if "--list" in sys.argv:
    for method in robot.GetType().GetMethods():
        if method.Name in ("ConnectRobot", "GetPos", "IsConnected", "DisConnectRobot"):
            say(str(method))
    sys.exit(0)

call("APIVersion", robot.APIVersion)
# API ходит только на порт 502, а VRC слушает 504: сначала запустить y1_forward.py.
# На VRC из DRAStudio подключение не проходит: API ждёт ненулевые 0x032C и 0x032E, там нули.
# По коду библиотеки успешное подключение пишет регистры контроллера (на VRC до записи не дошло).
# ConnectRobot(True) здесь не вызывать: он закрывает и заново запускает Lua_Server.exe.
connected = call(
    f"ConnectRobot({HOST}, {HOST}, {PC_PORT}, Scara)",
    lambda: robot.ConnectRobot(HOST, HOST, PC_PORT, eRobotType.Scara),
)
if not connected:
    os._exit(1)
try:
    call("IsConnected", robot.IsConnected)
    call("GetFirmwareVersion", robot.GetFirmwareVersion)
    axes = ("X", "Y", "Z", "RZ", "J1", "J2")
    poses = []
    t0 = time.perf_counter()
    for _ in range(READS):
        pos = robot.GetPos()
        if pos is None:
            break
        poses.append(tuple(float(pos[getattr(eAxisName, a)]) for a in axes))
    spent = time.perf_counter() - t0
    if poses:
        say("поза: " + ", ".join(f"{a}={v:.3f}" for a, v in zip(axes, poses[-1])))
        say(f"чтений {len(poses)} за {spent:.2f} с = {len(poses) / spent:.0f} в секунду")
    else:
        say("поза: GetPos ничего не вернул")
finally:
    if connected:
        call("DisConnectRobot", robot.DisConnectRobot)
# фоновые потоки библиотеки не должны держать процесс
os._exit(0)
