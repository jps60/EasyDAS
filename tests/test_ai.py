"""The assistant's side: what it may and may not do, on a simulated monitor."""
import functools
import io
import json
import time

import pytest
import test_cr1

from easydas import EasyDasError, ai, backup, colorimeters, colors, displays, own, session
from easydas.displays import Display, Edid
from easydas.ecs import Monitor
from easydas.sim import SimDisplay

CRT = Display("X", (0, 0, 1, 1), 85, True, Edid("HWP12D3", "", "", 45, 2002, True, (40, 30)), "p1")

PICTURE = {"screen": 150, "contrast": 255, "brightness": 128, "gain.r": 200, "gain.g": 200, "gain.b": 200, "light.low": 150,
           "light.high": 100, "light.dim": 40, "bias.r.low": 110, "bias.g.low": 110, "bias.b.low": 110}


class Window(SimDisplay):
    flat = True

    def close(self): ...


@pytest.fixture
def rig(tmp_path, monkeypatch):
    md = own.load("P1130")
    sim, screen = test_cr1.Presets(md, {**test_cr1.AGED, **PICTURE}), Window()
    ai.HOME.mkdir()
    (ai.HOME / "settings.json").write_text(json.dumps({"port": "COM9"}))
    monkeypatch.setattr(backup, "FOLDER", tmp_path / "backups")
    monkeypatch.setattr(displays, "list_displays", lambda: [CRT])
    monkeypatch.setattr(displays, "restore_mode", lambda d: None)
    monkeypatch.setattr(displays, "set_mode", lambda *a: True)
    monkeypatch.setattr(displays, "current_rect", lambda d: CRT.rect)
    monkeypatch.setattr(colors, "check", lambda d: [])
    monkeypatch.setattr(colors, "NOTE", tmp_path / "note.json")
    monkeypatch.setattr(ai, "SerialTransport", lambda p: sim)
    monkeypatch.setattr(ai, "PatternWindow", lambda *a: screen)
    monkeypatch.setattr(ai.time, "sleep", lambda s: None)
    monkeypatch.setattr(colorimeters, "create", lambda *a, **k: test_cr1.DarkTube(Monitor(sim, md.bus), screen))
    quick = dict(sleep=lambda s: None)  # a real CRT needs time to settle, this one does not
    monkeypatch.setattr(ai, "AutoOperator", functools.partial(ai.AutoOperator, settle=0, **quick))
    monkeypatch.setattr(session, "calibrate", functools.partial(session.calibrate, **quick))
    monkeypatch.setattr(session, "place_meter", functools.partial(session.place_meter, **quick))
    a = ai.Assistant()
    a.sim, a.regs = sim, lambda n: Monitor(sim, md.bus).read(md.bus.by_name(n).handle)
    yield a
    a.before = None
    a.close()


def test_looking_needs_no_permission(rig):
    assert rig.call("status", {})["crt"] == "HP P1130"
    got = rig.call("read_settings", {"names": ["screen", "limit.stop"]})
    assert got["screen"]["can_be_written"] and not got["limit.stop"]["can_be_written"]
    r = rig.call("measure", {"colors": [[255, 255, 255], [0, 0, 0]]})["readings"]
    assert r[0]["cd_m2"] > 20 > r[1]["cd_m2"]


@pytest.mark.parametrize("tool, args", [("write_settings", {"settings": {"screen": 120}}), ("save", {}), ("calibrate", {}),
                                        ("restore_backup", {"file": "x"}), ("undo", {}), ("switch_curve", {"on": True})])
def test_changing_needs_the_persons_switch(rig, tool, args):
    before = rig.regs("screen")
    with pytest.raises(EasyDasError, match="has not allowed"):
        rig.call(tool, args)
    assert rig.regs("screen") == before and not backup.FOLDER.exists()


def test_the_switch_goes_off_by_itself(rig, monkeypatch):
    ai.allow("save")
    assert ai.allowed() == "save"
    now = time.time()
    monkeypatch.setattr(ai.time, "time", lambda: now + ai.HOURS * 3600 + 1)
    assert ai.allowed() is None


@pytest.mark.parametrize("bad", ['{"level": "save", "until": 99999999999}', '{"level": "all", "until": 1}', "junk", "[]"])
def test_a_forged_switch_does_not_last_forever(rig, bad):
    ai._switch().write_text(bad)
    assert ai.allowed() is None


@pytest.mark.parametrize("settings", [{"limit.stop": 255}, {"limit.normal": 200}, {"screen": 256}, {"screen": -1}, {"screen": "9"}, {"screen": True},
                                      {"screen": 120, "limit.warm": 1}, {"NOPE": 1}, {}])
def test_what_is_never_written(rig, settings):
    ai.allow("save")
    before = dict(rig.sim.mem)
    with pytest.raises(EasyDasError):
        rig.call("write_settings", {"settings": settings})
    assert rig.sim.mem == before  # not even the first of two


def test_no_protection_is_writable_on_any_model():
    for model in {v[0]: m for m, v in own.table("models").items()}.values():
        can = ai.Assistant()._writable(own.load(model))
        assert can and not [n for n in can if n.startswith(("limit.stop", "limit.normal", "aging", "control", "power", "do.", "save."))], model


def test_changes_are_undone_when_the_assistant_goes_away(rig):
    ai.allow("try")
    before = rig.regs("screen")
    got = rig.call("write_settings", {"settings": {"screen": before + 5}})
    assert got["screen"] == {"was": before, "is": before + 5} and session.marker().exists()
    with pytest.raises(EasyDasError, match="has not allowed"):
        rig.call("save", {})
    rig.close()
    assert rig.regs("screen") == before and not session.marker().exists()


def test_saved_changes_stay(rig):
    ai.allow("save")
    before = rig.regs("screen")
    rig.call("write_settings", {"settings": {"screen": before + 5}})
    rig.call("save", {})
    rig.close()
    assert rig.regs("screen") == before + 5


@pytest.mark.parametrize("g2", [90, 110, 150, 185])
def test_a_whole_calibration_alone(rig, g2):
    """The reset leaves the black level far too low, and nobody is there to raise it. This tube needs about 125."""
    mon = Monitor(rig.sim, rig._md().bus, True)
    mon.write(mon.bus.by_name("screen").handle, 150)
    real = rig.sim.send

    def send(pkt):
        real(pkt)
        hit = rig.sim._match(pkt)
        if hit and hit[0].name == "do.reset":
            r = mon.reg(mon.bus.by_name("screen").handle)
            rig.sim._keys(r, g2)
    rig.sim.send = send
    ai.allow("save")
    assert rig.call("calibrate", {})["started"] == "CR1-1"
    with pytest.raises(EasyDasError, match="is running"):
        rig.call("read_settings", {})
    rig.job.join(120)
    got = rig.call("job", {"lines": 5})["result"]
    assert got["finished"] and got["good"], (got, rig.job_log[-40:])
    assert [p["preset"] for p in got["presets"]] == ["9300K", "6500K", "5000K"]


def test_stopping_puts_all_back(rig):
    ai.allow("save")
    before = rig.regs("gain.r"), rig.regs("aging.r")
    real = rig.log

    def log(text):
        real(text)
        if "White, 6500K" in text:
            ai.allow(None)  # the person has had enough
    rig.log = log
    rig.call("calibrate", {})
    rig.job.join(120)
    assert not rig.job_result["finished"] and "back" in rig.job_result["monitor"]
    assert (rig.regs("gain.r"), rig.regs("aging.r")) == before


def test_colorimeter_not_on_the_screen(rig, monkeypatch):
    class Desk(test_cr1.Cr1Colorimeter):
        def measure(self):
            return test_cr1.Reading(0.1, 0.1, 0.1)
    monkeypatch.setattr(colorimeters, "create", lambda *a, **k: Desk(None, None))
    ai.allow("save")
    before = dict(rig.sim.mem)
    rig.call("calibrate", {})
    rig.job.join(60)
    assert "does not see" in rig.job_result["error"] and rig.sim.mem == before


def test_the_cable_is_in_another_monitor(tmp_path):
    """The picture is on one CRT, and the service cable goes to its neighbour."""
    md = own.load("P1130")
    other = test_cr1.Presets(md, test_cr1.AGED)

    class Neighbour(test_cr1.Cr1Colorimeter):
        def __init__(self, mon, display, seed):
            super().__init__(Monitor(other, md.bus), display, seed=seed)
    with pytest.raises(EasyDasError, match="Check which monitor the cable goes to"):
        test_cr1.run_wb(tmp_path, Neighbour)


def talk(*msgs):
    out = io.StringIO()
    ai.serve(io.StringIO("".join((m if isinstance(m, str) else json.dumps({"jsonrpc": "2.0", **m})) + "\n" for m in msgs)), out)
    return [json.loads(x) for x in out.getvalue().splitlines()]


def test_the_protocol(rig):
    got = talk({"id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
               {"method": "notifications/initialized"}, {"id": 2, "method": "tools/list"}, "not json", {"id": 3, "method": "nope"},
               {"id": 4, "method": "tools/call", "params": {"name": "save", "arguments": {}}},
               {"id": 5, "method": "tools/call", "params": {"name": "read_settings", "arguments": {"names": ["screen"]}}},
               {"id": 6, "method": "tools/call", "params": {"name": "read_settings", "arguments": {"wrong": 1}}},
               {"id": 7, "method": "ping"})
    assert got[0]["result"]["protocolVersion"] == "2024-11-05" and got[0]["result"]["serverInfo"]["name"] == "easydas"
    assert {t["name"] for t in got[1]["result"]["tools"]} == set(ai.TOOLS)
    assert got[2]["error"]["code"] == -32700 and got[3]["error"]["code"] == -32601
    assert got[4]["result"]["isError"] and "not allowed" in got[4]["result"]["content"][0]["text"]
    assert not got[5]["result"]["isError"] and "value" in got[5]["result"]["content"][0]["text"]
    assert got[6]["result"]["isError"] and got[7]["result"] == {} and len(got) == 8


def test_a_known_black_level_is_used(rig):
    ai.allow("save")
    with pytest.raises(EasyDasError, match="40 to 220"):
        rig.call("calibrate", {"g2": 5})
    rig.call("calibrate", {"g2": 121})
    rig.job.join(120)
    assert rig.job_result["good"] and any("black level 121, as given" in x for x in rig.job_log), rig.job_result


def test_the_video_mode_goes_back_before_the_settings(rig, monkeypatch):
    """The monitor keeps a size for each mode. Put back in the wrong one, they get mixed up."""
    order, real = [], backup.restore_registers
    monkeypatch.setattr(displays, "restore_mode", lambda d: order.append("mode"))
    monkeypatch.setattr(backup, "restore_registers", lambda *a, **k: order.append("settings") or real(*a, **k))
    ai.allow("save")
    rig.stopping.is_set = lambda: any("White, 9300K" in x for x in rig.job_log)
    rig.call("calibrate", {"g2": 125})
    rig.job.join(60)
    assert "back" in rig.job_result["monitor"] and order[:2] == ["mode", "settings"]
