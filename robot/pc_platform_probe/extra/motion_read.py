r"""
ПК-сторона проб с ДВИЖЕНИЕМ (x4..x7). Только Virtual Robot на этой машине: 127.0.0.1:504.

Запуск, по шагам (из корня репозитория, в Git Bash):

1. Virtual Robot подключён, J2 не ноль, вокруг позы свободно. Проба сама включает серво
   (``RobotServoOn`` после GO) и в конце не выключает. Состояние серво платформа не отдаёт:
   выключение из DRAStudio или по аварии проба не видит.
2. Вставить файл пробы целиком в ``main.lua`` и нажать Run. Ничего не двигается.
3. Пуск (покажет, что и куда поедет, и спросит ``yes``)::

    PYTHONUTF8=1 bash "$(git rev-parse --path-format=absolute --git-common-dir)/../scripts/machine_gate.sh" \
      light vrc-probe uv run --no-project --with pymodbus==3.15.0 \
      python robot/pc_platform_probe/extra/motion_read.py go x4

4. Результат (повторять, пока состояние не «готово»; если heartbeat стоит при «идёт», команда
   ждёт ещё 10 с и переспрашивает)::

    PYTHONUTF8=1 bash "$(git rev-parse --path-format=absolute --git-common-dir)/../scripts/machine_gate.sh" \
      light vrc-probe uv run --no-project --with pymodbus==3.15.0 \
      python robot/pc_platform_probe/extra/motion_read.py read x4

5. Стоп::

    PYTHONUTF8=1 bash "$(git rev-parse --path-format=absolute --git-common-dir)/../scripts/machine_gate.sh" \
      light vrc-probe uv run --no-project --with pymodbus==3.15.0 \
      python robot/pc_platform_probe/extra/motion_read.py stop

ВАЖНО: команда ``stop`` стартует несколько секунд, а в чужое «тихое» окно гейт её пропустит
(код 75). Быстрый стоп — кнопка Stop в DRAStudio, держи её под рукой.

Порядок проб: x4, x5, x6 и последней x7. Отчёты: ``robot/pc_platform_probe/extra/reports/``.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from extra_read import (
    BASE,
    CHUNK,
    GO,
    HEARTBEAT,
    HOST,
    PORT,
    PROBE_ID,
    SIZE,
    STATE,
    UNIT,
    ModbusLink,
    ReaderError,
)

STEP, IN1, IN2, STOP = 0x1602, 0x1605, 0x1606, 0x1607
STALL_S = 10.0  # heartbeat пишет f1: на долгом ходе (цепочка S6 ~4 с) он стоит и у здоровой программы
# STEP, на которых проба командует ход. x4 STEP 90 не входит: там ход бывает только как запасной.
MOVE_STEPS = {
    4: {41, 42, 51, *range(61, 70)},
    5: {41, 45, 51},
    6: {*range(121, 129), *range(141, 149)},
    7: {41, 45, 70, 80},
}
REPORTS = Path(__file__).resolve().parent / "reports"
NOT_REACHED, NOT_MEASURED = "не дошли", "не измерено"

STATES = {0: "не готова", 1: "ждёт GO", 2: "идёт", 3: "готово", 4: "отказ", 5: "ошибка"}
REASONS = {
    1: "поза или рука не читается",
    2: "поза слишком близко к краю досягаемости",
    3: "точки не объявлены (рука вытянута?)",
    4: "на платформе нет нужной функции",
    5: "скорость не задалась",
    6: "поза на GO отличается от позы на старте программы",
    7: "точка не записалась (сверка ReadPoint)",
    8: "STOP выставлен до GO",
    9: "радиус стартовой позы меньше 100 мм",
    10: "задача-сторож ни разу не тикала до GO",
    11: "AuxTasks перезапустила f1 с начала",
    12: "задача f2 упала с ошибкой",
    13: "сторож не получил тика, пока рука была в пути пробного хода",
    14: "серво не включилось: RobotServoOn нет или вызов бросил ошибку",
}
STOPS = {1: "STOP с ПК", 2: "сторож или оболочка остановили ход", 3: "стоп из-за ошибки задачи f2"}
RETURNS = {
    1: "вернулись в старт",
    2: "возврат не командовали: был стоп",
    3: "возврат не командовали: поза не успокоилась",
    4: "вернуться не вышло",
    5: "возврат не нужен: рука в старте",
    6: "возврат не командовали: ошибка",
}
MOVE_CODES = {1: "замерено", 2: "ошибка вызова", 3: "стоп", 4: "поза не успокоилась", 5: "пропущен"}
ROW_CODES = {
    1: "действительна",
    2: "MovL бросил ошибку",
    3: "поза не успокоилась, строка недействительна",
    4: "стоп, строка недействительна",
    5: "поза не читается",
    6: "смещение не построилось",
}
X6_OFFS = (2, 10, 12.3, 0.35)  # мм, только по X

PLAN = {
    4: (
        "S2: ход по X на +20 мм и назад, 10 %.",
        "S3: 20 ходов старт <-> X+10 мм, 20 %.",
        "S6: 9 цепочек по 50 отрезков PASS, по X до +40 мм и обратно, 20 %.",
        "Y, Z, RZ не меняются. Дальше 40 мм от старта не уедет. Около минуты.",
    ),
    5: (
        "Пробный ход по X на +10 мм и назад, 5 %.",
        "Потом +40 мм и назад, 10 % — только если задача 2 тикает во время хода.",
        "Затем без движения: while и DELAY внутри задачи 2. Около 15 секунд.",
        "STOP с ПК во время хода сработает, только если задача 2 тикает: держи Stop в DRAStudio.",
    ),
    6: (
        "8 прямых ходов только по X: +2, +10, +12.3, +0.35 мм, без PASS и с PASS; после каждого возврат.",
        "Y, Z, RZ не меняются; смещения по Y, Z и RZ этой пробой НЕ мерятся.",
        "10 %. Уход дальше 50 мм останавливает ход. Около 20 секунд.",
    ),
    7: (
        "Сначала пробный ход по X на +10 мм и назад (проверка, что сторож тикает в ходе).",
        "Потом ОДИН MovL в НЕДОСТИЖИМУЮ точку (радиус 700 мм) в текущем направлении, 5 %.",
        "Сторож останавливает ход на уходе 50 мм от старта (плюс торможение).",
        "После сторожа рука остаётся в стороне: возможно, придётся вернуть её вручную (Jog),",
        "иначе следующие пробы откажут с причиной «близко к краю досягаемости».",
        "Запускать ПОСЛЕДНЕЙ, после x4 (он показывает, тикает ли f2 во время хода).",
    ),
}


# =====================  РАЗБОР БЛОКА  =========================================
class Block:
    """Регистры 0x1600..0x16FF; ``None`` — регистр не прочитан (обрыв связи)."""

    def __init__(self, regs: list[int | None]) -> None:
        self.regs = regs

    def u(self, addr: int) -> int | None:
        return self.regs[addr - BASE]

    def s(self, addr: int) -> int | None:
        value = self.u(addr)
        if value is None:
            return None
        return value - 0x10000 if value >= 0x8000 else value

    def i32(self, addr: int) -> int | None:
        lo, hi = self.u(addr), self.u(addr + 1)
        if lo is None or hi is None:
            return None
        value = lo | hi << 16
        return value - 0x100000000 if value >= 0x80000000 else value

    def mm(self, addr: int) -> list[float] | None:
        """Четыре i32 ×0.001 (X, Y, Z, RZ)."""
        values = [self.i32(addr + 2 * k) for k in range(4)]
        return None if None in values else [v / 1000 for v in values]

    def text(self) -> str:
        words = [self.u(0x16E0 + i) or 0 for i in range(32)]
        return b"".join(w.to_bytes(2, "big") for w in words).rstrip(b"\0").decode("utf-8", errors="replace")


Rows = list[tuple[str, str]]


def _cell(value: Any, code: int | None) -> str:
    """Значение показывается только при коде 1 («замерено»). code=None — регистр не прочитан."""
    if code is None:
        return NOT_MEASURED
    if not code:
        return NOT_REACHED
    if code != 1 or value is None:
        return NOT_MEASURED
    return str(value)


def _ms(value: int | None) -> int | None:
    return value if value is not None and value > 0 else None


def _legend(code: int | None, legend: dict[int, str]) -> str:
    if code is None:
        return NOT_MEASURED
    return NOT_REACHED if not code else legend.get(code, f"неизвестный код {code}")


def _median(values: list[int]) -> int:
    return sorted(values)[len(values) // 2]


def _idle(b: Block, rows: Rows, lines: list[str], names: tuple[str, str]) -> None:
    done = b.u(0x1618)
    second, third, ms = b.i32(0x1619), b.i32(0x161B), _ms(b.i32(0x161D))
    code = done if not done or ms else 2
    for name, value in (("idle_task2", second), ("idle_task3", third), ("idle_ms", ms)):
        rows.append((name, _cell(value, code)))
    if code == 1:
        lines.append(f"Простой, за {ms} мс: {names[0]} — {second} тиков, {names[1]} — {third}.")
    else:
        lines.append(f"Простой: {NOT_REACHED if not done else NOT_MEASURED}.")


def _x4(b: Block, rows: Rows, lines: list[str]) -> None:
    _idle(b, rows, lines, ("f2", "f3"))

    code = b.u(0x1620)
    second, third, ms = b.i32(0x1621), b.i32(0x1623), b.i32(0x1625)
    rows.append(("s2_move_code", _legend(code, MOVE_CODES)))
    rows.append(("s2_move_f2_mid", _cell(b.u(0x1628), code)))
    rows += [(n, _cell(v, code)) for n, v in (("s2_move_f2", second), ("s2_move_f3", third), ("s2_move_ms", ms))]
    if code == 1:
        lines.append(f"S2, за {ms} мс MovL: f2 — {second} тиков, f3 — {third}.")
        if b.u(0x1627) == 1:
            why = "(STOP было бы не выполнить)"
            lines.append(f"f2 ни разу не получила тик, пока рука была в пути: S3 и S6 пропущены {why}.")
    else:
        lines.append(f"S2 в ходе: {_legend(code, MOVE_CODES)}.")

    code = b.u(0x1630)
    moves, enter, leave = b.u(0x1631), b.i32(0x1632), b.i32(0x1634)
    cut, saw, longest, crossed = b.u(0x1636), b.u(0x1637), b.i32(0x1638), b.u(0x163A)
    values = (("moves", moves), ("enter", enter), ("exit", leave), ("cut", cut))
    values += (("f1_saw_inside", saw), ("max_ms", longest), ("ended_inside", crossed))
    rows.append(("s3_code", _legend(code, {1: "все ходы", 2: "прервано", 9: "не закончено"})))
    rows += [(f"s3_{n}", _cell(v, code)) for n, v in values]
    if not code:
        lines.append(f"S3: {NOT_REACHED}.")
    elif code != 1:
        lines.append(f"S3: {NOT_MEASURED}, прервано или не закончено (код {code}).")
    elif not enter:
        lines.append(f"S3: {NOT_MEASURED}, f2 ни разу не вошла в длинное тело.")
    elif cut:
        lines.append(f"S3: входов без выхода {cut} из {enter}; f1 застала f2 внутри после {saw} ходов из {moves}.")
    elif not saw and not crossed:
        lines.append(f"S3: {NOT_MEASURED}, конец хода ни разу не пришёлся на вызов f2 (входов {enter}).")
    else:
        lines.append(
            f"S3: входов {enter}, выходов {leave}, обрывов не замечено; конец хода пришёлся на вызов f2 "
            f"{crossed} раз, f1 получила управление посреди вызова {saw} раз."
        )

    chains: dict[int, list[tuple[int, int]]] = {0: [], 30: [], 60: []}
    for i in range(9):
        at = 0x1640 + 8 * i
        code, words = b.u(at), b.u(at + 1)
        t_ret, t_set, ticks, reads = _ms(b.i32(at + 2)), _ms(b.i32(at + 4)), b.u(at + 6), b.u(at + 7)
        rows.append((f"s6_{i}_code", _legend(code, MOVE_CODES)))
        pairs = (("words", words), ("ms_return", t_ret), ("ms_settled", t_set), ("f2_ticks", ticks), ("reads", reads))
        rows += [(f"s6_{i}_{n}", _cell(v, code)) for n, v in pairs]
        # вариант с чтением, где f2 ничего не прочитала, о чтении не говорит
        if code == 1 and words in chains and t_ret and t_set and (words == 0 or reads):
            chains[words].append((t_ret, t_set))
    for words, got in chains.items():
        if len(got) == 3:
            lines.append(
                f"S6, f2 читает {words} слов: до возврата MovL {_median([g[0] for g in got])} мс, "
                f"до успокоения {_median([g[1] for g in got])} мс (медианы трёх)."
            )
        else:
            lines.append(f"S6, {words} слов: {NOT_MEASURED} (годных повторов {len(got)} из 3).")


def _x5(b: Block, rows: Rows, lines: list[str], grows: bool | None) -> None:
    _idle(b, rows, lines, ("задача 2", "задача 3"))
    for i, name in enumerate(("пробный ход 10 мм", "ход 40 мм")):
        at = 0x1620 + 10 * i
        code = b.u(at)
        second, third, ms, mid = b.i32(at + 1), b.i32(at + 3), b.i32(at + 5), b.u(at + 7)
        rows.append((f"move{i}_code", _legend(code, MOVE_CODES)))
        pairs = (("task2", second), ("task3", third), ("ms", ms), ("task2_mid", mid))
        rows += [(f"move{i}_{n}", _cell(v, code)) for n, v in pairs]
        if code == 1:
            lines.append(
                f"S4, {name}: за {ms} мс MovL задача 2 получила {second} тиков (с рукой в пути — {mid}), "
                f"задача 3 — {third}."
            )
        else:
            lines.append(f"S4, {name}: {_legend(code, MOVE_CODES)}.")
    if b.u(0x1638):
        lines.append("AuxTasks перезапустила f1 с начала посреди прогона: повторных ходов не было.")
    for title, at, extra in (("while 200 мс", 0x1640, True), ("DELAY(0.3)", 0x1650, False)):
        code = b.u(at)
        first, third, ms = b.i32(at + 1), b.i32(at + 3), b.i32(at + 5)
        key = "while" if extra else "delay"
        legend = {1: "замерено", 2: "задача 2 не вызвалась", 9: "вошли и не вышли"}
        rows.append((f"{key}_code", _legend(code, legend)))
        rows += [(f"{key}_{n}", _cell(v, code)) for n, v in (("f1_ticks", first), ("task3", third), ("ms", ms))]
        if code == 1:
            lines.append(f"{title} в задаче 2 длился {ms} мс: f1 получила {first} тиков, задача 3 — {third}.")
        elif code == 9:
            beat = {True: "heartbeat растёт", False: "heartbeat не растёт", None: "heartbeat не проверен"}[grows]
            lines.append(f"{title}: {NOT_MEASURED}, вошли и не вышли ({beat}).")
        else:
            lines.append(f"{title}: {_legend(code, legend)}.")


def _x6(b: Block, rows: Rows, lines: list[str]) -> None:
    lines.append("S5: только ось X. Смещения по Y, Z и RZ: не измерено (не задавались).")
    for i in range(8):
        at = 0x1620 + 20 * i
        code, off = b.u(at), X6_OFFS[i % 4]
        with_pass = "с PASS" if i >= 4 else "без PASS"
        want, got, ms = b.mm(at + 2), b.mm(at + 10), b.i32(at + 18)
        full = None if want is None or got is None else [round(g - w, 3) for g, w in zip(got, want)]
        diff = None if full is None else full[0]
        rows.append((f"row{i}_code", _legend(code, ROW_CODES)))
        along = (None if v is None else v[0] for v in (want, got))
        pairs = (*zip(("commanded", "reached"), along), ("diff", diff), ("ms", ms))
        rows += [(f"row{i}_{n}", _cell(v, code)) for n, v in pairs]
        title = f"S5, X(+{off}) {with_pass}"
        if code != 1 or diff is None:
            lines.append(f"{title}: {NOT_MEASURED if code else NOT_REACHED} ({_legend(code, ROW_CODES)}).")
            continue
        line = f"{title}: пришли минус задано по X, мм: {diff}."
        # старт = задано - смещение: рука на старте при ненулевом смещении — не результат точности
        if abs(got[0] - (want[0] - off)) < 0.05:
            line += " ВНИМАНИЕ: поза равна стартовой — рука не сдвинулась или замер раньше хода."
        if any(abs(v) >= 0.05 for v in full[1:]):  # не командовали, но изменились
            line += f" ВНИМАНИЕ: изменились Y/Z/RZ: {full[1:]}."
        lines.append(line)


def _x7(b: Block, rows: Rows, lines: list[str], grows: bool | None) -> None:
    state, step = b.u(STATE), b.u(0x1602)
    point, outcome, trip, stopped = b.u(0x1618), b.u(0x1619), b.u(0x161A), b.u(0x1609)
    ms, far, ticks, mid = b.i32(0x163A), b.u(0x163C), b.u(0x163D), b.u(0x163E)
    canary, canary_mid = b.u(0x1640), b.u(0x1641)
    outcomes = {1: "вернулся без ошибки", 2: "бросил ошибку"}
    trips = {1: "ушла дальше 50 мм", 2: "поза не читалась"}
    finished = 1 if outcome in outcomes else 0
    # кто прервал ход: при любом нашем прерывании исход MovL не говорит о недостижимой точке
    who = [name for code, name in ((1, "STOP с ПК"), (3, "ошибка задачи f2")) if stopped == code]
    if trip or stopped == 2:
        who.append(f"сторож ({trips.get(trip or 1, trip)})")
    # во время MovL уход видели, если были тики внутри MovL и (рука стояла или тик был на полпути)
    supervised = bool(ticks) and (bool(mid) or not (trip or (far or 0) > 10))

    rows.append(("canary", _legend(canary, {1: "тик на полпути был", 2: "тика на полпути не было"})))
    rows.append(("canary_mid_ticks", _cell(canary_mid, 1 if canary else 0)))
    rows.append(("point_written", _legend(point, {1: "да", 2: "нет, ход не выдавался"})))
    if who and (finished or step == 70):
        rows.append(("movl_outcome", NOT_MEASURED))
    else:
        rows.append(("movl_outcome", outcomes.get(outcome or 0, NOT_REACHED if step != 70 else "не вернулся")))
    rows.append(("movl_ms", _cell(ms, finished)))
    rows.append(("f2_ticks_in_movl", _cell(ticks, finished)))
    rows.append(("f2_mid_ticks_in_movl", _cell(mid, finished)))
    if trip:
        watchdog = trips.get(trip, str(trip))
        if finished and not supervised:
            watchdog += " (уже после возврата MovL)"
    else:
        watchdog = "не срабатывал" if finished and supervised else NOT_MEASURED
    rows.append(("watchdog", watchdog))
    far_mm = None if far is None else far / 10
    rows.append(("max_from_start_mm", _cell(far_mm, 1 if (finished and supervised) or far else 0)))
    rows.append(("pose_before", _cell(b.mm(0x1620), b.u(0x1628))))
    rows.append(("pose_after", _cell(b.mm(0x1630), b.u(0x1638))))

    if canary == 2:
        lines.append(f"S10: {NOT_MEASURED}: сторож не доказан на ходу, ход в недостижимую точку не выдавался.")
        return
    if point == 2:
        lines.append(f"S10: {NOT_MEASURED}, точка не записалась и ход не выдавался: {b.text()}")
        return
    if not point:
        lines.append(f"S10: {NOT_MEASURED if point is None else NOT_REACHED}.")
        return
    beat = {
        True: "heartbeat растёт (f2 жива)",
        False: "heartbeat не растёт (проект стоит)",
        None: "heartbeat не проверен",
    }[grows]
    if not finished and step != 70:
        lines.append(f"S10: {NOT_MEASURED} (состояние {state}, STEP {step}).")
        return
    if who:
        line = f"S10: {NOT_MEASURED}: ход прерван — {', '.join(who)}."
        if outcome == 2:
            line += f" Текст ошибки после прерывания: {b.text()}"
        elif not finished:
            line += f" MovL на момент чтения не вернулся; {beat}."
        lines.append(line)
    elif outcome == 1:
        lines.append("S10: MovL в недостижимую точку вернулся без ошибки Lua.")
    elif outcome == 2:
        lines.append(f"S10: MovL бросил ошибку Lua: {b.text()}")
    else:
        lines.append(f"S10: на момент чтения MovL не вернулся и ошибку не бросил (STEP 70, состояние {state}); {beat}.")
    if not finished:
        return
    if not supervised:
        line = f"Во время MovL уход НЕ контролировался (тиков f2 внутри MovL {ticks}, с рукой в пути {mid})."
        if trip:
            line += f" Сторож сработал уже после возврата MovL, наибольший уход {far_mm} мм."
        lines.append(line)
    elif trip:
        lines.append(f"Сторож остановил ход ({trips.get(trip, trip)}), наибольший уход {far_mm} мм.")
    else:
        lines.append(f"Сторож не срабатывал: тиков f2 внутри MovL {ticks}, наибольший уход {far_mm} мм.")


def analyse(
    probe: int, regs: list[int | None], grows: bool | None = None, *, stalled: bool = False
) -> tuple[Rows, list[str]]:
    """Таблица «поле — значение» и выводы. Чего не наблюдали — так и написано."""
    b = Block(regs)
    probe_id, state, step = b.u(PROBE_ID), b.u(STATE), b.u(0x1602)
    rows: Rows = [(n, NOT_MEASURED if v is None else str(v)) for n, v in (("probe_id", probe_id), ("step", step))]
    if probe_id != probe:
        return rows, [f"{NOT_MEASURED}: в блоке PROBE_ID={probe_id}, а читали как x{probe}. Поля не разбирались."]
    lines = [f"Состояние: {STATES.get(state, NOT_MEASURED)}, STEP {NOT_MEASURED if step is None else step}."]
    rows.append(("state", STATES.get(state, NOT_MEASURED)))
    if stalled and state == 2:  # за STALL_S не изменились ни heartbeat, ни STEP
        lines[0] = (
            f"Программа стоит или в аварии: heartbeat и STEP {step} не менялись {STALL_S:.0f} с "
            "(в регистре состояния ещё «идёт»)."
        )
        if step in MOVE_STEPS.get(probe, ()):
            lines[0] += " Ход этого STEP не вернулся."
    elif grows is False and state == 1:
        lines.append("Heartbeat за секунду не вырос: программа стоит или занята вызовом.")
    reason, stopped, returned = b.u(0x1608), b.u(0x1609), b.u(0x160A)
    if reason:
        lines.append(f"Причина: {REASONS.get(reason, reason)}.")
    if stopped:
        lines.append(f"Стоп: {STOPS.get(stopped, stopped)}.")
    if returned:
        lines.append(f"Возврат: {RETURNS.get(returned, returned)}.")
    rows.append(("reason", REASONS.get(reason, "отказа не было" if state == 3 else NOT_MEASURED)))
    rows.append(("stop", STOPS.get(stopped, "стопа не было" if state == 3 else NOT_MEASURED)))
    rows.append(("return", _legend(returned, RETURNS)))
    start = [b.s(0x160C + k) for k in range(4)]
    known = b.u(0x1610) == 1 and None not in start
    rows.append(("start_pose", str([v / 10 for v in start]) if known else NOT_MEASURED))
    if state in (4, 5) and b.text():
        lines.append(f"Текст ошибки: {b.text()}")
    if probe == 4:
        _x4(b, rows, lines)
    elif probe == 5:
        _x5(b, rows, lines, grows)
    elif probe == 6:
        _x6(b, rows, lines)
    else:
        _x7(b, rows, lines, grows)
    return rows, lines


# =====================  КОМАНДЫ  ==============================================
def save_report(
    probe: int, regs: list[int | None], grows: bool | None, extra: dict[str, Any], *, stalled: bool = False
) -> Path:
    rows, lines = analyse(probe, regs, grows, stalled=stalled)
    if "aborted" in extra:
        lines.insert(0, f"СВЯЗЬ: отчёт неполный. {extra['aborted']}")
    folder = REPORTS / f"{time.strftime('%Y-%m-%d_%H%M%S')}_x{probe}"
    folder.mkdir(parents=True, exist_ok=True)
    data = {"probe": probe, "heartbeat_grows": grows, "stalled_10s": stalled, "summary": lines}
    data |= {"fields": dict(rows), "raw": regs, **extra}
    (folder / "report.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    md = [f"# Проба x{probe} (с движением, VRC)", "", *lines, "", "| поле | значение |", "|---|---|"]
    md += [f"| {name} | {value} |" for name, value in rows]
    (folder / "report.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    return folder


def cmd_read(link: Any, probe: int, *, sleep: Callable[[float], None] = time.sleep) -> Path:
    """Отчёт пишется всегда: ``link=None`` (нет соединения) и обрыв посреди чтения — тоже."""
    regs: list[int | None] = [None] * SIZE
    grows: bool | None = None
    stalled = False
    extra: dict[str, Any] = {}
    if link is None:
        extra["aborted"] = f"нет соединения с {HOST}:{PORT}"
    else:
        try:
            first = link.read(HEARTBEAT, 1)[0]
            sleep(1.0)
            beat = link.read(HEARTBEAT, 1)[0]
            grows = beat != first
            if not grows:  # растущий heartbeat — без лишнего ожидания
                state, step = link.read(STATE, 2)
                if state == 2:
                    sleep(STALL_S)
                    grows = link.read(HEARTBEAT, 1)[0] != beat
                    stalled = not grows and link.read(STEP, 1)[0] == step
            for offset in range(0, SIZE, CHUNK):
                part = link.read(BASE + offset, min(CHUNK, SIZE - offset))
                regs[offset : offset + len(part)] = part
        except (ReaderError, OSError) as exc:
            extra["aborted"] = f"{type(exc).__name__}: {exc}"
    return save_report(probe, regs, grows, extra, stalled=stalled)


def _ready(link: Any, probe: int) -> None:
    probe_id, state = link.read(PROBE_ID, 2)
    if probe_id != probe:
        raise ReaderError(f"в контроллере программа с PROBE_ID={probe_id}, нужна x{probe}. Ничего не записано")
    if state != 1:
        raise ReaderError(f"GO не записан: состояние {state} ({STATES.get(state, '?')}). Перезапусти программу")
    if link.read(STOP, 1)[0] != 0:
        raise ReaderError("GO не записан: уже выставлен STOP. Перезапусти программу")


def cmd_go(
    link: Any,
    probe: int,
    *,
    ask: Callable[[str], str] = input,
    out: Callable[[str], None] = print,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    _ready(link, probe)
    first = link.read(HEARTBEAT, 1)[0]
    sleep(0.5)
    if link.read(HEARTBEAT, 1)[0] == first:
        raise ReaderError("GO не записан: heartbeat не растёт — программа не запущена")
    start = [v - 0x10000 if v >= 0x8000 else v for v in link.read(0x160C, 4)]
    out(f"Проба x{probe}. Только Virtual Robot ({HOST}:{PORT}). Поза на старте программы, X/Y/Z/RZ:")
    out("  " + " / ".join(f"{v / 10:.1f}" for v in start))
    for line in PLAN[probe]:
        out("  " + line)
    out("  Проба сама включит серво (RobotServoOn) и в конце его не выключит.")
    try:
        way = " только по X" if probe == 6 else ""
        answer = ask(f"Наберите yes, чтобы проба включила серво и робот поехал{way}: ")
    except EOFError:
        answer = ""
    if answer.strip() != "yes":
        raise ReaderError("отменено: нужно набрать yes. Ничего не записано")
    _ready(link, probe)  # пока человек думал, всё могло измениться
    link.write(IN1, 0)
    link.write(IN2, 0)
    link.write(GO, 1)  # GO — последним


def cmd_stop(link: Any) -> None:
    link.write(STOP, 1)  # без проверок: стоп не ждёт


# =====================  CLI  ==================================================
def _probe_number(text: str) -> int:
    number = text.lower().removeprefix("x")
    if number not in ("4", "5", "6", "7"):
        raise argparse.ArgumentTypeError("проба: x4, x5, x6 или x7")
    return int(number)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=f"Пробы с движением. Только {HOST}:{PORT}, unit {UNIT}.", allow_abbrev=False
    )
    sub = parser.add_subparsers(dest="cmd", required=True)
    for name, text in (("go", "спросить yes и записать GO"), ("read", "разобрать блок и сохранить отчёт")):
        sub.add_parser(name, help=text).add_argument("probe", type=_probe_number)
    sub.add_parser("stop", help="записать STOP")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    link = None
    try:
        try:
            link = ModbusLink()
        except ReaderError:
            if args.cmd == "read":
                print(f"отчёт: {cmd_read(None, args.probe)}")
            raise
        if args.cmd == "go":
            cmd_go(link, args.probe)
            print(f"GO записан для x{args.probe}. Стоп: motion_read.py stop или кнопка Stop в DRAStudio.")
        elif args.cmd == "stop":
            cmd_stop(link)
            print("STOP записан (0x1607 = 1).")
        else:
            folder = cmd_read(link, args.probe)
            print((folder / "report.md").read_text(encoding="utf-8"))
            print(f"отчёт: {folder}")
    except ReaderError as exc:
        print(f"ОТКАЗ: {exc}", file=sys.stderr)
        return 1
    finally:
        if link is not None:
            link.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
