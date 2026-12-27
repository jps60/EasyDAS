"""Protocol, data files, procedures and backups. No hardware needed."""
import json

import pytest

from easydas import EasyDasError, backup
from easydas.datafiles import TOK_A, TOK_B, TOK_DATA, Command, Messages, load_model
from easydas.displays import Edid
from easydas.ecs import (CommError, FormatError, Monitor, Rejected, build_packet, connect, parse_reply,
                        read_packet)
from easydas.patterns import Pattern
from easydas.procedure import Procedure, Runner, evaluate
from easydas.sim import START, SimDisplay, SimTransport, build_demo, build_prc

HP_P1130 = bytes.fromhex(
    "00ffffffffffff0022f0d312010101012d0c01030e281e962b0cc9a057479b2712484c244300c294a94f8199615945593159"
    "01010101a659403062b032404 0c013008423110000 1e000000fc0048502050313133300a20202020000000ff00414243313233"
    "0a202020202020000000fd0030aa1e821e000a202020202020004b".replace(" ", ""))


@pytest.fixture
def md(tmp_path):
    return load_model(build_demo(tmp_path / "data"), "DEMO")


@pytest.fixture
def sim(md):
    return SimTransport(md.bus, START)


def reg(md, name):
    return md.bus.by_name(name).handle


# ------------------------------------------------------------ wire format
# Byte sequences from the decompilation's tests, which were generated from Sony's CR1 / G1 files.
W8 = Command(28, "wr", (0xF1, 7, 1, 1, TOK_A, TOK_DATA | 1), (0x50, 3), 0)
R16 = Command(39, "rd", (0xF0, 7, 2, 0x0A, TOK_A, 1), (0x50, 5, TOK_DATA | 2), 2)
G1W = Command(2, "wr", (0x01, 0x10, TOK_A, TOK_DATA | 4), (0x50,), 2)
G1R = Command(3, "rd", (0x09, 0x10, TOK_A), (0x50, TOK_DATA | 4), 2)


def test_known_packets():
    assert build_packet(W8, 2, 0x10, data=b"\x80") == bytes.fromhex("f1070101108 08a".replace(" ", ""))
    assert build_packet(R16, 2, 3) == bytes.fromhex("f007020a030107")
    assert build_packet(G1W, 1, 0xB9, data=b"\x12\x34") == bytes.fromhex("0110b901020304ff")


def test_known_replies():
    assert parse_reply(R16, 2, bytes.fromhex("5005beef02")) == b"\xbe\xef"
    assert parse_reply(G1R, 1, bytes.fromhex("500001020cff")) == b"\x01\x2c"
    assert parse_reply(W8, 2, bytes.fromhex("500353")) == b""


def test_bad_replies():
    with pytest.raises(Rejected) as e:
        parse_reply(W8, 2, bytes([0x60, 4, 7, 0x6B]))
    assert e.value.code == 7
    with pytest.raises(FormatError):
        parse_reply(R16, 2, bytes.fromhex("5005beef03"))
    with pytest.raises(FormatError):
        parse_reply(R16, 2, bytes.fromhex("500353"))


def test_silence_is_an_error(sim):
    with pytest.raises(CommError):
        read_packet(sim, 2)


# ------------------------------------------------------------ registers
def test_read_write_kinds(md, sim):
    mon = Monitor(sim, md.bus, allow_writes=True)
    assert {n: mon.read(reg(md, n), 0 if n.endswith("SIZE") else None) for n in START} == START
    mon.write(reg(md, "V_SIZE"), 700, 1)
    assert [mon.read(reg(md, "V_SIZE"), r) for r in range(3)] == [300, 700, 300]
    assert mon.read(reg(md, "H_SIZE"), 1) == 77  # block neighbour kept
    mon.write(reg(md, "FLAG_B"), 2)
    assert (mon.read(reg(md, "FLAG_A")), mon.read(reg(md, "FLAG_B"))) == (5, 2)
    with pytest.raises(EasyDasError):
        mon.write(reg(md, "FLAG_A"), 16)
    with pytest.raises(EasyDasError):
        mon.write(reg(md, "R_DRIVE"), 256)


@pytest.mark.parametrize("name", ["H_SIZE", "FLAG_A"])
@pytest.mark.parametrize("fault", [["nak"], ["garble"] * 4, ["drop"] * 4])
def test_failed_readback_never_writes(md, sim, name, fault):
    """The original's worst bug: after a failed read-back it writes stale data over the block."""
    before = dict(sim.mem)
    sim.faults = list(fault)
    with pytest.raises(EasyDasError):
        Monitor(sim, md.bus, allow_writes=True).write(reg(md, name), 1, 0)
    assert sim.mem == before
    assert all(p[0] == 0xF0 for p in sim.sent)


def test_read_only_by_default(md, sim):
    with pytest.raises(EasyDasError, match="read-only"):
        Monitor(sim, md.bus).write(reg(md, "TILT"), 1)
    assert sim.sent == []


def test_service_list_retry(md, sim):
    """-911: write; if the reply is malformed, run 1 more entry and retry; continue at entry 1."""
    mon = Monitor(sim, md.bus, allow_writes=True)
    md.chassis.enter_service = [(reg(md, "TILT"), -911), (reg(md, "R_DRIVE"), 7)]
    connect(mon, md.chassis, lambda s: None)
    writes = [p[4] for p in sim.sent if p[:4] == b"\xf1\x07\x01\x01"]
    assert writes == [8, 1]


# ------------------------------------------------------------ backups
def test_backup_and_restore(md, sim, tmp_path):
    mon = Monitor(sim, md.bus)
    path = tmp_path / "b.json"
    assert backup.save_registers(mon, md, path) == []
    assert sum(len(c["values"]) for c in json.loads(path.read_text())["cells"]) == 10 + 3 * 2
    with pytest.raises(FileExistsError):
        backup.save_registers(mon, md, path)
    good = dict(sim.mem)
    mon.allow_writes = True
    mon.write(reg(md, "R_DRIVE"), 1)
    mon.write(reg(md, "V_SIZE"), 1, 2)
    mon.write(reg(md, "FLAG_B"), 1)
    r = backup.restore_registers(mon, md, path, log=lambda s: None)
    assert (r.changed, r.left, r.saved) == (3, [], False) and sim.mem == good


def _save_commands(md, sim):
    return [p for p in sim.sent if p[:4] == b"\xf1\x07\x01\xf1"]


def test_restore_covers_bits_without_a_name(md, sim, tmp_path):
    """On a CR1, two such bits tell whether a saved picture mode is in use. A reset sets them."""
    mon = Monitor(sim, md.bus, allow_writes=True)
    mode = next(k for k in sim.mem if len(sim.mem[k]) == 4)
    sim.mem[mode] = bytes([sim.mem[mode][0], 0x12, *sim.mem[mode][2:]])  # no register is at offset 1
    path = tmp_path / "b.json"
    backup.save_registers(mon, md, path)
    good = dict(sim.mem)
    sim.mem[mode] = b"\xff" * 4
    r = backup.restore_registers(mon, md, path, True, lambda s: None, lambda s: None)
    assert r.left == [] and r.saved and {k: v for k, v in sim.mem.items() if k in good} == good


def test_restore_saves_even_if_one_value_moves_by_itself(md, sim, tmp_path):
    mon = Monitor(sim, md.bus, allow_writes=True)
    path = tmp_path / "b.json"
    backup.save_registers(mon, md, path)
    mon.write(reg(md, "R_DRIVE"), 1)
    real, seen = sim.send, []

    def send(pkt):
        real(pkt)
        hit = sim._match(pkt)
        if hit and pkt[:4] == b"\xf1\x07\x01\x01" and hit[1] == 8:  # TILT never takes a value
            sim.mem[hit[0].send[2:4], hit[1], hit[2]] = b"\x07"
    sim.send = send
    mon.write(reg(md, "TILT"), 3)
    sim.sent.clear()
    r = backup.restore_registers(mon, md, path, True, seen.append, lambda s: None)
    assert r.left == ["TILT"] and r.saved and _save_commands(md, sim)
    assert mon.read(reg(md, "R_DRIVE")) == START["R_DRIVE"] and "TILT" in str(r)


def test_restore_of_an_older_backup(md, sim, tmp_path):
    path = tmp_path / "old.json"
    path.write_text(json.dumps({"format": "windas-registers-1", "chassis": "DEMO", "values": [
        {"reg": f"{reg(md, n):04X}", "name": n, "row": None, "value": v} for n, v in START.items() if "SIZE" not in n]}))
    mon = Monitor(sim, md.bus, allow_writes=True)
    mon.write(reg(md, "FLAG_B"), 1)
    r = backup.restore_registers(mon, md, path, log=lambda s: None)
    assert (r.changed, r.left) == (1, []) and mon.read(reg(md, "FLAG_B")) == 9


def test_backup_records_unreadable(md, sim, tmp_path):
    sim.faults = ["nak"]
    failed = backup.save_registers(Monitor(sim, md.bus), md, tmp_path / "b.json")
    assert len(failed) == 1 and "R_DRIVE" in failed[0]


def test_raw_dump_only_reads(tmp_path):
    class Cr1:
        timeout, sent = 1, []

        def send(self, p):
            self.sent.append(p)
            n = next((c.reply_len for c, _ in backup.CR1_READS if c.send[2:4] == tuple(p[2:4])), 0)
            out = bytes([0x50, 3]) if p[0] == 0xF1 else bytes([0x50, n + 3]) + bytes([p[4]]) * n if p[4] < 5 else bytes([0x60, 4, 1])
            self.r = out + bytes([sum(out) & 0xFF])

        def read(self, n):
            out, self.r = self.r[:n], self.r[n:]
            return out

    t = Cr1()
    pages = backup.raw_dump(t, tmp_path / "raw.json")
    assert t.sent[0].hex() == "f10801f0010102ee"  # the handshake
    assert {p[0] for p in t.sent[1:]} == {0xF0}
    assert pages["umt"][4] == "04" * 12 and pages["umt"][5] is None


# ------------------------------------------------------------ files
def test_messages():
    m = Messages.parse("#---\r\n$1:One\\n\r\ntwo\r\n$12: twelve\r\n")
    assert m == {1: "One\\ntwo", 12: " twelve"}


def test_edid():
    e = Edid.parse(HP_P1130)
    assert (e.id, e.name, e.serial, e.week, e.year, e.analog) == ("HWP12D3", "HP P1130", "ABC123", 45, 2002, True)


def test_model_load(md):
    assert md.chassis.name == "DEMO" and md.bus.ecs_type == 2
    assert md.model.procedures == ["demo_wb", "demo_tilt"]
    t = md.model.timing(201)
    assert (t.width, t.height, round(t.fv_hz)) == (1024, 768, 85)
    assert md.model.timing(9) is None


# ------------------------------------------------------------ procedures
def test_sums():
    assert evaluate("V2=(V1*3+20*4)/7", {1: 99}) == (2, 53)
    assert evaluate("V3=V1-V2/2*3", {1: 10, 2: 5}) == (3, 2)
    assert evaluate("V1=V2-10", {2: 3}) == (1, -7)
    for bad in ("V1=1/0", "V1=(2", "V1=2)", "V1=2 $ 3", "V0=1", "V1=+"):
        with pytest.raises(EasyDasError):
            evaluate(bad, {})


class Presser:
    def __init__(self, *labels):
        self.labels, self.seen = list(labels), []

    def screen(self, runner, s):
        self.seen.append(s.step.index)
        return self.labels.pop(0)

    def change_signal(self, *a): ...


def run(md, sim, steps, op=None):
    mon = Monitor(sim, md.bus, allow_writes=True)
    r = Runner(md, mon, SimDisplay(), op or Presser(), lambda s: None, lambda s: None)
    r.run(Procedure.parse(build_prc("DEMO.chs", "t", steps), "t"))
    return r, mon


def test_read_math_write(md, sim):
    r, mon = run(md, sim, [dict(op=7, regs=[0x201, 0x202], vars=[1, 2]), dict(op=12, expr="V3=(V1+V2)/2"),
                           dict(op=8, regs=[0x208], vars=[3])])
    assert mon.read(0x208) == (200 + 128) // 2


@pytest.mark.parametrize("vals,step", [((5, 5, 9), 3), ((5, 6, 9), 2), ((5, 6, 4), 4), ((5, 5, 5), 3)])
def test_min_jump_ties(md, sim, vals, step):
    op = Presser("OK", "OK", "OK")
    screens = [dict(op=2, buttons=[1])] * 3
    run(md, sim, [dict(op=9, regs=[0x201, 0x202, 0x203], words=vals),
                  dict(op=18, regs=[0x201, 0x202, 0x203], jumps=[3, 4, 5]), *screens], op)
    assert op.seen[0] == step + 1


def test_writing_an_unset_variable_stops_before_any_write(md, sim):
    with pytest.raises(EasyDasError, match="never set"):
        run(md, sim, [dict(op=7, regs=[0x201], vars=[1]), dict(op=8, regs=[0x201, 0x202], vars=[1, 9])])
    assert all(p[0] == 0xF0 for p in sim.sent)


@pytest.mark.parametrize("step,why", [(dict(op=28), "serial number"), (dict(op=9, regs=[0x7777], words=[1]), "lacks"),
                                      (dict(op=2, pattern=99), "pattern")])
def test_unsupported_procedures_never_start(md, sim, step, why):
    with pytest.raises(EasyDasError, match=why):
        run(md, sim, [dict(op=9, regs=[0x201], words=[1]), step])
    assert sim.sent == []


def test_wrong_chassis(md, sim):
    p = Procedure.parse(build_prc("CR1.chs", "t", [dict(op=3)]), "t")
    assert "chassis" in p.check(md)[0]


def test_patterns():
    assert Pattern(13, 3, 20, 50).rgb() == (51, 51, 51)
    assert Pattern().with_step(3, 1).rgb() == (0, 255, 0)
    assert Pattern().with_step(14, 255).box == 50
    assert Pattern(9).rgb()[0] == round(255 * 0.3)


def test_find_port(monkeypatch):
    from easydas import session

    class Port:
        def __init__(self, name, timeout):
            self.name, self.timeout, self.reply = name, timeout, b""

        def send(self, p):
            if self.name == "COM8":
                out = bytes([0x50, 3]) if p[0] == 0xF1 else bytes([0x50, 5, 0, 1])
                self.reply = out + bytes([sum(out) & 0xFF])

        def read(self, n):
            out, self.reply = self.reply[:n], self.reply[n:]
            return out

        def close(self): ...

    monkeypatch.setattr(session, "list_ports", lambda: [("COM7", "a"), ("COM8", "b")])
    assert session.find_port(lambda s: None, Port) == "COM8"
    monkeypatch.setattr(session, "list_ports", lambda: [("COM7", "a")])
    with pytest.raises(EasyDasError, match="swapping"):
        session.find_port(lambda s: None, Port)


# ---------------------------------------------------------------- chassis before CR1: each byte travels as two halves
def older_chassis():
    from easydas.datafiles import BusFile, Chassis, Command, Group, ModelData, ModelFile, Register, StdBlock
    one = TOK_DATA | 2
    commands = [Command(i, n, s, r, m) for i, (n, s, r, m) in enumerate((
        ("none", (), (), 0), ("reg wr", (1, 0x10, TOK_A, TOK_DATA | 4), (0x50,), 2), ("reg rd", (9, 0x10, TOK_A), (0x50, TOK_DATA | 4), 2),
        ("block wr", (1, 0x26, TOK_A, TOK_B, TOK_DATA | 8), (0x50,), 1), ("block rd", (9, 0x26, TOK_A, TOK_B), (0x50, TOK_DATA | 8), 1),
        ("row wr", (1, 0x24, TOK_B, TOK_A, one), (0x50,), 0), ("row rd", (9, 0x24, TOK_B), (0x50, TOK_DATA | 20), 1),
        ("save", (1, 0x7C, 0x21, 0), (0x50,), 0)))]
    groups = [Group("none", 0, 0, 0, 0, 0, 0), Group("reg", 0, 0xC4, 0, 0, 1023, 0), Group("block", 3, 0xC0, 0, 0, 255, 0),
              Group("row", 3, 0xC0, 0, 0, 255, 0), Group("row16", 3, 0xC4, 0, 0, 2047, 0), Group("do", 0, 0x80, 6, 0, 1, 0)]
    regs = {h: Register(h, *r) for h, r in {
        0x101: ("LEVEL", 1, 5, 0, 2, 5, 0, 1, 0, 0), 0x201: ("COL_B", 3, 0, 2, 4, 0, 2, 2, 0, 0),
        0x301: ("UMT_POL", 5, 0, 0, 6, 0, 0, 3, 3, 1), 0x302: ("UMT_RATE", 5, 0, 0, 6, 0, 0, 4, 0, 0x7FF),
        0x303: ("UMT_TALL", 5, 4, 0, 6, 0, 4, 3, 0, 0), 0x401: ("KEEP", 7, 0, 0, 0, 0, 0, 5, 0, 0)}.items()}
    items = [0] * 70
    items[0x14 // 2] = 0x401
    blocks = [StdBlock("REG", 0, (0x101,), (0,), 0), StdBlock("COL", 3, (0x201,), (0,), 0),
              StdBlock("UMT", 3, (0x301, 0x302, 0x303), (0, 0, 0), 0)]
    return ModelData(None, "T", ModelFile("", 0, [], [], [], []), Chassis("T", "", items, {}, [], [], 0), blocks,
                     BusFile(1, commands, groups, [], regs))


class HalfBytes:
    """Registers of two bytes, blocks of four, and rows that are read whole but written one byte at a time."""
    timeout = 3.0

    def __init__(self):
        self.mem, self.out = {}, b""

    def send(self, p):
        body, data = p[:-1], b""
        if body[:2] == bytes([1, 0x7C]):
            self.out = b"\x50\xff"
            return
        head = {0x10: 3, 0x26: 4, 0x24: 4 if body[0] == 1 else 3}[body[1]]
        size = {0x10: 2, 0x26: 4, 0x24: 10}[body[1]]
        where = body[1], body[2], body[3] if body[1] == 0x26 else 0
        cell = self.mem.setdefault(where, bytearray((17 * i + body[2]) % 200 for i in range(size)))
        if body[0] == 1:
            data = bytes(body[i] << 4 | body[i + 1] for i in range(head, len(body), 2))
            assert len(data) == (1 if body[1] == 0x24 else size)
            at = body[3] if body[1] == 0x24 else 0
            cell[at : at + len(data)] = data
        out = b"" if body[0] == 1 else bytes(x for b in cell for x in (b >> 4, b & 15))
        self.out = b"\x50" + out + b"\xff"

    def read(self, n):
        got, self.out = self.out[:n], self.out[n:]
        return got


def test_restore_on_a_chassis_that_sends_half_bytes(tmp_path):
    md, t = older_chassis(), HalfBytes()
    mon = md.open(t, True)
    assert backup.save_registers(mon, md, tmp_path / "b.json") == []
    before = {k: bytes(v) for k, v in t.mem.items()}
    mon.write(0x101, 700)
    for row in range(3):
        mon.write(0x201, 250, row)
        mon.write(0x302, 0x345, row)
        mon.write(0x303, 9, row)
    assert mon.read(0x101) == 700 and mon.read(0x302, 2) == 0x345 and mon.read(0x201, 1) == 250
    r = backup.restore_registers(mon, md, tmp_path / "b.json", True, lambda s: None, lambda s: None)
    assert not r.left and {k: bytes(v) for k, v in t.mem.items()} == before
