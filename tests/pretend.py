"""A make-believe monitor for every chassis that EasyDAS knows, and a tube to go with it. Built from our own tables."""
import random
import re

from easydas import own
from easydas.colorimeters import Reading
from easydas.datafiles import TOK_A, TOK_B, TOK_DATA

IN_PRESET = re.compile(r"(bias|gain|light|cut|cut_slope|g1|knee|dim|glow|delta|ref|menu_temp)\.|lift\.(low|high)$|hue|saturation|temp_digit|boost\.(lift|light)")


class PretendMonitor:
    """The far end of the cable. It answers what the tables say it can answer, and nothing before it was greeted."""
    timeout = 3.0

    def __init__(self, md: own.OwnModel, seed=1):
        self.md, self.bus, self.old = md, md.bus, bool(md.facts.get("learn"))
        self.whole = md.bus.ecs_type == 2
        self.rng, self.greeted, self.saves, self.sent, self.out = random.Random(seed), False, [], [], b""
        self.missing: set[int] = set()  # registers that this monitor does not have
        self.mem: dict = {}
        self.current = None  # the preset whose values are in the registers
        self.table: dict = {}
        self.inside = {self._where(h) for r, h in md.roles.items() if IN_PRESET.match(r) and h >> 8 != own.COMMANDS}
        if self.old:
            self.inside |= {self._where(0x100 | n) for n in md.facts["preset_registers"]}
        self.set(preset=self._first(), contrast=200, brightness=90)
        if md.has("power"):
            self.set(power=1)
        if md.has("preset_count"):
            self.set(preset_count=max(md.facts["presets"]) + 1)
        for r in ("control2",):
            if md.has(r):
                self.set(**{r: 0xAA})

    def _first(self):
        return self.md.facts["presets"][0] if self.old else 1

    # -------------------------------------------------------- memory: one cell per byte or word
    def _where(self, h):
        r = self.bus.registers[h]
        return self.bus.commands[r.write_cmd].send, r.write_a, None

    def _get(self, key, size):
        if key not in self.mem:
            self.mem[key] = self.rng.randrange(90, 130)
        return self.mem[key] & (1 << 8 * size) - 1

    def _put(self, key, v):
        if key == self._where(self.md.roles["preset"]):
            limit = self._get(self._where(self.md.roles["preset_count"]), 1) if self.md.has("preset_count") else 8
            if v >= limit:
                return
            self.keep()
            for k in self.inside:
                self.mem[k] = self.table.get((v, k), self.mem.get(k, 100))
            self.current = v
        self.mem[key] = v

    def keep(self):
        """The chosen preset's values go into the table: at a save, or when another one is chosen (a simplification)."""
        if self.current is not None:
            self.table.update({(self.current, k): self.mem.get(k, 100) for k in self.inside})

    def role(self, name):
        return self._get(self._where(self.md.roles[name]), 2)

    def set(self, **roles):
        for r, v in roles.items():
            self._put(self._where(self.md.roles[r]), v)

    def everything(self):
        self.keep()
        return {str(k): v for k, v in sorted(self.mem.items(), key=str) if k not in self.inside}, {str(k): v for k, v in sorted(self.table.items(), key=str)}

    # -------------------------------------------------------- the wire
    def _match(self, p):
        for c in self.bus.commands[1:]:
            data = [t for t in c.send if t & TOK_DATA]
            n = sum(t & 0xFFF for t in data)
            if len(p) != len(c.send) - len(data) + n:
                continue
            a = b = None
            payload, i, ok = b"", 0, True
            for t in c.send:
                if t & TOK_DATA:
                    payload, i = p[i : i + (t & 0xFFF)], i + (t & 0xFFF)
                    continue
                if t == TOK_A:
                    a = p[i]
                elif t == TOK_B:
                    b = p[i]
                elif p[i] != t:
                    ok = False
                    break
                i += 1
            if ok:
                return c, a, b, payload
        return None

    def _partner(self, c, a, b, size):
        """The cells behind a reading command, as the writing one names them."""
        for r in self.bus.registers.values():
            if r.read_cmd == c.id:
                w = self.bus.commands[r.write_cmd]
                wn = sum(t & 0xFFF for t in w.send if t & TOK_DATA) // (1 if self.whole else 2)
                if size > wn:  # a row, written byte by byte: which column does it start with?
                    first = min(x.write_a - x.read_off for x in self.bus.registers.values() if x.read_cmd == c.id)
                    return [((w.send, first + i, b), 1) for i in range(size)]
                if b is None and size <= 2:
                    return [((w.send, a, None), size)]
                return [((w.send, a, b, i), 1) for i in range(size)]
        return None

    def _halves(self, raw):
        return raw if self.whole else bytes(x for v in raw for x in (v >> 4, v & 15))

    def _end(self, raw):
        return raw + (bytes([sum(raw) & 0xFF]) if self.whole else b"\xff")

    def send(self, packet):
        self.sent.append(packet)
        p = packet[:-1]
        refused = self._end(bytes([0x60, 4, 1]) if self.whole else b"\x60\x02")
        hello = self.bus.commands[self.bus.registers[self.md.roles["do.hello"]].write_cmd]
        if p == bytes(hello.send):
            self.greeted = True
            self.out = self._end(bytes(hello.reply))
            return
        if not self.greeted:
            self.out = b""
            return
        wide = self.old and self.md.facts["wide"]
        if self.old and p[:2] == (b"\x09\x14" if wide else b"\x09\x23"):  # what are the limits?
            top = 1023 if wide else 255
            self.out = refused if p[3] in self.missing else self._end(b"\x50" + self._halves((top * p[2]).to_bytes(2 if wide else 1, "big")))
            return
        if self.md.facts.get("beam"):
            send, reply = (own._bytes(t, not self.whole) for t in self.md.facts["beam"])
            if p == bytes(send):
                n = sum(t & 0xFFF for t in reply if t & TOK_DATA) // (1 if self.whole else 2)
                self.out = self._end(bytes(t for t in reply if t < 256) + self._halves((77).to_bytes(n, "big")))
                return
        hit = self._match(p)
        if not hit:
            self.out = refused
            return
        c, a, b, payload = hit
        head = bytes(t for t in c.reply if t < 256)
        if n := sum(t & 0xFFF for t in c.reply if t & TOK_DATA):
            size = n if self.whole else n // 2
            cells = self._partner(c, a, b, size)
            head += self._halves(b"".join(self._get(k, s).to_bytes(s, "big") for k, s in cells))
        elif payload:
            raw = payload if self.whole else bytes(payload[i] << 4 | payload[i + 1] for i in range(0, len(payload), 2))
            if len(raw) <= 2 and (b is None or len(raw) == 1 and any(r.write_cmd == c.id and self.bus.commands[r.read_cmd].mode == 1
                                                                     for r in self.bus.registers.values())):
                self._put((c.send, a, b), int.from_bytes(raw, "big"))
            else:
                for i, v in enumerate(raw):
                    self.mem[c.send, a, b, i] = v
        else:
            name = next((r.name for h, r in self.bus.registers.items() if h >> 8 == own.COMMANDS and r.write_cmd == c.id), "?")
            self.saves.append(name)
            if name == "save.colors":
                self.keep()
            if name == "do.leave":
                self.greeted = False
        self.out = self._end(head)

    def read(self, n):
        got, self.out = self.out[:n], self.out[n:]
        return got

    def close(self): ...


class Tube:
    """Light, worked out from whatever a chassis has: bias, gain and light registers, some with one end for dark and one for bright."""
    GUNS = (((0.625, 0.340), 45.0), ((0.280, 0.605), 130.0), ((0.155, 0.070), 22.0))

    def __init__(self, m: PretendMonitor, display, noise=0.002, seed=3):
        self.m, self.d, self.noise, self.rng, self.count = m, display, noise, random.Random(seed), 0

    def __enter__(self):
        return self

    def __exit__(self, *e): ...

    def _v(self, *names, default=128):
        for n in names:
            if self.m.md.has(n):
                return min(1.0, self.m.role(n) / 255)
        return default / 255

    def measure(self) -> Reading:
        self.count += 1
        top = 127 if self.m.md.family == "DOS-N2H" else 255
        c, b = min(1.0, self.m.role("contrast") / top), min(1.0, self.m.role("brightness") / top)
        dim, low, high = self._v("light.dim"), self._v("light.low", "light.limit"), self._v("light.high", "light.limit")
        gain = (dim * (1 - c) + low * c) * (1 - b) + (dim * (1 - c) + high * c) * b
        out = [0.0, 0.0, 0.0]
        for i, code in enumerate(self.d.pattern.rgb()):
            g = "rgb"[i]
            drive = self._v(f"gain.{g}.dim", f"gain.{g}") * (1 - c) + self._v(f"gain.{g}.full", f"gain.{g}") * c
            bias = self._v(f"bias.{g}.low", f"g1.{g}") * (1 - b) + self._v(f"bias.{g}.high", f"g1.{g}") * b
            beam = code / 255 * (0.03 + 1.7 * gain) * (0.45 + 0.9 * drive)
            beam += (bias - 0.5) * 0.45 + b * 0.12 + (self._v("screen") - 0.4) * 0.3 + (self._v(f"cut.{g}", default=100) - 0.4) * 0.3 - 0.06
            (x, y), peak = self.GUNS[i]
            q = Reading.from_xyY(x, y, max(0.0, beam) ** 2.3 * peak * 1.5)
            for k, v in enumerate((q.X, q.Y, q.Z)):
                out[k] += v
        return Reading(*(v * self.rng.gauss(1, self.noise) + abs(self.rng.gauss(0, 0.0005)) for v in out))


class Person:
    """Presses OK, and says yes."""

    def __init__(self):
        self.asked, self.asked_back = [], 0

    def action(self, s, values, info):
        self.asked.append((s.title, [v[1] for v in values], s.trouble))
        return "press", "OK" if "OK" in s.buttons else s.buttons[0]

    def confirm(self, text):
        return True

    def confirm_restore(self, text):
        self.asked_back += 1
        return True
