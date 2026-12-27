"""Readers for the data files of an original WinDAS installation.

Formats: https://github.com/Shank-Mods/WinDAS-Decomp (docs/notes_*.md, docs/rebuild_data.md).
The files are Sony's. importer.py takes them from the user's own copy. Nothing here writes to them.

Load chain: <model>.mdl -> <chassis>.chs -> <chassis>.std -> <chassis>.ec2 or .bus
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path

from . import EasyDasError

TOK_A, TOK_B, TOK_DATA = 0x1000, 0x4000, 0x2000
END_ECS1, END_ECS2 = 0xFF, 0x8000


def cstr(b: bytes) -> str:
    return b.split(b"\0", 1)[0].decode("latin-1")


def find_file(folder: Path, name: str) -> Path:
    """Case-insensitive lookup, because shipped names mix cases."""
    exact = folder / name
    if exact.exists():
        return exact
    if folder.is_dir():
        for p in folder.iterdir():
            if p.name.lower() == name.lower():
                return p
    raise EasyDasError(f"Missing WinDAS file: {exact}")


def _need(data: bytes, size: int, what: str) -> None:
    if len(data) < size:
        raise EasyDasError(f"{what} is truncated ({len(data)} bytes, expected at least {size})")


# ---------------------------------------------------------------- .ec2 / .bus
@dataclass(frozen=True)
class Command:
    id: int
    name: str
    send: tuple[int, ...]
    reply: tuple[int, ...]
    mode: int  # 0 = one byte, 1 = block, 2 = 16-bit word

    @property
    def data_len(self) -> int:
        return sum(t & 0xFFF for t in self.send if t & TOK_DATA)

    @property
    def reply_len(self) -> int:
        return sum(t & 0xFFF for t in self.reply if t & TOK_DATA)


@dataclass(frozen=True)
class Group:
    name: str
    arg_b_source: int  # nonzero: arg B is the row (preset/mode) number
    flags: int
    timeout_class: int
    arg_b: int
    max: int
    min: int

    @property
    def is_16bit(self) -> bool:
        return bool(self.flags & 0x04)

    @property
    def readable(self) -> bool:
        return bool(self.flags & 0x40)

    @property
    def writable(self) -> bool:
        return bool(self.flags & 0x80)


@dataclass(frozen=True)
class Register:
    handle: int
    name: str
    write_cmd: int
    write_a: int
    write_off: int
    read_cmd: int
    read_a: int
    read_off: int
    group: int
    shift: int
    mask: int  # 0 on disk means the whole value


@dataclass
class BusFile:
    ecs_type: int
    commands: list[Command]
    groups: list[Group]
    blocks: list[tuple[str, int]]
    registers: dict[int, Register]

    def by_name(self, name: str) -> Register:
        for r in self.registers.values():
            if r.name == name:
                return r
        raise EasyDasError(f"No register named {name!r} in this chassis")


def _template(tokens, end: int) -> tuple[int, ...] | None:
    return tuple(tokens[: tokens.index(end)]) if end in tokens else None


def parse_bus(data: bytes) -> BusFile:
    sections, off = {}, 0
    for tag, size in (("FOR=", 0x98), ("GRP=", 0x20), ("R_B=", 0x10), ("REG=", 0x24)):
        _need(data, off + 16, "Command file")
        if data[off + 4 : off + 8] != tag.encode():
            raise EasyDasError(f"Not a WinDAS command file: section {tag} not found at 0x{off:x}")
        (count,) = struct.unpack_from("<I", data, off + 8)
        off += 16
        _need(data, off + count * size, f"Command file section {tag}")
        sections[tag] = [data[off + i * size : off + (i + 1) * size] for i in range(count)]
        off += count * size

    raw = [(cstr(r[:20]), struct.unpack_from("<38I", r)) for r in sections["FOR="]]
    ecs_type = 2 if any(END_ECS2 in w[5:0x25] for _, w in raw) else 1
    end = END_ECS2 if ecs_type == 2 else END_ECS1
    commands = []
    for i, (name, w) in enumerate(raw):
        send, reply = _template(w[5:0x15], end), _template(w[0x15:0x25], end)
        if i and (send is None or reply is None):
            raise EasyDasError(f"Command {i} ({name}) has no end marker")
        commands.append(Command(i, name, send or (), reply or (), w[0x25]))

    groups = []
    for r in sections["GRP="]:
        mx, mn = struct.unpack_from("<ii", r, 0x18)
        (src,) = struct.unpack_from("<I", r, 0x10)
        groups.append(Group(cstr(r[:16]), src, r[0x14], r[0x15], r[0x16], mx, mn))

    blocks = [(cstr(r[1:]), r[0]) for r in sections["R_B="]]
    registers, i = {}, 0
    for b, (_, count) in enumerate(blocks):
        for k in range(count):
            if i >= len(sections["REG="]):
                break
            r = sections["REG="][i]
            i += 1
            if r[0x19] >= len(groups):
                raise EasyDasError(f"Register {b:02X}{k:02X} refers to a missing group")
            (mask,) = struct.unpack_from("<I", r, 0x1C)
            h = (b << 8) | k
            registers[h] = Register(h, cstr(r[:16]), r[0x10], r[0x11], r[0x12],
                                    r[0x13], r[0x14], r[0x15], r[0x19], r[0x1A], mask)
    return BusFile(ecs_type, commands, groups, blocks, registers)


# ---------------------------------------------------------------- .chs / .std
# Offsets into the chassis table of well-known registers (chs+0x12c).
ITEM = dict(contrast=0x00, brightness=0x02, service_save=0x14, user_save=0x16, audio_save=0x18,
            color_save=0x22, abl=0x28, key=0x66, umt=0x68)


@dataclass
class Chassis:
    name: str
    std_file: str
    items: list[int]
    slider_links: dict[int, int]
    enter_service: list[tuple[int, int]]
    exit_service: list[tuple[int, int]]
    settle_ms: int
    lock: list[tuple[int, int]] = field(default_factory=list)  # locks the front buttons while settings are written

    def item(self, name: str) -> int:
        return self.items[ITEM[name] // 2]


def parse_chs(data: bytes) -> Chassis:
    _need(data, 0x85C, ".chs file")

    def shorts(off, n, unsigned=True):
        return list(struct.unpack_from(f"<{n}{'H' if unsigned else 'h'}", data, off))

    def pairs(off):
        out = []
        for reg, val in zip(shorts(off + 4, 10), shorts(off + 0x18, 10, False)):
            if reg == 0:
                break
            out.append((reg, val))
        return out

    (links,) = struct.unpack_from("<i", data, 0x544)
    links = max(0, min(links, 50))
    (wait,) = struct.unpack_from("<h", data, 0x678)
    return Chassis(
        name=cstr(data[0x668:0x678]), std_file=cstr(data[:16]), items=shorts(0x12C, 70),
        slider_links={a: b for a, b in zip(shorts(0x548, links), shorts(0x5AC, links)) if a and b},
        enter_service=pairs(0x610), exit_service=pairs(0x63C),
        settle_ms=wait * 100 if 0 <= wait < 256 else 0)


@dataclass(frozen=True)
class StdBlock:
    """One block of registers that belongs in a full backup."""
    name: str
    rows: int
    handles: tuple[int, ...]
    flags: tuple[int, ...]
    post_reg: int


def parse_std(data: bytes) -> tuple[str, list[StdBlock]]:
    _need(data, 0x405C, ".std file")
    b = data[16:]
    (count,) = struct.unpack_from("<i", b, 0xA0)
    if not 0 <= count <= 30:
        raise EasyDasError(f".std file has an invalid block count ({count})")
    blocks = []
    for i in range(count):
        o = 0xA4 + i * 0x21C
        n = b[o + 0x15]
        (post,) = struct.unpack_from("<H", b, o + 0x18)
        hi = b[o + 0x1A] << 8
        blocks.append(StdBlock(cstr(b[o : o + 20]), b[o + 0x14],
                               tuple(hi | x for x in b[o + 0x1B : o + 0x1B + n]),
                               struct.unpack_from(f"<{n}b", b, o + 0x11B), post))
    return cstr(b[0x3FEC:0x404C]), blocks


# ---------------------------------------------------------------- .mdl
@dataclass(frozen=True)
class Timing:
    name: str
    dot_clock: float
    fh_khz: float
    fv_hz: float
    width: int
    height: int


@dataclass
class ModelFile:
    chs_file: str
    default_preset: int
    presets: list[Timing]
    adjust_timings: list[Timing]
    procedures: list[str]
    touch_up: list[str]

    def timing(self, signal: int) -> Timing | None:
        """Timing for a procedure's signal number (1.. preset, 101.. adjustment, 201 default)."""
        if signal == 201:
            signal = self.default_preset
        table, i = (self.adjust_timings, signal - 101) if signal > 100 else (self.presets, signal - 1)
        return table[i] if 0 <= i < len(table) else None


def _timing(r: bytes) -> Timing:
    clk, fh, fv = struct.unpack_from("<3f", r, 0x10)
    w = struct.unpack_from("<12h", r, 0x20)
    return Timing(cstr(r[:16]), clk, fh, fv, w[5], w[11])


def parse_mdl(data: bytes) -> ModelFile:
    _need(data, 0x40, ".mdl file")
    if data[4:8] != b"MDL=":
        raise EasyDasError("Not a WinDAS model file (bad header)")
    chs = cstr(data[0x10:0x20])
    n_pre, n_adj, default = struct.unpack_from("<3h", data, 0x20)
    n_data, n_mode = struct.unpack_from("<2i", data, 0x28)
    if not (0 <= n_pre <= 30 and 0 <= n_adj <= 20 and 0 <= n_data <= 20 and 0 <= n_mode <= 10):
        raise EasyDasError(".mdl file has invalid section counts")
    off = 0x40

    def section(size):
        nonlocal off
        off += 16
        _need(data, off + size, ".mdl file")
        chunk = data[off : off + size]
        off += size
        return chunk

    def timings(n):
        c = section(n * 0x50)
        return [_timing(c[i * 0x50 : (i + 1) * 0x50]) for i in range(n)]

    pre, adj = timings(n_pre), timings(n_adj)
    section(n_data * 0x200)
    section(n_mode * 0x710)

    def names(capacity):
        c = section(4 + 16 * capacity)
        (n,) = struct.unpack_from("<i", c)
        return [cstr(c[4 + 16 * i : 20 + 16 * i]) for i in range(max(0, min(n, capacity)))]

    return ModelFile(chs, default, pre, adj, names(30), names(5))


# ---------------------------------------------------------------- mdlsel.ins
@dataclass(frozen=True)
class ModelRecord:
    name: str
    mdl: str
    customer: int
    ecs_type: int


def _unswap(b: bytes) -> str:
    return cstr(bytes(((c << 4) | (c >> 4)) & 0xFF for c in b))


def parse_model_db(data: bytes) -> list[ModelRecord]:
    out = []
    for o in range(0, len(data) - 0x7F, 0x80):
        r = data[o : o + 0x80]
        cus, com = struct.unpack_from("<2h", r, 0x2A)
        out.append(ModelRecord(_unswap(r[:0x13]), _unswap(r[0x16:0x1F]), cus, 1 if com == 1 else 2))
    return out


# ---------------------------------------------------------------- messages
class Messages:
    """windas_a.msg .. windas_z.msg. An id's high byte is the file letter, the low byte the number."""

    def __init__(self, folder: Path | None):
        self.folder = folder
        self._cache: dict[str, dict[int, str]] = {}

    def lines(self, msg_id: int) -> list[str]:
        letter = chr(msg_id >> 8).lower()
        if self.folder is None or not "a" <= letter <= "z":
            return []
        if letter not in self._cache:
            path = find_file(self.folder, f"windas_{letter}.msg")
            self._cache[letter] = self.parse(path.read_bytes().decode("latin-1"))
        out = []
        for part in self._cache[letter].get(msg_id & 0xFF, "").split("\\n"):
            if part.startswith("#"):
                break
            if part.strip():
                out.append(part.strip())
        return out

    @staticmethod
    def parse(text: str) -> dict[int, str]:
        out: dict[int, str] = {}
        current = None
        for line in text.split("\x1a", 1)[0].splitlines():
            m = re.match(r"\$\s*(\d+):(.*)", line)
            if m:
                current = int(m[1])
                if current in out:  # the original uses the first match
                    current = None
                else:
                    out[current] = m[2]
            elif current is not None and not line.startswith("$"):
                out[current] += line
        return out


# ---------------------------------------------------------------- everything together
@dataclass
class ModelData:
    root: Path
    mdl_name: str
    model: ModelFile
    chassis: Chassis
    blocks: list[StdBlock]
    bus: BusFile
    messages: Messages = field(repr=False, default=None)
    needs_person = False  # could it run with nobody there?

    def load_procedure(self, name: str):
        from .procedure import Procedure

        return Procedure.load(self.procedure_path(name))

    def open(self, transport, allow_writes: bool = False):
        from .ecs import Monitor

        return Monitor(transport, self.bus, allow_writes)

    def runner(self, *args):
        from .procedure import Runner

        return Runner(self, *args)

    def begin(self, mon) -> None:
        """First writes of a run."""

    def prepare(self, mon, procedures) -> None:
        """Last checks with the real monitor, before anything is written to it."""

    def procedure_path(self, name: str) -> Path:
        fname = name if name.lower().endswith(".prc") else name + ".prc"
        prc_root = subdir(self.root, "WinDAS")
        for folder in prc_root.iterdir():
            for p in folder.iterdir() if folder.is_dir() else []:
                if p.name.lower() == fname.lower():
                    return p
        raise EasyDasError(f"Procedure {fname} not found under {prc_root}")


def subdir(root: Path, name: str) -> Path:
    if root.is_dir():
        for p in root.iterdir():
            if p.is_dir() and p.name.lower() == name.lower():
                return p
    raise EasyDasError(f"No {name!r} folder in {root}. Point --data at the folder that holds easydas.exe")


def load_model(root: Path | str, mdl: str) -> ModelData:
    root = Path(root) if isinstance(root, str) else root
    data = subdir(root, "data")
    mdl = mdl if mdl.lower().endswith(".mdl") else mdl + ".mdl"
    model = parse_mdl(find_file(data, mdl).read_bytes())
    chassis = parse_chs(find_file(data, model.chs_file).read_bytes())
    bus_name, blocks = parse_std(find_file(data, chassis.std_file).read_bytes())
    bus = parse_bus(find_file(data, bus_name).read_bytes())
    return ModelData(root, mdl, model, chassis, blocks, bus,
                     Messages(subdir(subdir(root, "WinDAS"), "Msg")))


def load_model_db(root) -> list[ModelRecord]:
    return parse_model_db(find_file(root, "mdlsel.ins").read_bytes())
