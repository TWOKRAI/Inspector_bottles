"""Исполняемая модель предохранителя уборки (задача 1.5f, эскалация стадии 0).

Два набора правил на одной таблице случаев:
  cur — текст поправок 73 + 74 (П1, П2, П5, П4, clock_accept_until, шаг схемы по ts строки с наибольшим pos);
  new — предложение: «часы возраста хранилища» + контрольные точки (возраст, pos); удаление по pos.

Мир: истинное время T; стенные часы wall = T + off; монотонные mono = T - boot_T - paused (общие на ПК,
сбрасываются перезагрузкой). Писатель пишет 1 запись в час, каждый живой процесс убирает раз в час.
Метрики: written; deleted; bad — удалено раньше срока по истинному возрасту (должно было жить);
should — к концу старше срока + 26 ч; missed — из should не удалено (живёт дольше срока).
Модель не моделирует SQL, гонки потоков, потолок cap_rows, хранилище в памяти.
"""

from __future__ import annotations

import subprocess  # nosec B404 — проба: дочерний Python читает monotonic, ввода нет
import sys
import time

DAY, HOUR, MIN = 86400.0, 3600.0, 60.0
EPOCH0 = 1_795_000_000.0  # ноябрь 2026
Y2000 = 946_684_800.0
SLACK = 26 * HOUR
GAP_MAX, SKEW_MAX = 60 * DAY, HOUR
DENSE = 7 * DAY  # new: окно, где точки не прореживаются


class Storage:
    def __init__(self, name: str, policy: dict) -> None:
        self.name = name
        self.rows: list[dict] = []
        self.pos = 0
        self.policy = policy  # {"rev": str, "journals": {имя: срок}}
        self.sweep_clock: float | None = None  # cur
        self.cks: list[list] = []  # new: [a, pos, wall, mono]

    def insert(self, journal: str, ts: float, t_true: float, world: "World") -> None:
        self.pos += 1
        row = {"pos": self.pos, "ts": ts, "t": t_true, "journal": journal, "id": (self.name, self.pos)}
        self.rows.append(row)
        world.all_rows.append(row)

    def schema_step(self, rules: str) -> None:
        if not self.rows:
            return
        if rules == "cur" and self.sweep_clock is None:
            top = max(self.rows, key=lambda r: r["pos"])
            if top["ts"] > 0:
                self.sweep_clock = top["ts"]
        if rules == "new" and not self.cks:  # посев: бегущий максимум ts по pos, точка на сутки
            run, buckets = -1e300, {}
            for row in sorted(self.rows, key=lambda r: r["pos"]):
                run = max(run, row["ts"])
                buckets[int(run // DAY)] = [run, row["pos"], run, None]
            self.cks = sorted(buckets.values())

    def delete(self, cond, world: "World") -> int:
        keep, gone = [], 0
        for row in self.rows:
            if cond(row):
                world.deleted.append((world.T, row))
                gone += 1
            else:
                keep.append(row)
        self.rows = keep
        return gone


class World:
    def __init__(self, rules: str, p4: bool = False) -> None:
        self.rules, self.p4 = rules, p4
        self.T, self.off, self.boot_T, self.paused = EPOCH0, 0.0, EPOCH0 - 10 * DAY, 0.0
        self.storages: dict[str, Storage] = {}
        self.procs: list = []
        self.deleted: list[tuple[float, dict]] = []
        self.all_rows: list[dict] = []
        self.notes: list[str] = []

    def wall(self) -> float:
        return self.T + self.off

    def mono(self) -> float:
        return self.T - self.boot_T - self.paused

    # -- события ---------------------------------------------------------
    def start(
        self,
        journals: dict,
        *,
        writes: bool = True,
        rev: str = "R",
        own: dict | None = None,
        via_plugin: bool = False,
        accept_until: float | None = None,
    ):
        for name in set(journals.values()):
            self.storages[name].schema_step(self.rules)
        cls = CurProc if self.rules == "cur" else NewProc
        proc = cls(self, journals, writes, rev, own or {}, via_plugin, accept_until)
        self.procs.append(proc)
        return proc

    def stop_all(self) -> None:
        self.procs = []

    def reboot(self) -> None:
        self.procs, self.boot_T, self.paused = [], self.T, 0.0

    def idle(self, dt: float, *, sleep_mono_stops: bool = False) -> None:
        self.T += dt
        if sleep_mono_stops:
            self.paused += dt

    def run(self, dur: float, tick: float = HOUR) -> None:
        end = self.T + dur
        while self.T + tick <= end + 1e-6:
            self.T += tick
            for p in self.procs:
                p.write_tick()
            for p in self.procs:
                p.sweep()


def effective(policy: dict, journal: str, build_rev: str, own: dict) -> float | None:
    """П3 (одна и та же в обоих наборах): чужая ревизия → больший из (политика, свой паспорт); None сильнее."""
    pol = policy["journals"].get(journal)
    if policy["rev"] and policy["rev"] == build_rev:
        return pol
    mine = own.get(journal, pol)
    if pol is None or mine is None:
        return None
    return max(pol, mine)


class _Proc:
    def __init__(self, world, journals, writes, rev, own, via_plugin, accept_until) -> None:
        self.w, self.journals, self.writes, self.rev = world, journals, writes, rev
        self.own, self.via_plugin, self.accept_until = own, via_plugin, accept_until

    def stamp(self, writer_ts: float | None) -> float:
        return self.w.wall() if writer_ts is None else writer_ts

    def write_tick(self) -> None:
        if not self.writes:
            return
        for journal, sname in self.journals.items():
            writer_ts = self.w.wall() if self.via_plugin else None  # plugins/base.py:410 ставит ts всегда
            self.w.storages[sname].insert(journal, self.stamp(writer_ts), self.w.T, self.w)

    def storages(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for journal, sname in self.journals.items():
            out.setdefault(sname, []).append(journal)
        return out


class CurProc(_Proc):
    """Поправки 73 + 74 буквально; база П1 переустанавливается тактом, где П1 не отказал."""

    def __init__(self, *args) -> None:
        super().__init__(*args)
        self.wall0, self.mono0 = self.w.wall(), self.w.mono()
        clocks = [self.w.storages[s].sweep_clock for s in set(self.journals.values())]
        clocks = [c for c in clocks if c is not None]
        self.c0 = max(clocks) if clocks else None
        self.accepted_once = False

    def stamp(self, writer_ts: float | None) -> float:
        now_w = self.w.wall()
        if self.c0 is not None and now_w < self.c0 - SKEW_MAX:
            now_w = self.c0  # П5
        if writer_ts is None:
            return now_w
        if self.w.p4 and not (now_w - 7 * DAY <= writer_ts <= now_w + 300):
            return now_w  # П4, окно от now_w (74)
        return writer_ts

    def sweep(self) -> None:
        moment, m = self.w.wall(), self.w.mono()
        p1 = (moment - self.wall0) - (m - self.mono0) > SKEW_MAX
        for sname, journals in self.storages().items():
            st = self.w.storages[sname]
            c, p2 = st.sweep_clock, None
            if c is not None:
                if moment - c > GAP_MAX:
                    p2 = "clock_gap"
                elif c - moment > SKEW_MAX:
                    p2 = "clock_behind"
            override = p2 is not None and self.accept_until is not None and moment <= self.accept_until
            refused = p1 or (p2 is not None and not override)
            if not refused:
                for j in journals:
                    r = effective(st.policy, j, self.rev, self.own)
                    if r is not None:
                        st.delete(lambda row, j=j, cut=moment - r: row["journal"] == j and row["ts"] < cut, self.w)
                st.sweep_clock = moment if override else max(c if c is not None else -1e300, moment)
            elif p1 and self.accepted_once and c is not None:
                st.sweep_clock = max(c, self.wall0 + (m - self.mono0))
        if not p1:
            self.wall0, self.mono0, self.accepted_once = moment, m, True


def age_step(state: list | None, w: float, m: float) -> tuple[float, float]:
    """new: (a_now, неучтённое). Одна формула для всех случаев."""
    if state is None:
        return w, 0.0
    a, wall, mono = state[0], state[2], state[3]
    e_w = w - wall
    x = e_w if (mono is None or m < mono) else min(m - mono, e_w)  # перезагрузка: только стенные
    delta = x if 0.0 <= x <= GAP_MAX else 0.0
    return a + delta, e_w - delta


class NewProc(_Proc):
    def sweep(self) -> None:
        w, m = self.w.wall(), self.w.mono()
        for sname, journals in self.storages().items():
            st = self.w.storages[sname]
            state = max(st.cks) if st.cks else None
            a_now, uncounted = age_step(state, w, m)
            if abs(uncounted) > SKEW_MAX:
                self.w.notes.append(f"{sname}: не засчитано {uncounted / DAY:+.1f} сут")
            for j in journals:
                r = effective(st.policy, j, self.rev, self.own)
                if r is None:
                    continue
                usable = [ck[1] for ck in st.cks if ck[0] <= a_now - r]
                if usable:
                    upto = max(usable)
                    st.delete(lambda row, j=j, upto=upto: row["journal"] == j and row["pos"] <= upto, self.w)
            # продвижение: MAX, точка с текущим счётчиком pos, прореживание старше DENSE до одной в сутки
            top = state[0] if state else -1e300
            if a_now > top:
                st.cks.append([a_now, st.pos, w, m])
            else:
                state[1], state[2], state[3] = st.pos, w, m
            edge = max(a_now, top) - DENSE
            old = {}
            for ck in st.cks:
                if ck[0] < edge:
                    key = int(ck[0] // DAY)
                    if key not in old or ck[0] > old[key][0]:
                        old[key] = ck
            st.cks = sorted([ck for ck in st.cks if ck[0] >= edge] + list(old.values()))


# -- случаи ----------------------------------------------------------------


def fresh(rules: str, retention: float = 30 * DAY, p4: bool = False, names=("main",)) -> World:
    w = World(rules, p4)
    for name in names:
        w.storages[name] = Storage(name, {"rev": "R", "journals": {"verdict": retention}})
    return w


def warm(w: World, days: float = 40, **kw):
    p = w.start({"verdict": "main"}, **kw)
    w.run(days * DAY)
    return p


def s_jump_running(rules, size, restart):
    w = fresh(rules)
    warm(w)
    w.off += size
    w.run(1 * DAY)
    if restart:
        w.stop_all()
        w.start({"verdict": "main"})
    w.run(5 * DAY)
    return w


def s_jump_across(rules, size, reboot):
    w = fresh(rules)
    warm(w)
    w.stop_all()
    w.idle(10 * MIN)
    if reboot:
        w.reboot()
    w.off += size
    w.start({"verdict": "main"})
    w.run(5 * DAY)
    return w


def s_behind_boot_ntp(rules):
    """E: перезагрузка, часы 2000 года, NTP через 3 мин; 61 сут работы; перезапуск процесса."""
    w = fresh(rules)
    warm(w)
    w.reboot()
    w.idle(5 * MIN)
    w.off = Y2000 - w.T
    w.start({"verdict": "main"})
    w.idle(3 * MIN)
    w.off = 0.0
    w.run(61 * DAY)
    w.stop_all()
    w.start({"verdict": "main"})
    w.run(3 * DAY)
    return w


def s_back_running(rules):
    """B: сборка в день 0, день 90 часы назад на 60 сут, через 8 ч исправлены."""
    w = fresh(rules)
    warm(w, days=90)
    w.off -= 60 * DAY
    w.run(8 * HOUR)
    w.off = 0.0
    w.run(2 * DAY)
    w.stop_all()  # cur: база П1 сброшена в период «позади» → П1 отказывает до перезапуска; перезапуск снимает
    w.start({"verdict": "main"})
    w.run(1 * DAY)
    return w


def s_shutdown(rules, days):
    w = fresh(rules)
    warm(w)
    w.stop_all()
    w.idle(days * DAY)
    w.reboot()
    w.start({"verdict": "main"})
    w.run(3 * DAY)
    return w


def s_two_storages(rules):
    """F: main с историей; часы +400 сут при остановленных процессах (та же загрузка); процесс X
    с main и новым пустым hot; затем шаг часов +2 ч; затем новый процесс Y."""
    w = fresh(rules, names=("main", "hot"))
    warm(w)
    w.stop_all()
    w.idle(10 * MIN)
    w.off += 400 * DAY
    both = {"verdict": "main", "probe": "hot"}
    w.storages["hot"].policy["journals"]["probe"] = 30 * DAY
    w.start(both)
    w.run(2 * HOUR)
    w.off += 2 * HOUR
    w.run(2 * HOUR)
    w.start(both, writes=False)
    w.run(2 * HOUR)
    return w


def s_forgotten_key(rules):
    """C: ключ clock_accept_until остался от старого случая; батарейка; перезапуск; часы исправлены;
    оператор снова ставит ключ (единственный способ 74 снять clock_gap)."""
    w = fresh(rules)
    warm(w, days=60)
    key = EPOCH0 + 45 * DAY  # забытый
    w.reboot()
    w.idle(10 * HOUR)
    w.off = Y2000 - w.T
    w.start({"verdict": "main"}, accept_until=key)
    w.run(1 * DAY)
    w.stop_all()
    w.start({"verdict": "main"}, accept_until=key)
    w.run(9 * DAY)
    w.off = 0.0
    w.run(1 * HOUR)
    w.stop_all()
    w.start({"verdict": "main"}, accept_until=w.wall() + DAY)
    w.run(2 * DAY)
    return w


def s_writer_ts(rules, p4):
    """A: батарейка при загрузке, писатель — плагин (ts = time.time()); 5 сут; часы исправлены; перезапуск."""
    w = fresh(rules, p4=p4)
    warm(w, via_plugin=True)
    w.reboot()
    w.idle(8 * HOUR)
    w.off = Y2000 - w.T
    w.start({"verdict": "main"}, via_plugin=True)
    w.run(5 * DAY)
    w.off = 0.0
    w.run(1 * DAY)
    w.stop_all()
    w.start({"verdict": "main"}, via_plugin=True)
    w.run(35 * DAY)
    return w


def s_shortening(rules):
    w = fresh(rules, retention=365 * DAY)
    warm(w, days=60)
    w.storages["main"].policy = {"rev": "R2", "journals": {"verdict": 30 * DAY}}
    w.stop_all()
    w.start({"verdict": "main"}, rev="R2")
    w.run(1 * DAY)
    return w


def s_sleep(rules, mono_stops):
    w = fresh(rules)
    warm(w)
    w.idle(3 * DAY, sleep_mono_stops=mono_stops)
    w.run(40 * DAY)
    return w


def s_isolated_battery(rules):
    """Изолированный ПК без NTP, батарейка мертва: каждая загрузка — 2000-01-01; 16 ч работы, 8 ч выкл."""
    w = fresh(rules)
    warm(w)
    for _ in range(60):
        w.stop_all()
        w.idle(8 * HOUR)
        w.reboot()
        w.off = Y2000 - w.T
        w.start({"verdict": "main"})
        w.run(16 * HOUR)
    return w


def metrics(w: World, r_true) -> tuple[int, int, int, int, int]:
    gone = {row["id"] for _, row in w.deleted}
    bad = sum(1 for t_del, row in w.deleted if t_del - row["t"] < r_true(row["journal"], t_del) - 1.0)
    should = [row for row in w.all_rows if w.T - row["t"] >= r_true(row["journal"], w.T) + SLACK]
    missed = sum(1 for row in should if row["id"] not in gone)
    return len(w.all_rows), len(w.deleted), bad, len(should), missed


def r30(_j, _t):
    return 30 * DAY


SCENARIOS = [
    ("1a скачок +20 сут на ходу", lambda r: s_jump_running(r, 20 * DAY, False), r30),
    ("1b скачок +20 сут на ходу, перезапуск через 1 сут", lambda r: s_jump_running(r, 20 * DAY, True), r30),
    ("1c скачок +400 сут на ходу, перезапуск", lambda r: s_jump_running(r, 400 * DAY, True), r30),
    ("2a скачок +20 сут через перезапуск процесса", lambda r: s_jump_across(r, 20 * DAY, False), r30),
    ("2b скачок +20 сут через перезагрузку ПК", lambda r: s_jump_across(r, 20 * DAY, True), r30),
    ("3  часы 2000 при загрузке, NTP через 3 мин (E)", s_behind_boot_ntp, r30),
    ("4  часы назад на 60 сут на ходу, 8 ч (B)", s_back_running, r30),
    ("5a честный простой 21 сут", lambda r: s_shutdown(r, 21), r30),
    ("5b честный простой 61 сут", lambda r: s_shutdown(r, 61), r30),
    ("6  два хранилища, одно в отказе (F)", s_two_storages, r30),
    ("7  забытый ключ оператора (C)", s_forgotten_key, r30),
    ("8a ts писателя при часах позади, П4 выкл (A)", lambda r: s_writer_ts(r, False), r30),
    ("8b ts писателя при часах позади, П4 вкл (A)", lambda r: s_writer_ts(r, True), r30),
    (
        "9  намеренное укорочение 1 год -> 30 сут",
        s_shortening,
        lambda j, t: 30 * DAY if t > EPOCH0 + 60 * DAY else 365 * DAY,
    ),
    ("10a сон 3 сут, монотонные стоят [допущение]", lambda r: s_sleep(r, True), r30),
    ("10b сон 3 сут, монотонные идут [допущение]", lambda r: s_sleep(r, False), r30),
    ("11 изолированный ПК, батарейка, каждая загрузка 2000", s_isolated_battery, r30),
]


def finding_d() -> list[str]:
    """D: три теста test_policy_hazards.py под П3 (ревизия сборки — 12 hex sha256 своего конфига)."""
    out = []
    cases = [
        (
            "214 _set_policy rev='r1'",
            {"rev": "r1", "journals": {"first": HOUR}},
            "hash(_config без срока)",
            {"first": None},
        ),
        (
            "242 _set_policy rev='r1'",
            {"rev": "r1", "journals": {"first": HOUR}},
            "hash(_config без срока)",
            {"first": None},
        ),
        (
            "268 publish_policy(process_config)",
            {"rev": "hash(process_config)", "journals": {"first": HOUR}},
            "hash(_config без срока)",
            {"first": None},
        ),
    ]
    for name, policy, build_rev, own in cases:
        r = effective(policy, "first", build_rev, own)
        out.append(f"  {name}: срок под П3 = {r} -> удалено 0, тест ждёт 1 -> {'КРАСНЫЙ' if r is None else 'зелёный'}")
    return out


def probe_monotonic() -> str:
    """Общие ли монотонные часы у двух процессов (основа «та же загрузка»)."""
    info = time.get_clock_info("monotonic")
    before = time.monotonic()
    child = subprocess.run(  # nosec B603 — sys.executable и постоянная строка
        [sys.executable, "-c", "import time; print(repr(time.monotonic()))"], capture_output=True, text=True, check=True
    ).stdout.strip()
    after = time.monotonic()
    other = float(child)
    shared = before - 1.0 <= other <= after + 1.0
    return (
        f"Python {sys.version.split()[0]}, monotonic={info.implementation}, разрешение {info.resolution}; "
        f"родитель {before:.3f}..{after:.3f}, потомок {other:.3f} -> общие: {shared}"
    )


def check_literals() -> list[str]:
    """Литералы RED 7 и RED 9 design.md по правилам new."""
    out = []
    # RED 9: 200 продвижений с шагом 3600 от age 0 → число точек после прореживания
    st = Storage("x", {"rev": "R", "journals": {}})
    w = World("new")
    w.storages["x"] = st
    proc = NewProc(w, {}, False, "R", {}, False, None)
    for i in range(200):
        a_now = float(i * 3600)
        top = max(st.cks)[0] if st.cks else -1e300
        if a_now > top:
            st.cks.append([a_now, st.pos, 0.0, 0.0])
        edge = a_now - DENSE
        old = {}
        for ck in st.cks:
            if ck[0] < edge and (int(ck[0] // DAY) not in old or ck[0] > old[int(ck[0] // DAY)][0]):
                old[int(ck[0] // DAY)] = ck
        st.cks = sorted([ck for ck in st.cks if ck[0] >= edge] + list(old.values()))
    out.append(f"  RED 9 прореживание: точек {len(st.cks)}")
    # RED 9: посев по ts [864000, 432000, 950400] после нумерации по ts
    seed = Storage("s", {"rev": "R", "journals": {}})
    for ts in sorted([864000.0, 432000.0, 950400.0]):
        seed.pos += 1
        seed.rows.append({"pos": seed.pos, "ts": ts, "t": ts, "journal": "j", "id": ("s", seed.pos)})
    seed.schema_step("new")
    out.append(f"  RED 9 посев: точек {len(seed.cks)}, верх {max(seed.cks)}")
    # RED 7: 60 суток по записи, укорочение до 30 сут
    w = World("new")
    w.T = 1_795_046_400.0
    w.storages["main"] = Storage("main", {"rev": "R", "journals": {"verdict": 365 * DAY}})
    p = w.start({"verdict": "main"})
    for _ in range(60):
        w.storages["main"].insert("verdict", w.wall(), w.T, w)
        p.sweep()
        w.T += DAY
    w.storages["main"].policy = {"rev": "R2", "journals": {"verdict": 30 * DAY}}
    w.stop_all()
    p = w.start({"verdict": "main"}, writes=False, rev="R2")
    w.T += HOUR  # как в RED 7: после цикла (последний шаг +1 сут) ещё +1 ч
    before = len(w.deleted)
    p.sweep()
    out.append(f"  RED 7 укорочение: удалено {len(w.deleted) - before}, осталось {len(w.storages['main'].rows)}")
    del proc
    return out


def main() -> None:
    print("literals:")
    print("\n".join(check_literals()))
    print("probe:", probe_monotonic())
    print()
    head = f"{'случай':55s} | {'cur: wr del BAD should missed':32s} | {'new: wr del BAD should missed':32s}"
    print(head)
    print("-" * len(head))
    for title, make, r_true in SCENARIOS:
        cells = []
        for rules in ("cur", "new"):
            wr, de, bad, sh, mi = metrics(make(rules), r_true)
            cells.append(f"{wr:5d} {de:5d} {bad:5d} {sh:6d} {mi:6d}")
        print(f"{title:55s} | {cells[0]:32s} | {cells[1]:32s}")
    print()
    print("D:")
    print("\n".join(finding_d()))
    w = s_jump_running("new", 20 * DAY, True)
    print("\nnew, строки журнала часов в 1b:", sorted(set(w.notes))[:3])
    print("new, точек в main после 1b:", len(w.storages["main"].cks))


if __name__ == "__main__":
    main()
