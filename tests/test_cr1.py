"""Sony's real data, if it was imported on this PC, with cr1_wb running on a simulated CR1 tube."""
import pytest

from easydas import session
from easydas.autocal import AutoOperator
from easydas.colorimeters import Reading
from easydas.datafiles import load_model, load_model_db
from easydas.displays import Display, Edid
from easydas.ecs import Monitor
from easydas.importer import data_root, status
from easydas.procedure import Procedure
from easydas.sim import SimColorimeter, SimDisplay, SimTransport


pytestmark = pytest.mark.skipif(status() is None, reason="Sony's WinDAS files are not imported")


class Cr1Colorimeter(SimColorimeter):
    """A CR1 tube, roughly: the registers cr1_wb adjusts act on beam current the way their names say."""

    G2 = 100  # where this tube cuts off

    def measure(self):
        def reg(name):
            return self.mon.read(self.mon.bus.by_name(name).handle)

        self.readings += 1
        bright, contrast = reg("BRIGHTNESS"), reg("CONTRAST") / 255
        up = max(0.0, (bright - 128) / 127)  # 0 at centre brightness, 1 at maximum
        if reg("COLOR_MODE") == 3:
            gain = reg("SRGB_CONT") / 200
        else:
            low = reg("CONT_MIN") / 140
            gain = ((1 - up) * reg("C_MAX_B_CENT") + up * reg("C_MAX_B_MAX")) / 160 * (low + (1 - low) * contrast)
        total = [0.0, 0.0, 0.0]
        for g, code, ((x, y), peak) in zip("RGB", self.display.pattern.rgb(), self.GUNS):
            bkg = (1 - up) * reg(f"{g}_BKG_B_CENT") + up * reg(f"{g}_BKG_B_MAX")
            bias = (bkg - 110) / 500 + (reg("G2") - self.G2) / 400 + (reg(f"BCF_{g}_CRCT") - 128) / 500
            beam = max(0.0, gain * code / 255 * reg(f"{g}_DRIVE") / 200 + 0.255 * up + bias)
            r = Reading.from_xyY(x, y, beam**2.3 * peak)
            for i, v in enumerate((r.X, r.Y, r.Z)):
                total[i] += v
        return Reading(*(v * self.rng.gauss(1, self.noise) for v in total))


class Presets(SimTransport):
    """Like the monitor: "color save" keeps the colors under the current preset, choosing a preset brings them back."""
    NAMES = ("R_DRIVE", "G_DRIVE", "B_DRIVE", "R_BKG_B_CENT", "R_BKG_B_MAX", "G_BKG_B_CENT", "G_BKG_B_MAX",
             "B_BKG_B_CENT", "B_BKG_B_MAX", "CONT_MIN", "C_MAX_B_CENT", "C_MAX_B_MAX")

    def __init__(self, md, start=None):
        self.kept = {}
        self.bus, self.mem = md.bus, {}
        self.where = {md.bus.by_name(n).handle: md.bus.registers[md.bus.by_name(n).handle] for n in self.NAMES}
        self.index = md.bus.registers[md.bus.by_name("COLOR_INDEX").handle]
        self.save = md.bus.registers[md.chassis.item("color_save")]
        super().__init__(md.bus, start)

    def send(self, pkt):
        super().send(pkt)
        hit = self._match(pkt)
        if not hit:
            return
        c, a, _, data = hit
        if (c.id, a) == (self.save.write_cmd, self.save.write_a):
            self.kept[self._read(self.index)] = {h: self._read(r) for h, r in self.where.items()}
        elif (c.id, a) == (self.index.write_cmd, self.index.write_a) and data[0] in self.kept:
            for h, v in self.kept[data[0]].items():
                self._keys(self.where[h], v)

    def _keys(self, r, value=None):
        space = self.bus.commands[r.write_cmd].send[2:4]
        key = next((k for k in self.mem if k[0] == space and k[1] == r.write_a), (space, r.write_a, 0))
        if value is not None:
            self.mem[key] = bytes([value])
        return self.mem.get(key, b"\0")

    def _read(self, r):
        return self._keys(r)[0]


class AgedTube(Cr1Colorimeter):
    """Full white draws too much current: it is held at `limit`, and sags further while that lasts."""
    limit, sag = 109.0, 0

    def measure(self):
        r = super().measure()
        self.sag = min(4, self.sag + 1) if r.Y > self.limit - 4 else max(0, self.sag - 1)
        k = min(1, (self.limit - self.sag) / max(r.Y, 1e-9))
        return Reading(r.X * k, r.Y * k, r.Z * k)


class Ui:
    """Presses OK on everything that is passed to the person, and remembers what that was."""

    def __init__(self):
        self.seen = []

    def action(self, s, values, info):
        self.seen.append(s.title)
        return "press", "OK"

    def confirm(self, text):
        return True

    confirm_restore = confirm


def test_every_model_loads():
    root = data_root()
    models = load_model_db(root)
    assert len(models) == 225
    for name in {m.mdl for m in models}:
        md = load_model(root, name)
        assert md.bus.registers and md.chassis.name


def test_p1130_is_recognised():
    crt = Display("X", (0, 0, 1, 1), 85, True, Edid("HWP12D3", "", "", 45, 2002, True, (40, 30)))
    assert session.choose_model(data_root(), None, crt).mdl_name == "9358.mdl"
    assert session.choose_model(data_root(), "CPD-G520", None).mdl_name == "3549.mdl"


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_real_white_balance(tmp_path, seed):
    md = load_model(data_root(), "9358")
    sim = SimTransport(md.bus)
    mon, display, ui, log = Monitor(sim, md.bus), SimDisplay(), Ui(), []
    col = Cr1Colorimeter(mon, display, seed=seed)
    human = session.HumanOperator(ui, display, colorimeter=col)
    op = AutoOperator(col, human, lambda *a: None, 0, log.append, lambda s: None)
    placed = []
    op.place = lambda: session.place_meter(placed.append, display, col, log.append, lambda s: None)
    session.calibrate(md, mon, [Procedure.load(md.procedure_path("cr1_wb"))], op, display, ui, log.append,
                      lambda s: None, tmp_path)
    assert ui.seen == ["Screen Size", "Warm-Up", "G2"], "\n".join(log)
    assert placed == [session.PLACE]  # asked once, after G2, and the check saw the screen
    assert sim.sent[0].hex() == "f10801f0010102ee"  # nothing is said before the handshake
    names = {n for n, _, _ in op.results}
    assert {"Cutoff Max (9300K)", "Drive (6500K)", "Cutoff Min (5000K)", "Cont Min (9300K)", "sRGB"} <= names
    assert all(t.met(r) for _, t, r in op.results)


AGED = {"BCF_R_CRCT": 112, "BCF_G_CRCT": 112, "BCF_B_CRCT": 80, "BCF_G2_CRCT": 119}  # as found on a real P1130


def run_wb(tmp_path, tube, seed=1, limit=None, start=None):
    md = load_model(data_root(), "9358")
    mon, display, ui, log = Monitor(Presets(md, start), md.bus), SimDisplay(), Ui(), []
    col = tube(mon, display, seed=seed)
    if limit:
        col.limit = limit
    op = AutoOperator(col, session.HumanOperator(ui, display, colorimeter=col), lambda *a: None, 0, log.append, lambda s: None)
    res = session.calibrate(md, mon, [Procedure.load(md.procedure_path("cr1_wb"))], op, display, ui, log.append,
                            lambda s: None, tmp_path)
    return ui, res, log


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_aged_tube_is_calibrated_a_little_dimmer(tmp_path, seed):
    ui, res, log = run_wb(tmp_path, AgedTube, seed)
    assert ui.seen == ["Screen Size", "Warm-Up", "G2"], "\n".join(log)
    assert all(t.met(r) for _, t, r in res.adjustments)
    assert len(res.notes) == 1 and res.notes[0].startswith("9300K") and "112" in res.notes[0]
    levels = {t.Y[0] for n, t, _ in res.adjustments if n == "Drive (9300K)"}
    assert len(levels) == 1 and 96 < levels.pop() < 106  # the same for each step at 9300K
    assert {t.Y[0] for n, t, _ in res.adjustments if n == "Drive (6500K)"} == {97}


def test_a_healthy_tube_gets_no_note(tmp_path):
    assert run_wb(tmp_path, Cr1Colorimeter)[1].notes == []


@pytest.mark.parametrize("limit", [109, 104, 100, 98, 97])
@pytest.mark.parametrize("seed", [1, 2])
def test_the_drive_is_never_run_up_against_the_limiter(tmp_path, monkeypatch, limit, seed):
    """On a real tube 104 went up to 255 like this, in vain."""
    written, real = [], Monitor.write

    def write(self, h, v, *a, **k):
        if self.name(h).strip() in ("C_MAX_B_MAX", "C_MAX_B_CENT"):
            written.append(v)
        return real(self, h, v, *a, **k)
    monkeypatch.setattr(Monitor, "write", write)
    ui, res, log = run_wb(tmp_path, AgedTube, seed, limit)
    assert res.faults == [], res.faults
    assert ui.seen == ["Screen Size", "Warm-Up", "G2"], "\n".join(log[-80:])
    healthy = 168  # what it takes without a limiter
    assert max(written) < healthy * 1.25, max(written)


def test_a_very_weak_tube_is_left_to_the_person(tmp_path):
    ui, res, _ = run_wb(tmp_path, AgedTube, limit=75)
    assert "Drive (9300K)" in ui.seen


class DarkTube(Cr1Colorimeter):
    G2 = 140  # needs far more than the 100 that the person leaves it at


def test_corrections_for_age_do_not_spoil_the_result(tmp_path):
    ui, res, log = run_wb(tmp_path, Cr1Colorimeter, start=AGED)
    assert res.faults == [] and [c.preset for c in res.checks] == ["9300K", "6500K", "5000K"], "\n".join(log)
    assert all(c.black.Y < 0.05 for c in res.checks), [str(c) for c in res.checks]


def test_the_final_check_catches_what_sony_does(tmp_path, monkeypatch):
    from easydas.procedure import Runner
    monkeypatch.setattr(Runner, "_corrections", lambda self, prc: {})  # as in the original
    _, res, _ = run_wb(tmp_path, Cr1Colorimeter, start=AGED)
    assert res.faults and any("white has" in f or "black glows" in f for f in res.faults), [str(c) for c in res.checks]


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_black_level_is_set_with_the_colorimeter(tmp_path, seed):
    ui, res, log = run_wb(tmp_path, DarkTube, seed)
    assert ui.seen == ["Screen Size", "Warm-Up", "G2"], "\n".join(log)  # not asked again
    assert any("Doing the colors again" in x for x in log)
    assert res.faults == [], (res.faults, log[-60:])
    white = res.curve.white
    assert all(abs(got / want - 1) < 0.12 for lv, want, got, _ in res.curve.checks if want > 0.1), res.curve.checks
    assert white > 85 and res.curve.luts[0][0] == 0 and res.curve.luts[0][10] > 20 / 255  # the shadows are lifted
    assert all(t.met(r) for _, t, r in res.adjustments)


def test_saved_picture_sizes_survive(tmp_path):
    """All Reset erases them. Pretend that it does, and look at them afterwards."""
    md = load_model(data_root(), "9358")
    sim = SimTransport(md.bus)
    mon = Monitor(sim, md.bus, allow_writes=True)
    size = next(h for h, r in md.bus.registers.items() if r.name.strip() == "UMT_H Size")
    for row in range(30):
        mon.write(size, 100 + row, row)
    real = sim.send

    def send(pkt):
        real(pkt)
        hit = sim._match(pkt)
        if hit and hit[0].id == 4 and hit[1] == 16:  # All Reset
            for k in sim.mem:
                if len(sim.mem[k]) == 12:
                    sim.mem[k] = b"\xff" * 12
    sim.send = send
    display, ui = SimDisplay(), Ui()
    col = Cr1Colorimeter(mon, display)
    mon.allow_writes = False
    op = AutoOperator(col, session.HumanOperator(ui, display, colorimeter=col), lambda *a: None, 0, lambda s: None, lambda s: None)
    log = []
    session.calibrate(md, mon, [Procedure.load(md.procedure_path("cr1_wb"))], op, display, ui, log.append, lambda s: None, tmp_path)
    assert [mon.read(size, row) for row in range(30)] == [100 + row for row in range(30)]
    assert any("sizes and positions are back" in x for x in log)
