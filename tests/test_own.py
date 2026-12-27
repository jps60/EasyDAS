"""The monitors that EasyDAS knows by itself: tables, recipes, backups, and whole calibrations of make-believe monitors."""
import json

import pytest
from pretend import Person, PretendMonitor, Tube

from easydas import EasyDasError, backup, own, session
from easydas.autocal import AutoOperator
from easydas.displays import Display, Edid
from easydas.ecs import CommError, connect
from easydas.sim import SimDisplay

FAMILIES = {}
for _m, _v in own.table("models").items():
    FAMILIES.setdefault(_v[0].rsplit("-", 1)[0], _m)
VARIANTS = {}
for _m, _v in own.table("models").items():
    VARIANTS.setdefault(_v[0], _m)
quiet = dict(log=lambda s: None, sleep=lambda s: None)


def test_every_model_loads_and_has_a_recipe():
    for variant, model in VARIANTS.items():
        md = own.load(model)
        recipe = md.load_procedure(variant)
        assert recipe.check(md) == [], variant
        assert recipe.rest.get("contrast") and recipe.rest.get("brightness"), variant
        assert session.white_balance(md) == variant
    assert len(own.models()) > 380


def test_models_are_found_by_any_spelling():
    assert own.load("gdm-fw900").family == "G1W" and own.load("P1130").family == "CR1"
    with pytest.raises(EasyDasError, match="does not know"):
        own.load("GDM-1")


def test_nothing_of_the_table_is_left_unused_or_doubled():
    for family, facts in own.table("chassis").items():
        assert family in FAMILIES, family
        if not facts.get("learn"):
            places = [tuple(e[:2] + e[4:]) for e in facts["roles"].values()]
            assert len(places) == len(set(places)), family
            assert all(e[2] <= e[3] for e in facts["roles"].values()), family


@pytest.mark.parametrize("family", list(FAMILIES))
def test_backup_and_restore(family, tmp_path):
    md = own.load(FAMILIES[family])
    m = PretendMonitor(md)
    if md.has("preset_count"):
        m.set(preset_count=max(2, min(md.facts["presets"]) + 1))  # fewer presets in use than there is room for
    mon = md.open(m, True)
    mon.sleep = lambda s: None
    connect(mon, md.chassis, lambda s: None)
    assert backup.save_registers(mon, md, tmp_path / "b.json") == []
    before = json.dumps(m.everything())
    assert backup.save_registers(mon, md, tmp_path / "again.json") == [] and json.dumps(m.everything()) == before  # looking leaves no trace
    changed = 0
    keep = {m._where(md.roles[r]) for r in ("preset", "preset_count", "control1", "control2", "keys", "modes", "keypad", "power") if md.has(r)}
    for k in list(m.mem):
        if k not in keep and k not in m.inside:
            m.mem[k] = (m.mem[k] + 7) % 128
            changed += 1
    skipped = sum(f < 0 for b in md.blocks for f in b.flags)
    r = backup.restore_registers(mon, md, tmp_path / "b.json", True, lambda s: None, lambda s: None)
    assert not r.left and r.changed > 10 and changed
    now = json.dumps(m.everything())
    assert now == before or skipped, family


def test_backups_of_the_first_versions_still_fit(tmp_path):
    """They called the settings of a CR1 by other numbers: 0D00 was the black level, 1128 the contrast."""
    md = own.load("P1130")
    mon = md.open(None)
    doc = {"format": "windas-registers-2", "chassis": "CR1", "cells": [{"reg": "0D00", "row": None, "data": "80"}, {"reg": "1128", "row": None, "data": "FF"}]}
    (tmp_path / "old.json").write_text(json.dumps(doc))
    got, whole = backup._wanted(mon, md, tmp_path / "old.json")
    assert whole and got == {mon.cell_key(md.role("screen"), None): b"\x80", mon.cell_key(md.role("contrast"), None): b"\xff"}
    doc["cells"][0]["reg"] = "7777"
    (tmp_path / "old.json").write_text(json.dumps(doc))
    with pytest.raises(EasyDasError, match="early version"):
        backup._wanted(mon, md, tmp_path / "old.json")


def run(model, folder, person=None, monitor=None, shown=None, log=lambda s: None, tone="sRGB"):
    md = own.load(model)
    m, display, person = monitor or PretendMonitor(md), SimDisplay(), person or Person()
    tube = Tube(shown or m, display)
    mon = md.open(m)
    mon.sleep = lambda s: None
    op = AutoOperator(tube, session.HumanOperator(person, display), lambda *a: None, 0, log, sleep=lambda s: None)
    op.tone = tone
    recipe = md.load_procedure(md.variant)
    return session.calibrate(md, mon, [recipe], op, display, person, log, sleep=lambda s: None, backup_folder=folder), person, m, tube


@pytest.mark.parametrize("variant", list(VARIANTS))
def test_whole_white_balance(variant, tmp_path, monkeypatch):
    monkeypatch.setattr(own.time, "sleep", lambda s: None)
    res, person, m, tube = run(VARIANTS[variant], tmp_path)
    assert res.adjustments and "save.service" in m.saves and not session.unfinished(tmp_path)
    assert all(t.met(r) for _, t, r in res.adjustments[-3:]) or person.asked


def test_the_wrong_model_is_noticed_before_anything_is_written(tmp_path):
    md = own.load("CPD-200SF")
    m = PretendMonitor(md)
    m.missing = {md.role("light.low") & 0xFF}
    before = dict(m.mem)
    with pytest.raises(EasyDasError, match="probably not the model"):
        run("CPD-200SF", tmp_path, monitor=m)
    assert {k: m.mem[k] for k in before} == before and not session.unfinished(tmp_path) and m.saves == []


@pytest.mark.parametrize("model", ["P1130", "GDM-FW900", "CPD-200SF"])
def test_stopping_puts_all_back(model, tmp_path, monkeypatch):
    monkeypatch.setattr(own.time, "sleep", lambda s: None)

    class Quits(Person):
        def action(self, s, values, info):
            return "press", "CANCEL"
    md = own.load(model)
    m, person = PretendMonitor(md), Quits()
    mon = md.open(m)
    mon.sleep = lambda s: None
    connect(mon, md.chassis, lambda s: None)
    backup.save_registers(mon, md, tmp_path / "first.json")
    with pytest.raises(EasyDasError, match="cancel"):
        run(model, tmp_path / "b", person, m)
    connect(mon, md.chassis, lambda s: None)
    backup.save_registers(mon, md, tmp_path / "now.json")
    a, b = (json.loads((tmp_path / f"{n}.json").read_text())["cells"] for n in ("first", "now"))
    # The buttons and the memory for modes are on afterwards, whatever this monitor made of them before.
    switches = {f"{md.bus.registers[md.role(r)].write_a:02X}" for r in ("keys", "modes")}
    assert person.asked_back == 1 and [c for c, d in zip(a, b) if c["data"] != d["data"] and c["reg"][2:] not in switches] == []


def test_a_cable_in_another_monitor(tmp_path, monkeypatch):
    monkeypatch.setattr(own.time, "sleep", lambda s: None)
    with pytest.raises(EasyDasError, match="does not seem to be the one"):
        run("CPD-200SF", tmp_path, shown=PretendMonitor(own.load("CPD-200SF"), seed=9))


def test_silence_before_the_greeting():
    md = own.load("CPD-200SF")
    with pytest.raises(CommError):
        md.open(PretendMonitor(md)).read(md.role("contrast"))
    assert "contrast 200" in session.say_hello(PretendMonitor(md), md)


@pytest.mark.parametrize("model", ["P1130", "GDM-FW900", "GDM-500PS", "CPD-G200", "CPD-200SF"])
def test_looking_does_not_lock_the_buttons(model, tmp_path):
    md = own.load(model)
    m = PretendMonitor(md)
    before = m.role("keys")
    mon = md.open(m)
    connect(mon, md.chassis, lambda s: None)
    backup.save_registers(mon, md, tmp_path / "x.json")
    assert m.role("keys") == before and m.saves == []


@pytest.mark.parametrize("model", ["GDM-500PS", "GDM-FW900", "CPD-G500", "GDM-F500", "P1130"])
def test_the_black_level_is_the_screen_register(model, tmp_path, monkeypatch):
    """Some chassis have a second setting by eye, of the green gun. It is asked once, and is never taken for the black level."""
    monkeypatch.setattr(own.time, "sleep", lambda s: None)
    seen, real = [], AutoOperator._aim_g2
    monkeypatch.setattr(AutoOperator, "_aim_g2", lambda self, runner, reg, *a: seen.append(reg) or real(self, runner, reg, *a))
    md = own.load(model)
    _, person, *_ = run(model, tmp_path)
    assert set(seen) <= {md.role("screen")}
    asked = [title for title, *_ in person.asked]
    assert asked[0] == "Black level" and asked.count("Black level") == 1 and asked.count("Darkest green") == (model != "P1130")


def test_a_glitch_while_looking_at_presets_does_not_leave_another_one_chosen(tmp_path):
    md = own.load("CPD-200SF")
    m = PretendMonitor(md)
    mon = md.open(m)
    mon.sleep = lambda s: None
    connect(mon, md.chassis, lambda s: None)
    before, real, count = m.role("preset"), m.send, [0]

    def send(p):
        count[0] += 1
        real(p)
        if 30 < count[0] < 38:
            m.out = b""  # the cable has a bad moment, longer than one message is repeated
    m.send = send
    try:
        backup.save_registers(mon, md, tmp_path / "x.json")
    except EasyDasError:
        pass
    assert m.role("preset") == before


def test_another_variant_than_the_monitor_says():
    crt = Display("X", (0, 0, 1, 1), 85, True, Edid("SNY0000", "CPD-G420", "", 45, 2002, True, (36, 27)))
    assert "says that it is" in session.says_otherwise(own.load("CPD-G520"), crt)
    assert session.says_otherwise(own.load("CPD-G420"), crt) == session.says_otherwise(own.load("CPD-G520"), None) == ""


def test_a_dim_white_is_not_called_good():
    from easydas.autocal import Check, Target
    from easydas.colorimeters import Reading
    t = Target((0.313, 0.005), (0.329, 0.005), (100, 2))
    dim, fine = (Check("6500K", Reading.from_xyY(0.313, 0.329, Y), Reading(0, 0, 0), t).faults for Y in (50, 95))
    assert "dim" in dim[0] and fine == []


def test_what_the_monitor_notes_by_itself_is_not_restored(tmp_path):
    """Seen on a real P1130: the number of the signal in use changes by itself, and the beam current results go when it is turned off."""
    md = own.load("P1130")
    m = PretendMonitor(md)
    mon = md.open(m, True)
    connect(mon, md.chassis, lambda s: None)
    backup.save_registers(mon, md, tmp_path / "b.json")
    own_notes = [h for h, r in md.bus.registers.items() if r.name in ("settings 5 21", "settings, wide 8", "settings, wide 16")]
    assert len(own_notes) == 3
    for h in own_notes:
        mon.write(h, mon.read(h) ^ 1)
    r = backup.restore_registers(mon, md, tmp_path / "b.json", True, **quiet)
    assert not r.changed and not r.left


def test_what_could_not_be_read_is_told_at_a_restore(tmp_path):
    md = own.load("P1130")
    m = PretendMonitor(md)
    mon = md.open(m, True)
    connect(mon, md.chassis, lambda s: None)
    backup.save_registers(mon, md, tmp_path / "x.json")
    doc = json.loads((tmp_path / "x.json").read_text())
    doc["missing"] = [f"{doc['cells'].pop()['reg']} x: refused"]
    (tmp_path / "x.json").write_text(json.dumps(doc))
    assert "1 could not be read" in str(backup.restore_registers(mon, md, tmp_path / "x.json", log=lambda s: None, sleep=lambda s: None))
