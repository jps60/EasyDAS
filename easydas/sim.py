"""A pretend monitor, CRT and colorimeter, for tests and for `easydas demo`.

The chassis "DEMO" is made up, with its addresses, texts and procedure. It is written in the format of WinDAS files, and its registers
are called the way people who know WinDAS expect, so that the import can be tested without any file of Sony's.
"""
from __future__ import annotations

import random
import struct
from pathlib import Path

from .colorimeters import Colorimeter, Reading
from .datafiles import TOK_A, TOK_B, TOK_DATA, BusFile
from .patterns import Pattern

START = {"R_DRIVE": 200, "G_DRIVE": 128, "B_DRIVE": 110, "R_BKG": 90, "G_BKG": 128, "B_BKG": 150,
         "CONTRAST": 200, "TILT": 120, "FLAG_A": 5, "FLAG_B": 9, "H_SIZE": 77, "V_SIZE": 300}


# ---------------------------------------------------------------- made-up data files
def build_demo(root: Path) -> Path:
    """Write a complete little WinDAS data folder and return it."""
    E2 = 0x8000
    D = TOK_DATA
    cmds = [("NON", (), (), 0),
            ("sw", (0xF1, 7, 1, 0xF1, TOK_A, 1), (0x50, 3), 0),
            ("reg wr", (0xF1, 7, 1, 1, TOK_A, D | 1), (0x50, 3), 0),
            ("reg rd", (0xF0, 7, 1, 1, TOK_A, 1), (0x50, 4, D | 1), 0),
            ("mode wr", (0xF1, 10, 0x15, 0x61, TOK_B, D | 4), (0x50, 3), 1),
            ("mode rd", (0xF0, 7, 0x15, 0x61, TOK_B, 1), (0x50, 7, D | 4), 1)]
    #        name        argB source, flags, timeout class, max, min
    groups = [("NON", 0, 0, 0, 0, 0), ("SW", 0, 0x80, 6, 255, 0), ("REG", 0, 0xC0, 0, 255, 0),
              ("MODE", 3, 0xC0, 0, 255, 0), ("MODE16", 3, 0xC4, 0, 1023, 0)]
    #        name, write cmd/a/offset, read cmd/a/offset, group, shift, mask
    blocks = [("NON", [("NON", 0, 0, 0, 0, 0, 0, 0, 0, 0), ("Timer", 0, 0, 0, 0, 0, 0, 0, 0, 0)]),
              ("SYS", [(n, 1, i, 0, 0, 0, 0, 1, 0, 0) for i, n in enumerate(
                  ("Service Save", "Color Save", "KEY_ON", "UMT_ON"))]),
              ("REG", [(n, 2, i, 0, 3, i, 0, 2, 0, 0) for i, n in enumerate(
                  ("NONE2", "R_DRIVE", "G_DRIVE", "B_DRIVE", "R_BKG", "G_BKG", "B_BKG", "CONTRAST", "TILT"))]
               + [("FLAG_A", 2, 9, 0, 3, 9, 0, 2, 0, 0x0F), ("FLAG_B", 2, 9, 0, 3, 9, 0, 2, 4, 0x0F)]),
              ("MODE", [("H_SIZE", 4, 0, 0, 5, 0, 0, 3, 0, 0), ("V_SIZE", 4, 0, 2, 5, 0, 2, 4, 0, 0)])]

    def section(tag, recs):
        return b"====" + tag + struct.pack("<I", len(recs)) + b"====" + b"".join(recs)

    def tmpl(t):
        return struct.pack("<16I", *(list(t) + [E2] + [0] * 16)[:16])

    bus = section(b"FOR=", [n.encode().ljust(20, b"\0") + tmpl(s) + tmpl(r) + struct.pack("<I", m)
                            for n, s, r, m in cmds])
    bus += section(b"GRP=", [n.encode().ljust(16, b"\0") + struct.pack("<I4Bii", src, fl, tc, 0, 0, mx, mn)
                             for n, src, fl, tc, mx, mn in groups])
    bus += section(b"R_B=", [bytes([len(r)]) + n.encode().ljust(15, b"\0") for n, r in blocks])
    bus += section(b"REG=", [n.encode().ljust(16, b"\0") + bytes([wc, wa, wo, rc, ra, ro, 0, 0, 0, g, sh, 0])
                             + struct.pack("<II", mask, 0)
                             for _, regs in blocks for n, wc, wa, wo, rc, ra, ro, g, sh, mask in regs])

    chs = bytearray(0x85C)
    chs[0:8] = b"DEMO.std"
    chs[0x668:0x66C] = b"DEMO"
    for off, h in ((0x00, 0x207), (0x14, 0x100), (0x22, 0x101), (0x66, 0x102), (0x68, 0x103)):
        struct.pack_into("<H", chs, 0x12C + off, h)
    struct.pack_into("<2h", chs, 0x614, 0x001, 0)  # enter service: a 1-tick timer
    struct.pack_into("<h", chs, 0x628, 1)

    std = bytearray(0x405C)
    std[:16] = b"====STD========="
    struct.pack_into("<i", std, 16 + 0xA0, 2)
    for i, (name, rows, block, idx) in enumerate((("REG", 0, 2, range(1, 11)), ("MODE", 3, 3, range(2)))):
        o = 16 + 0xA4 + i * 0x21C
        idx = bytes(idx)
        std[o : o + len(name)] = name.encode()
        std[o + 0x14], std[o + 0x15], std[o + 0x1A] = rows, len(idx), block
        std[o + 0x1B : o + 0x1B + len(idx)] = idx
    std[16 + 0x3FEC : 16 + 0x3FF4] = b"DEMO.ec2"

    def names(n, cap):
        return struct.pack("<i", len(n)) + b"".join(x.encode().ljust(16, b"\0") for x in n).ljust(16 * cap, b"\0")

    timing = (b"XGA_85Hz".ljust(16, b"\0") + struct.pack("<3f", 94.5, 68.7, 85.0) + bytes(4)
              + struct.pack("<12h", 1376, 352, 48, 96, 208, 1024, 808, 40, 1, 3, 36, 768)).ljust(0x50, b"\0")
    tag = b"=" * 16
    mdl = (b"====MDL=========" + b"DEMO.chs".ljust(16, b"\0") + struct.pack("<4h", 1, 0, 1, 0)
           + struct.pack("<2i", 0, 0)).ljust(0x40, b"\0")
    mdl += tag + timing + tag + tag + tag + tag + names(["demo_wb", "demo_tilt"], 30) + tag + names([], 5)

    data, prc, msg = root / "data", root / "WinDAS" / "DEMO", root / "WinDAS" / "Msg"
    for p in (data, prc, msg):
        p.mkdir(parents=True, exist_ok=True)
    for name, content in (("DEMO.ec2", bus), ("DEMO.chs", chs), ("DEMO.std", std), ("DEMO.mdl", mdl)):
        (data / name).write_bytes(content)
    (msg / "windas_a.msg").write_bytes(
        b"# demo\r\n$1:White balance.\\nPlace the probe on the screen centre.\r\n"
        b"$2:Adjust for:\\nx=0.283 +/-0.003\\ny=0.298 +/-0.003\\nY=100 +/-2 cd/m^2\r\n"
        b"$3:Adjust for:\\nx=0.283 +/-0.005\\ny=0.298 +/-0.005\\nY=2.0 +/-0.1 cd/m^2\r\n"
        b"$4:Adjust the tilt so that the picture is level.\r\n")

    drives, bkgs = [0x201, 0x202, 0x203], [0x204, 0x205, 0x206]
    (prc / "demo_wb.prc").write_bytes(build_prc("DEMO.chs", "Demo white balance", [
        dict(op=2, name="Start", msgs=[0x4101], buttons=[1, 2]),
        dict(op=9, regs=[0x207], words=[200]),
        dict(op=20, ire=(20, 50), color=3),
        dict(op=1, name="Background", msgs=[0x4103], buttons=[1, 2], adjust=bkgs),
        dict(op=20, ire=(100, 50)),
        dict(op=1, name="Drive", msgs=[0x4102], buttons=[1, 2], adjust=drives),
        dict(op=20, ire=(20, 50)),
        dict(op=1, name="Background again", msgs=[0x4103], buttons=[1, 2], adjust=bkgs),
        dict(op=20, ire=(100, 50)),
        dict(op=1, name="Drive again", msgs=[0x4102], buttons=[1, 2], adjust=drives),
        dict(op=5), dict(op=3)]))
    (prc / "demo_tilt.prc").write_bytes(build_prc("DEMO.chs", "Demo tilt (by eye)", [
        dict(op=1, name="Tilt", pattern=0, msgs=[0x4104], buttons=[1, 2], adjust=[0x208]), dict(op=3)]))
    return root


def build_prc(chs: str, title: str, steps: list[dict]) -> bytes:
    recs = [chs.encode().ljust(12, b"\0") + title.encode().ljust(30, b"\0") + struct.pack("<h", len(steps) + 1)]
    for s in [*steps, dict(op=40)]:
        r = bytearray(b"\xcd" * 0x80)
        r[:20] = s.get("name", "").encode().ljust(20, b"\0")
        r[0x14:0x18] = bytes([s.get("signal", 255), s.get("pattern", 255), s.get("color", 255), 0])
        r[0x19] = op = s["op"]

        def put(off, vals, cap, fill, code="H"):
            vals = (list(vals) + [fill] * cap)[:cap]
            struct.pack_into(f"<{cap}{code}", r, off, *vals)

        if op in (1, 2):
            put(0x1A, s.get("msgs", []), 8, 0xFFFF)
            put(0x2A, s.get("buttons", []), 5, 0, "B")
            put(0x2F, s.get("jumps", []), 5, 0, "B")
            put(0x34, s.get("adjust", []), 8, 0)
        elif op in (7, 8, 9, 15):
            put(0x1A, s["regs"], 25, 0xFFFF)
            if op == 9:
                put(0x4C, s["words"], 25, 0, "h")
            elif op != 15:
                put(0x4C, s["vars"], 25, 0, "B")
        elif op == 12:
            r[0x1A : 0x1A + len(s["expr"]) + 1] = s["expr"].encode() + b"\0"
        elif op in (18, 19):
            put(0x1A, s["regs"], 3, 0xFFFF)
            put(0x20, s["jumps"], 3, 0, "B")
        elif op == 20:
            put(0x1A, s["ire"], 2, 0, "h")
        recs.append(bytes(r))
    return b"".join(r.ljust(0x80, b"\xcd") for r in recs)


# ---------------------------------------------------------------- the monitor's side of the wire
class SimTransport:
    """Answers ECS2 packets from a memory. nak and garble queue up faults for the next replies."""

    timeout = 3.0

    def __init__(self, bus: BusFile, start: dict[str, int] | None = None):
        self.bus, self.mem = bus, {}
        self.sent: list[bytes] = []
        self.faults: list[str] = []  # "nak", "garble" or "drop"
        self._reply = b""
        from .ecs import Monitor

        poke = Monitor(self, bus, allow_writes=True)
        for name, v in (start or {}).items():
            r = bus.by_name(name)
            rows = range(3) if bus.groups[r.group].arg_b_source else [None]
            for row in rows:
                poke.write(r.handle, v, row)
        self.sent.clear()

    def _match(self, pkt: bytes):
        for c in self.bus.commands[1:]:
            a = b = i = 0
            data = b""
            for t in c.send:
                if t & TOK_DATA:
                    n = t & 0xFFF
                    data, i = pkt[i : i + n], i + n
                    continue
                if i >= len(pkt) or (t < 0x100 and pkt[i] != t):
                    break
                if t == TOK_A:
                    a = pkt[i]
                elif t == TOK_B:
                    b = pkt[i]
                i += 1
            else:
                if i == len(pkt) - 1:
                    return c, a, b, data
        return None

    def send(self, pkt: bytes) -> None:
        self.sent.append(pkt)
        fault = self.faults.pop(0) if self.faults else ""
        hit = self._match(pkt)
        if fault == "nak" or hit is None or sum(pkt[:-1]) & 0xFF != pkt[-1]:
            out = bytes([0x60, 4, 1])
        else:
            c, a, b, data = hit
            space = (c.send[2:4], a, b)
            if data:
                self.mem[space] = data
                n = 0
            else:
                n = c.reply_len
            out = bytes(t for t in c.reply if t < 0x100) + self.mem.get(space, bytes(n))[:n]
        self._reply = out + bytes([sum(out) + (fault == "garble") & 0xFF])
        if fault == "drop":
            self._reply = b""

    def read(self, n: int) -> bytes:
        out, self._reply = self._reply[:n], self._reply[n:]
        return out

    def close(self) -> None:
        pass


# ---------------------------------------------------------------- light
class SimDisplay:
    def __init__(self):
        self.pattern, self.history, self.visible = Pattern(), [], None

    def show(self, p: Pattern) -> None:
        self.pattern = self.visible = p
        self.history.append(p)

    def hide(self) -> None:
        self.visible = None

    def move(self, rect) -> None: ...

    def note(self, text) -> None: ...

    def close(self) -> None: ...


class SimColorimeter(Colorimeter):
    id = "sim"

    GUNS = (((0.625, 0.340), 45.0), ((0.280, 0.605), 130.0), ((0.155, 0.070), 22.0))

    def __init__(self, mon, display: SimDisplay, noise: float = 0.002, seed: int = 1):
        super().__init__()
        self.mon, self.display, self.noise = mon, display, noise
        self.rng = random.Random(seed)
        self.readings = 0

    def measure(self) -> Reading:
        def reg(name):
            return self.mon.read(self.mon.bus.by_name(name).handle)

        self.readings += 1
        contrast, total = reg("CONTRAST") / 255, [0.0, 0.0, 0.0]
        for g, code, ((x, y), peak) in zip("RGB", self.display.pattern.rgb(), self.GUNS):
            drive = code / 255 * contrast * (0.4 + 0.9 * reg(f"{g}_DRIVE") / 255)
            beam = max(0.0, drive + (reg(f"{g}_BKG") - 128) / 1000) ** 2.3
            r = Reading.from_xyY(x, y, beam * peak * 1.9)
            for i, v in enumerate((r.X, r.Y, r.Z)):
                total[i] += v
        return Reading(*(v * self.rng.gauss(1, self.noise) + abs(self.rng.gauss(0, 0.0005)) for v in total))
