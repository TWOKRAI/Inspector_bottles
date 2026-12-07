"""Живая проверка: прерывает ли MotionStop доезд уже вернувшегося MovL. ДВИГАЕТ РОБОТА (X +45 мм, 30 %).

Запуск: python live_tail_stop_check.py HOST PORT UNIT . Перед запуском: новый probe.lua, зона свободна.
Серво скрипт включает сам после yes и выключает, только если дошёл до конца.
"""

import sys
import time

sys.path.insert(0, "d:/PROJECT_INNOTECH/Inspector_vision/Inspector_bottles/robot/pc_platform_probe")
import pc_probe as pp  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if len(sys.argv) != 4 or sys.argv[1] != "127.0.0.1":
    raise SystemExit("отказ: только локальный симулятор. Запуск: live_tail_stop_check.py 127.0.0.1 PORT UNIT")


def wait_moving(p, value, seq):
    deadline = time.monotonic() + 20
    while p.live()["moving"] != value:
        if p.poll(seq) is not None or time.monotonic() > deadline:
            return False
    return True


def moves(p):
    anchor = p.run(29, text=True)
    if not anchor.ok:
        raise SystemExit(f"отказ пробы: {anchor.text}")
    for stop in (False, True) * 3:
        start = p.live_fresh()
        seq = p.send(30, [450, 0, 0, 30])
        seen = wait_moving(p, 1, seq) and wait_moving(p, 0, seq)
        if stop and seen:
            p.write(pp.CTRL, p.read(pp.CTRL)[0] + 1)
        res = p.wait(seq, 30)
        if res.status != 1:
            raise SystemExit(f"отказ пробы: {p.fetch_text()}")
        v = [pp.s16(x) for x in res.vals]
        print(
            f"stop={int(stop)} успел={int(bool(seen))} stop_seen={v[1]} X0.1: возврат MovL={v[2]}"
            f" после успокоения={v[7]} цель={start['x'] + 450} calm={v[11]}"
        )
        pp.go_back(p, start)


def main():
    p = pp.Probe(sys.argv[1], int(sys.argv[2]), int(sys.argv[3]))
    p.connect()
    servo_left_on = False
    try:
        p.wait_alive()
        info = p.run(1, text=True)
        if "probe_rev=6" not in (info.text or ""):
            raise SystemExit(
                "в симуляторе старая probe.lua (нет probe_rev=6): загрузи новую и запусти. Движения не было."
            )
        at = p.live_fresh()
        if not at["pose_ok"]:
            raise SystemExit("отказ: поза не читается. Движения не было.")
        x, y, z, rz = (at[k] / 10 for k in ("x", "y", "z", "rz"))
        print(f"поза: X {x} Y {y} Z {z} RZ {rz}; цель X {x + 45} (Y, Z, RZ те же)")
        # То же правило досягаемости, что в тесте 36 пробы: с запасом 50 мм рука не дальше 590 мм.
        if (abs(x) + 50) ** 2 + (abs(y) + 50) ** 2 > 590**2:
            raise SystemExit(
                "отказ: цель выходит за правило пробы (|X|+50)^2 + (|Y|+50)^2 <= 590^2:"
                " отведи руку (pc_probe.py back). Движения не было."
            )
        print("СЦЕНАРИЙ ДВИГАЕТ РОБОТА: шесть ходов X +45 мм при 30 % и возвраты. Зона свободна?")
        if input("Напиши yes: ").strip().lower() != "yes":
            raise SystemExit("отменено оператором")
        p.write(pp.CTRL + 7, 0)  # 0x1457: «быстрый стоп» от прошлого прогона не нужен
        servo_left_on = True  # с этого места любой выход, кроме удачного servo off, об этом говорит
        servo = p.run(20, [1], text=True)  # после yes: без флага серво проба не двигает
        if not servo.ok:
            raise SystemExit(f"отказ пробы: {servo.text}")
        moves(p)
        if p.run(20, [0]).ok:
            servo_left_on = False
            print("серво выключено")
    finally:
        if servo_left_on:
            print("СЕРВО ОСТАЛОСЬ ВКЛЮЧЁННЫМ: проверь робота и выключи сам (pc_probe.py servo off)")
        p.close()


main()
