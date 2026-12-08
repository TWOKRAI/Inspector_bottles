# Только чтение (FC1/2/3/4) с Virtual Robot на 127.0.0.1: что вообще отвечает.
import json
import socket
import struct
import sys

HOST = "127.0.0.1"
BITS = (1, 2)


class Link:
    def __init__(self, port):
        self.port, self.s, self.tid = port, None, 0
        self.open()

    def open(self):
        self.s = socket.create_connection((HOST, self.port), timeout=2)

    def recv(self, n):
        b = b""
        while len(b) < n:
            part = self.s.recv(n - len(b))
            if not part:
                raise OSError("closed")
            b += part
        return b

    def read(self, unit, fc, addr, count):
        assert fc in (1, 2, 3, 4)  # записи здесь нет
        self.tid = (self.tid + 1) & 0xFFFF
        try:
            self.s.sendall(struct.pack(">HHHBBHH", self.tid, 0, 6, unit, fc, addr, count))
            _, _, length, _ = struct.unpack(">HHHB", self.recv(7))
            pdu = self.recv(length - 1)
        except OSError as e:
            self.s.close()
            self.open()
            return None, "нет ответа: " + type(e).__name__
        if pdu[0] & 0x80:
            return None, "исключение %d" % pdu[1]
        data = pdu[2:]
        if fc in BITS:
            return [(data[i // 8] >> (i % 8)) & 1 for i in range(count)], None
        return list(struct.unpack(">%dH" % (len(data) // 2), data)), None


for port in (502, 504):
    try:
        link = Link(port)
    except OSError as e:
        print("порт %d: не открывается (%s)" % (port, type(e).__name__))
        continue
    print("порт %d: открыт" % port)
    alive = []
    for unit in (0, 1, 2, 3, 255):
        line = []
        for fc in (1, 2, 3, 4):
            v, err = link.read(unit, fc, 0, 8)
            line.append("FC%d=%s" % (fc, err or v))
            if err is None:
                alive.append((unit, fc))
        print("  unit %d: %s" % (unit, " | ".join(line)))
    if port != 504:
        continue
    out = {}
    for unit, fc in alive:
        if unit != 2:
            same = link.read(unit, fc, 0, 64)[0] == link.read(2, fc, 0, 64)[0]
            print("  unit %d FC%d первые 64 как у unit 2: %s" % (unit, fc, same))
            continue
        step, ok, bad, nz = 64, 0, {}, {}
        for a in range(0, 0x10000, step):
            v, err = link.read(unit, fc, a, step)
            if err:
                bad[err] = bad.get(err, 0) + 1
                continue
            ok += 1
            nz.update({a + i: x for i, x in enumerate(v) if x})
        out[fc] = nz
        top = max(nz) if nz else None
        print(
            "  unit 2 FC%d: блоков прочитано %d из 1024, отказы %s, ненулевых %d, старший ненулевой %s"
            % (fc, ok, bad, len(nz), None if top is None else "0x%04X" % top)
        )
        if len(nz) <= 60:
            print("    " + " ".join("%04X=%d" % kv for kv in sorted(nz.items())))
        else:
            hi = [kv for kv in sorted(nz.items()) if kv[0] > 0x1FFF]
            print("    выше 0x1FFF ненулевых %d: %s" % (len(hi), " ".join("%04X=%d" % kv for kv in hi[:40])))
    with open(sys.argv[1], "w", encoding="utf-8") as f:
        json.dump(out, f)
