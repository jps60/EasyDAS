"""The monitors that EasyDAS knows by itself: where their settings are, what the limits are, which recipe fits which model.

The facts are in data/chassis.json and data/models.json, the recipes in data/recipes. All three are this program's own. See
docs/own-data.md for where they come from.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import EasyDasError
from .datafiles import TOK_A, TOK_B, TOK_DATA, BusFile, Chassis, Command, Group, ModelFile, Register, StdBlock, Timing
from .ecs import CommError, FormatError, Monitor, transact

DATA = Path(__file__).with_name("data")
SLOW = 6  # timeout class of commands that take long
ROLES, COMMANDS, PRESET, BIAS = 0xE0, 0xF0, 0xC0, 0xC1  # upper half of a handle; below that it is the number of an area


@lru_cache(maxsize=None)
def table(name: str) -> dict:
    return json.loads((DATA / f"{name}.json").read_text(encoding="utf-8"))


def models() -> list[str]:
    return list(table("models"))


def _bytes(text: str, halves: bool) -> tuple[int, ...]:
    """'01 20 A *1' -> a command template. *n: so many bytes of data."""
    out = []
    for t in text.split():
        out.append(TOK_A if t == "A" else TOK_B if t == "B" else TOK_DATA | int(t[1:]) * (1 + halves) if t[0] == "*" else int(t, 16))
    return tuple(out)


class _Builder:
    """Puts together what ecs.Monitor works with."""

    def __init__(self, halves: bool):
        self.halves = halves
        self.commands = [Command(0, "none", (), (), 0)]
        self.groups = [Group("none", 0, 0, 0, 0, 0, 0)]
        self.registers: dict[int, Register] = {}

    def command(self, name: str, send: str, reply: str, mode: int) -> int:
        c = Command(len(self.commands), name, _bytes(send, self.halves), _bytes(reply, self.halves), mode)
        for old in self.commands[1:]:
            if (old.send, old.reply, old.mode) == (c.send, c.reply, c.mode):
                return old.id
        self.commands.append(c)
        return c.id

    def add(self, handle: int, name: str, read: int, write: int, read_a: int, write_a: int, *, wide=False, lo=0, hi=255, rows=False,
            slow=False, offset=0, write_offset=0, shift=0, mask=0) -> None:
        self.groups.append(Group("DO" if not read else "ROW" if rows else "REG", int(rows), (0x40 if read else 0) | 0x80 | (4 if wide else 0),
                                 SLOW if slow else 0, 0, hi, lo))
        self.registers[handle] = Register(handle, name, write, write_a, write_offset, read, read_a, offset, len(self.groups) - 1, shift, mask)

    def bus(self) -> BusFile:
        return BusFile(1 if self.halves else 2, self.commands, self.groups, [], self.registers)


def _size(reply: str) -> int:
    return int(reply.split("*")[1])


def _areas(b: _Builder, areas: list[dict], names: dict, without=(), fewer=()) -> list[StdBlock]:
    """Everything that is stored, for backups."""
    blocks = []
    for i, a in enumerate(areas, 1):
        n, rows = _size(a["reply"]), a.get("rows", 0)
        columns = a.get("columns") or [[k, 1 if rows or n == 1 else 2, 0] for k in range(a["count"]) if [i - 1, k] not in fewer]
        block = n > 1 and not a.get("columns") and (rows or n > 2)
        if a.get("columns"):
            read, write = b.command(a["name"], a["read"], a["reply"], 1), b.command(a["name"], a["write"], "50" if b.halves else "50 03", 0)
        else:
            mode = 1 if block else 2 if n == 2 else 0
            read, write = b.command(a["name"], a["read"], a["reply"], mode), b.command(a["name"], a["write"], "50" if b.halves else "50 03", mode)
        skip, handles, flags = set(a.get("skip", ())), [], []
        for addr, width, offset in columns:
            h = i << 8 | addr
            wide = width == 2
            b.add(h, names.get((i - 1, addr)) or f"{a['name']} {addr}", read, write, addr if not a.get("columns") else 0, addr, wide=wide,
                  hi=0xFFFF if wide else 255, rows=bool(rows), offset=offset, mask=0)
            handles.append(h)
            flags.append(-1 if addr in skip else 0)
        if a["name"] not in without:
            blocks.append(StdBlock(a["name"], rows, tuple(handles), tuple(flags), 0))
    return blocks


@dataclass
class OwnModel:
    """What datafiles.ModelData is for the files of WinDAS."""
    name: str
    family: str
    variant: str
    facts: dict = field(repr=False)
    model: ModelFile = field(repr=False)
    chassis: Chassis = field(repr=False)
    blocks: list[StdBlock] = field(repr=False)
    bus: BusFile = field(repr=False)
    roles: dict[str, int] = field(repr=False)  # role -> handle
    after: dict[str, int] = field(repr=False, default_factory=dict)  # name of an area -> command that makes its new values count
    messages = None

    @property
    def mdl_name(self) -> str:
        return self.name

    @property
    def needs_person(self) -> bool:
        """The oldest chassis: the black level is set by eye there, and the program adds nothing of its own to the recipe."""
        return bool(self.facts.get("learn"))

    def from_beta(self, handle: int) -> int | None:
        """The first versions kept backups under other numbers."""
        for i, a in enumerate(self.facts.get("areas", ()), 1):
            if "was" in a and a["was"][0] <= handle <= a["was"][1]:
                return i << 8 | (handle - a["was"][0] if a["count"] > 1 else 0)
        return None

    def role(self, name: str) -> int:
        try:
            return self.roles[name]
        except KeyError:
            raise EasyDasError(f"This chassis has no setting called {name}") from None

    def has(self, name: str) -> bool:
        return name in self.roles

    def beam(self, mon: Monitor) -> int:
        """How much current the tube draws. Older chassis have no way to tell: 0."""
        if not self.facts.get("beam"):
            return 0
        send, reply = self.facts["beam"]
        cmd = Command(0, "beam", _bytes(send, self.bus.ecs_type == 1), _bytes(reply, self.bus.ecs_type == 1), 1)
        return int.from_bytes(mon.ask(cmd), "big")

    def load_procedure(self, name: str):
        from .recipe import Recipe

        if name != self.variant:
            raise EasyDasError(f"There is no procedure {name} for this monitor")
        return Recipe.load(self.family, name)

    def open(self, transport, allow_writes: bool = False) -> Monitor:
        return (OldMonitor if self.facts.get("learn") else Monitor)(transport, self.bus, allow_writes, **({"facts": self.facts} if self.facts.get("learn") else {}))

    def runner(self, *args):
        from .recipe import RecipeRunner

        return RecipeRunner(self, *args)

    def prepare(self, mon: Monitor, procedures) -> None:
        """Before anything is written: does the monitor have all the settings that will be adjusted?"""
        if self.facts.get("learn"):
            wanted = {"contrast", "brightness"}.union(*(p.adjusted() for p in procedures))
            mon.learn([self.role(r) for r in sorted(wanted) if self.has(r)])

    def begin(self, mon: Monitor) -> None:
        """First writes of a run."""
        if not self.facts.get("learn") or self.facts.get("plain_start"):
            return
        mon.write(self.role("adjusting"), 0)
        mon.write(self.role("normal"), 1)
        if mon.read(self.role("power")) != 1:
            mon.write(self.role("power"), 1)
            time.sleep(2)


def _chassis(name: str, facts: dict, roles: dict[str, int], commands: dict[str, int]) -> Chassis:
    items = [0] * 70
    for off, h in ((0x00, roles["contrast"]), (0x02, roles["brightness"]), (0x14, commands["save.service"]), (0x16, commands["save.user"]),
                   (0x22, commands["save.colors"])):
        items[off // 2] = h
    if "lock" not in facts:
        items[0x66 // 2], items[0x68 // 2] = roles.get("keys", 0), roles.get("modes", 0)
    lock, unlock = facts.get("lock", {}), facts.get("unlock", {})
    enter = [(commands["do.hello"], 0)]
    leave = [(roles[r], v) for r, v in unlock.items()] + [(commands[c], 0) for c in ("do.clear_mark", "do.leave") if c in commands]
    together = {roles[a]: roles[b] for a, b in facts.get("together", {}).items()}
    return Chassis(name, "", items, together, enter, leave, facts["settle"], [(roles[r], v) for r, v in lock.items()])


def load(model: str) -> OwnModel:
    found = next((m for m in table("models") if m.lower() == model.lower()), None)
    if not found:
        raise EasyDasError(f"EasyDAS does not know a {model}")
    variant, *mode = table("models")[found]
    family = variant.rsplit("-", 1)[0]
    facts = table("chassis")[family]
    presets = [Timing("", 0, 0, mode[2], mode[0], mode[1])] if mode else []
    build = _old if facts.get("learn") else _newer
    chassis, blocks, bus, roles, after = build(family, facts, variant)
    return OwnModel(found, family, variant, facts, ModelFile("", 1, presets, [], [variant], []), chassis, blocks, bus, roles, after)


def _newer(family: str, facts: dict, variant: str):
    facts = {**facts, **facts.get("differs", {}).get(variant, {})}
    b = _Builder(facts["wire"] == "halves")
    ok = "50" if b.halves else "50 03"
    names = {(e[0], e[1]): r for r, e in facts["roles"].items() if len(e) == 4}
    blocks = _areas(b, facts["areas"], names, facts.get("without", {}).get(variant, ()), facts.get("fewer", {}).get(variant, ()))
    roles: dict[str, int] = {}
    for i, (role, (area, addr, lo, hi, *bits)) in enumerate(facts["roles"].items()):
        a = facts["areas"][area]
        n = _size(a["reply"])
        read, write = b.command(a["name"], a["read"], a["reply"], 2 if n == 2 else 0), b.command(a["name"], a["write"], ok, 2 if n == 2 else 0)
        roles[role] = h = ROLES << 8 | i
        shift, mask = bits or (0, 0)
        b.add(h, role, read, write, addr, addr, wide=n == 2, lo=lo, hi=hi, shift=shift, mask=mask)
    commands = {}
    for i, (name, send) in enumerate(facts["commands"].items()):
        commands[name] = roles[name] = h = COMMANDS << 8 | i
        b.add(h, name, 0, b.command(name, send, "90 50" if send.startswith("81") else ok, 0), 0, 0, slow=True)
    after = {a["name"]: commands[a["after"]] for a in facts["areas"] if "after" in a}
    blocks = [StdBlock(x.name, x.rows, x.handles, x.flags, after.get(x.name, 0)) for x in blocks]
    return _chassis(family, facts, roles, commands), blocks, b.bus(), roles, after


# ---------------------------------------------------------------- the oldest chassis
OLD_COMMANDS = {"do.hello": "81 01 10 7e 00 10 7e 7e 01", "do.leave": "01 7e 01 01", "save.service": "01 7c 21 00", "save.colors": "01 7c 23 00",
                "save.user": "01 7c 20 00", "do.measure_beam": "01 60 48 01"}
BITS = {"modes": 7, "keys": 5, "adjusting": 4, "normal": 1}  # in the second control register


def _old(family: str, facts: dict, variant: str):
    b, wide = _Builder(True), facts["wide"]
    read = b.command("read", "09 10 A" if wide else "09 20 A", "50 *2" if wide else "50 *1", 2 if wide else 0)
    write = b.command("write", "01 10 A *2" if wide else "01 20 A *1", "50", 2 if wide else 0)
    top = 0xFFFF if wide else 255
    called = {n: r for r, n in facts["roles"].items()}
    ours, bias = facts["preset_registers"], facts.get("bias_registers", [])
    numbers = sorted({n for lo, hi in facts["registers"] for n in range(lo, hi + 1)} | set(called) | set(ours) | set(bias))
    for n in numbers:
        b.add(0x100 | n, called.get(n, f"setting {n}"), read, write, n, n, wide=wide, hi=top)
    roles = {r: 0x100 | n for r, n in facts["roles"].items()}

    def bit(role, number, shift):
        roles[role] = h = ROLES << 8 | len(roles)
        b.add(h, role, read, write, number, number, wide=wide, hi=1, shift=shift, mask=1)
    for role, shift in BITS.items():
        bit(role, facts["roles"]["control2"], shift)
    if facts["bias_bit"]:
        bit("bias_shown", facts["roles"]["control1"], 7)
    for base, list_ in ((PRESET, ours), (BIAS, bias)):
        for n in list_:
            b.add(base << 8 | n, called.get(n, f"setting {n}"), read, write, n, n, wide=wide, hi=top, rows=True)
    commands = {}
    for i, (name, send) in enumerate(OLD_COMMANDS.items()):
        commands[name] = roles[name] = h = COMMANDS << 8 | i
        b.add(h, name, 0, b.command(name, send, "90 50" if name == "do.hello" else "50", 0), 0, 0, slow=True)
    rows = len(facts["presets"])
    blocks = [StdBlock("color presets", rows, tuple(PRESET << 8 | n for n in ours), (0,) * len(ours), 0)]
    if bias:
        blocks.append(StdBlock("color presets 2", rows, tuple(BIAS << 8 | n for n in bias), (0,) * len(bias), 0))
    stored = [n for n in numbers if n not in ours and n not in bias]
    never = {facts["roles"].get("power")}
    blocks.append(StdBlock("settings", 0, tuple(0x100 | n for n in stored), tuple(-1 if n in never else 0 for n in stored), 0))
    more = {"lock": {}, "unlock": {"keys": 1}} if facts["plain_start"] else {"lock": {"keys": 0}, "unlock": {"keys": 1, "modes": 1, "adjusting": 0, "normal": 1}}
    chassis = _chassis(family, {**facts, **more}, roles, commands)
    facts["beam"] = facts["beam"] if isinstance(facts["beam"], list) or not facts["beam"] else [f"09 70 {facts['beam']:02x}", "50 *1"]
    return chassis, blocks, b.bus(), roles, {}


class OldMonitor(Monitor):
    """Two things are different on the oldest chassis: the monitor itself knows the limits of its settings, and the color presets take
    turns in the same registers instead of having a table."""

    def __init__(self, transport, bus, allow_writes=False, log=lambda s: None, facts: dict | None = None, sleep=time.sleep):
        super().__init__(transport, bus, allow_writes, log)
        self.f, self.sleep = facts, sleep
        self.size = 2 if facts["wide"] else 1
        self.index, self.count = facts["roles"]["preset"], facts["roles"].get("preset_count")

    def learn(self, handles) -> None:
        """Ask the monitor for the limits of these settings. One that it does not have means that it is another model."""
        for h in dict.fromkeys(handles):
            r, g = self.reg(h), self.bus.groups[self.reg(h).group]
            if g.name != "REG" or r.mask or g.timeout_class == -1:
                continue
            lo, hi = (self._limit(which, r.write_a) for which in (0, 1))
            if lo is not None and hi is not None and self.size == 1 and lo & 0x80:
                lo, hi = lo - 256, hi - 256 if hi & 0x80 else hi
            if lo is None or hi is None or lo > hi:
                raise EasyDasError(f"This monitor has no setting number {r.write_a} ({r.name}), so it is probably not the model that is "
                                   "chosen on the Connect page. Nothing was changed")
            self.bus.groups[r.group] = Group("REG", 0, g.flags, -1, 0, hi, lo)  # -1: learned

    def _limit(self, which: int, n: int) -> int | None:
        for size in (4, 2) if self.size == 2 else (2,):
            cmd = Command(0, "limit", (0x09, 0x14 if self.size == 2 else 0x23, TOK_A, TOK_B), (0x50, TOK_DATA | size), 0)
            for _ in range(self.TRIES):
                self.packets += 1
                try:
                    return int.from_bytes(transact(self.t, cmd, 1, which, n), "big")
                except CommError:
                    self.glitches += 1
                except FormatError:
                    break  # refused, or the other length
        return None

    # -------------------------------------------------------- a preset is one cell: all of its registers, in the order of the table
    def _row(self, h: int) -> list[int] | None:
        return self.f["preset_registers"] if h >> 8 == PRESET else self.f["bias_registers"] if h >> 8 == BIAS else None

    def _put(self, n: int, value: int) -> None:
        """Write without asking for permission: only to choose a preset, which is put back right after."""
        r = self.reg(0x100 | n)
        self._transact(r, r.write_cmd, n, None, value.to_bytes(self.size, "big"))

    def _get(self, n: int) -> int:
        return self._read_raw(self.reg(0x100 | n), None)[0]

    def _in_preset(self, h: int, row: int, do):
        """Do something with a preset chosen, and choose the old one again."""
        presets = self.f["presets"]
        want, index, undo = presets[row], self._get(self.index), []
        try:
            if h >> 8 == BIAS:
                n = self.f["roles"]["control1"]
                old = self._get(n)
                undo.append((n, old))
                self._put(n, old | self.f["bias_bit"])
            undo.append((self.index, index))
            self._put(self.index, want)
            if self._get(self.index) != want and self.count is not None:  # it only goes as far as there are presets
                undo.append((self.count, self._get(self.count)))
                for count in (max(presets), max(presets) + 1):  # some families count from 0, some from 1
                    self._put(self.count, count)
                    self._put(self.index, want)
                    if self._get(self.index) == want:
                        break
            if self._get(self.index) != want:
                raise FormatError(f"color preset {want} cannot be chosen")
            return do()
        finally:
            self._back(undo)

    def _back(self, undo) -> None:
        """Choose what was chosen before. One that fails must not keep the others from it."""
        for _ in range(3):
            left = []
            for n, value in undo:
                try:
                    if self._get(n) != value:
                        self._put(n, value)
                        if self._get(n) != value:
                            left.append((n, value))
                except EasyDasError:
                    left.append((n, value))
            if not left:
                return
            undo = left
            self.sleep(0.5)
        raise CommError("The cable was cut off while a color preset was being looked at, so the monitor may show another preset than "
                        "before. Nothing was saved: turn it off and on")

    def cell_key(self, handle, row):
        return (handle >> 8, row) if self._row(handle) else super().cell_key(handle, row)

    def read_cell(self, handle, row=None):
        if not (ours := self._row(handle)):
            return super().read_cell(handle, row)
        return self._in_preset(handle, row, lambda: b"".join(self._get(n).to_bytes(self.size, "big") for n in ours))

    def write_cell(self, handle, data, row=None):
        if not (ours := self._row(handle)):
            return super().write_cell(handle, data, row)
        if not self.allow_writes:
            raise EasyDasError("Refusing to write a color preset: this session is read-only")
        k = self.size

        def put():
            for i, n in enumerate(ours):
                self._put(n, int.from_bytes(data[i * k : i * k + k], "big"))
            self.command(next(h for h, r in self.bus.registers.items() if r.name == "save.colors"))
            self.sleep(0.5)
        self._in_preset(handle, row, put)

    def decode_cell(self, handle, data):
        if not (ours := self._row(handle)):
            return super().decode_cell(handle, data)
        i, k = ours.index(handle & 0xFF), self.size
        return int.from_bytes(data[i * k : i * k + k], "big")

    def part(self, handle, data):
        return data if self._row(handle) else super().part(handle, data)
