"""The closed loop, the operators and the colorimeter drivers, on the simulated monitor."""
import textwrap
import threading

import pytest

from easydas import EasyDasError, colorimeters, session
from easydas.autocal import AutoOperator, CannotAdjust, Target, adjust, parse_target
from easydas.colorimeters import Reading
from easydas.colorimeters.argyll import Argyll, parse_ports
from easydas.datafiles import load_model
from easydas.ecs import Monitor
from easydas.procedure import Cancelled, Procedure
from easydas.sim import START, SimColorimeter, SimDisplay, SimTransport, build_demo


class ScriptedUi:
    def __init__(self, *actions, yes=True):
        self.actions, self.yes, self.shown = list(actions), yes, []

    def action(self, s, values, info):
        self.shown.append((s.title, [v[2] for v in values]))
        return self.actions.pop(0)

    def confirm(self, text):
        return self.yes

    def confirm_restore(self, text):
        self.asked_restore = True
        return self.yes


class Rig:
    def __init__(self, tmp_path, *actions, start=START, seed=1, yes=True):
        self.md = load_model(build_demo(tmp_path / "data"), "DEMO")
        self.sim = SimTransport(self.md.bus, start)
        self.mon = Monitor(self.sim, self.md.bus)
        self.display, self.ui = SimDisplay(), ScriptedUi(*actions, yes=yes)
        self.col = SimColorimeter(self.mon, self.display, seed=seed)
        self.human = session.HumanOperator(self.ui, self.display, colorimeter=self.col)
        self.op = AutoOperator(self.col, self.human, lambda *a: None, 0, lambda s: None, lambda s: None)
        self.folder, self.lines = tmp_path / "backups", []

    def run(self, *names):
        procs = [Procedure.load(self.md.procedure_path(n)) for n in names]
        return session.calibrate(self.md, self.mon, procs, self.op, self.display, self.ui, self.lines.append,
                                 lambda s: None, self.folder)


@pytest.mark.parametrize("seed", range(8))
def test_white_balance_runs_alone(tmp_path, seed):
    rig = Rig(tmp_path, seed=seed)  # no scripted actions: any question to the human fails the test
    res = rig.run("demo_wb")
    assert len(res.adjustments) == 4
    for name, target, reading in res.adjustments:
        assert target.met(reading), name
    assert rig.mon.read(rig.md.bus.by_name("TILT").handle) == START["TILT"]
    assert res.backup.exists() and not rig.mon.allow_writes


def test_human_gets_what_needs_eyes(tmp_path):
    rig = Rig(tmp_path, ("set", 0, 131), ("press", "OK"))
    rig.run("demo_tilt")
    assert rig.mon.read(rig.md.bus.by_name("TILT").handle) == 131
    assert rig.ui.shown == [("Tilt", [120]), ("Tilt", [131])]


def test_unreachable_target_goes_back_and_asks(tmp_path):
    rig = Rig(tmp_path, ("press", "CANCEL"), start={**START, "CONTRAST": 200, "R_BKG": 90})
    rig.col.GUNS = tuple((xy, peak * 0.01) for xy, peak in rig.col.GUNS)  # a worn-out tube
    before = dict(rig.sim.mem)
    with pytest.raises(Cancelled):
        rig.run("demo_wb")
    changed = {k for k in rig.sim.mem if rig.sim.mem[k] != before.get(k) and k[0] != (1, 0xF1)}
    assert not changed and rig.ui.asked_restore


def test_unfinished_run_is_remembered(tmp_path):
    rig = Rig(tmp_path, ("press", "CANCEL"))
    seen = []
    real = session.backup.restore_registers
    session.backup.restore_registers = lambda *a: (_ for _ in ()).throw(EasyDasError("cable fell out"))
    try:
        with pytest.raises(session.Unfinished, match="Leave the monitor on"):
            rig.run("demo_tilt")
    finally:
        session.backup.restore_registers = real
    left = session.unfinished(rig.folder)
    assert left and left.exists()
    connect_and_write = Monitor(rig.sim, rig.md.bus, allow_writes=True)
    session.put_back(rig.md, connect_and_write, left, seen.append, lambda s: None, backup_folder=rig.folder)
    assert session.unfinished(rig.folder) is None and "Saved permanently" in seen[-1]


def test_incomplete_backup_stops_everything(tmp_path):
    rig = Rig(tmp_path, yes=False)
    rig.sim.faults = ["nak"]
    with pytest.raises(EasyDasError, match="before changing anything"):
        rig.run("demo_wb")
    assert all(p[0] == 0xF0 for p in rig.sim.sent)


def test_noisy_cable_is_reported_before_writing(tmp_path):
    rig = Rig(tmp_path, yes=False)
    rig.sim.faults = ["drop"]
    with pytest.raises(EasyDasError, match="before changing anything"):
        rig.run("demo_wb")
    assert all(p[0] == 0xF0 for p in rig.sim.sent)


def test_adjust_restores_on_any_failure():
    regs = [100, 100]

    def measure():
        measure.n += 1
        if measure.n > 3:
            raise KeyboardInterrupt
        return Reading(regs[0], regs[1], 50)
    measure.n = 0
    with pytest.raises(KeyboardInterrupt):
        adjust(Target(Y=(150, 1)), [(0, 255)] * 2, list(regs), regs.__setitem__, measure)
    assert regs == [100, 100]


def test_adjust_with_dead_registers():
    with pytest.raises(CannotAdjust, match="no visible effect"):
        adjust(Target(Y=(100, 1)), [(0, 255)], [10], lambda i, v: None, lambda: Reading(5, 5, 5))


def test_targets():
    t = parse_target(["Adjust for:", "x=0.283 +/-0.005", "y=0.298 +/-0.005", "Y=112 +/-2 cd/m^2", "by:",
                      "Adjust y with Green."])
    assert t == Target((0.283, 0.005), (0.298, 0.005), (112, 2))
    assert parse_target(["Y = 0.5"]) == Target(Y=(0.5, pytest.approx(0.015)))
    assert parse_target(["Y=30 +/-1 fL"]).Y[0] == pytest.approx(102.8, abs=0.1)
    for unclear in (["Y < 0.05"], ["Y=100 to 120"], ["Y=100-120"], ["Y=100", "Y=90"], ["Adjust the size"], ["Y=A"],
                    ["MAX=3"]):
        assert parse_target(unclear) is None, unclear


# ------------------------------------------------------------ colorimeter drivers
FAKE_SPOTREAD = textwrap.dedent('''
    import sys
    if "-?" in sys.argv:
        print("usage: spotread\\n -c listno\\n    1 = 'COM3'\\n    2 = 'hid1: (X-Rite DTP94)'\\n -t trans"); sys.exit(1)
    assert sys.argv[sys.argv.index("-c") + 1] == "2" and sys.argv[sys.argv.index("-y") + 1] == "c"
    out = lambda s: (sys.stdout.write(s), sys.stdout.flush())
    def key():
        while True:
            c = sys.stdin.read(1)
            if c not in "\\r\\n" or not c: return c
    n = 0
    out("Place cap on the instrument, or place on a dark surface,\\n and then hit any key to continue,\\n or hit Esc or Q to abort: ")
    key()
    out("Calibration complete\\n")
    while True:
        out("\\nPlace instrument on spot to be measured,\\nand hit Q to exit, any other key to take a reading: ")
        if key() in ("q", ""): break
        n += 1
        if n == 1:
            out("\\n\\nSpot read failed due to misread (No Error)\\nHit Esc or Q to give up, any other key to retry:"); key(); out("\\n")
        elif SILENT and not open(SILENT, "a").tell():
            open(SILENT, "a").write("x"); key(); key()
        else: out("\\n Result is XYZ: 95.000000 100.000000 -0.010000, Yxy: 100 0.3 0.3\\n")
''')


def test_argyll(tmp_path):
    exe = tmp_path / "spotread.py"
    exe.write_text("SILENT = None" + chr(10) + FAKE_SPOTREAD)
    prompts = []
    with Argyll(prompts.append, path=str(exe), timeout="20") as c:
        assert c.measure() == Reading(95, 100, 0)
        assert c.measure().Y == 100
    assert len(prompts) == 1 and "dark surface" in prompts[0]


def test_a_colorimeter_that_falls_silent_is_connected_again(tmp_path):
    exe = tmp_path / "spotread.py"
    exe.write_text(f"SILENT = {str(tmp_path / 'once')!r}" + chr(10) + FAKE_SPOTREAD)
    prompts = []
    with Argyll(prompts.append, path=str(exe), timeout="3") as c:
        assert c.measure().Y == 100
    assert len(prompts) == 2  # it wants to be calibrated again


def test_argyll_ports():
    assert parse_ports("    1 = 'COM3'\n    2 = 'hid1: (X-Rite DTP94)'\n") == [(2, "hid1: (X-Rite DTP94)")]


def test_user_modules(tmp_path):
    (tmp_path / "good.py").write_text(textwrap.dedent('''
        from easydas.colorimeters import Colorimeter, Reading, register
        @register
        class Mine(Colorimeter):
            id = "mine"
            label = "Mine"
            def measure(self):
                return Reading(1, 2, 3)
    '''))
    (tmp_path / "broken.py").write_text("import nothing_like_this")
    found = colorimeters.drivers(tmp_path)
    assert found["mine"]().measure() == Reading(1, 2, 3)
    assert {"argyll", "manual"} <= set(found)
    assert len(colorimeters.load_errors) == 1 and "broken.py" in colorimeters.load_errors[0]


def test_manual():
    m = colorimeters.manual.Manual(lambda t: "0.283, 0.298, 112")
    r = m.measure()
    assert (round(r.x, 4), round(r.y, 4), r.Y) == (0.283, 0.298, 112)
    with pytest.raises(EasyDasError):
        colorimeters.manual.Manual(lambda t: "nonsense").measure()


def test_argyll_is_kept_off_the_serial_ports(monkeypatch):
    """Among them are the monitor's service cable and things that are none of our business."""
    from types import SimpleNamespace as Port

    from serial.tools import list_ports

    from easydas.colorimeters.argyll import quiet_env
    monkeypatch.setattr(list_ports, "comports", lambda: [Port(device="COM4"), Port(device="COM12")])
    assert {"COM4", "COM12", r"\\.\COM12"} <= set(quiet_env()["ARGYLL_EXCLUDE_SERIAL_SCAN"].split(";"))
    got = quiet_env("COM12")["ARGYLL_EXCLUDE_SERIAL_SCAN"].split(";")
    assert "COM12" not in got and "COM4" in got


@pytest.mark.parametrize("cutoffs", [(140, 125, 100), (150, 120, 118), (125, 140, 104), (160, 150, 112), (118, 116, 60)])
@pytest.mark.parametrize("seed", range(12))
def test_a_start_in_the_dark(cutoffs, seed):
    """On a real tube the red gun was still cut off here. The search took noise for its effect and ran it down to zero."""
    import random
    rng, regs = random.Random(seed), [110, 110, 110]
    guns = (((0.625, 0.340), 0.0030), ((0.280, 0.605), 0.0075), ((0.155, 0.070), 0.0016))

    def measure():
        total = [0.0, 0.0, 0.0]
        for v, cut, ((x, y), k) in zip(regs, cutoffs, guns):
            g = Reading.from_xyY(x, y, k * max(0, v - cut) ** 2)
            for i, c in enumerate((g.X, g.Y, g.Z)):
                total[i] += c
        return Reading(*(max(0, round(v * rng.gauss(1, 0.01) + rng.gauss(0, 0.012), 2)) for v in total))
    target = Target((0.283, 0.01), (0.298, 0.01), (6.5, 1))
    r = adjust(target, [(0, 255)] * 3, list(regs), regs.__setitem__, measure)
    assert target.met(r) and min(regs) > 60
