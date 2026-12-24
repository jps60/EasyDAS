"""More than one monitor: which one is meant, and which curve belongs to it."""
import json

import pytest

from easydas import curve, displays
from easydas.displays import Display, Edid, find_crt, likely


def mon(id_="SNY0350", name="", serial="", port="p1", analog=True, device="D1"):
    return Display(device, (0, 0, 1, 1), 85, False, Edid(id_, name, serial, 1, 2001, analog, (40, 30)), port)


NAMES = ["P1130", "GDM-F520", "P780", "E1"]


def test_which_are_likely():
    assert likely(mon()) and likely(mon("HWP12D3")) and likely(mon("DELA0A1", "DELL P1130"), NAMES)
    assert not likely(mon("DELA0A1", "DELL P1130")) and not likely(mon("DELA0A1", "DELL P11"), NAMES)
    assert not likely(mon(analog=False)) and not likely(mon("SNY1234", "SDM-X52")) and not likely(Display("D", (0, 0, 1, 1), 60, True, None))


def test_two_crts_are_not_guessed_between():
    a, b = mon(serial="1"), mon(serial="2", port="p2", device="D2")
    assert find_crt([a]) is a and find_crt([a, b]) is None
    assert find_crt([a, b], b.key) is b
    moved = mon(serial="2", port="p9", device="D3")
    assert find_crt([a, moved], b.key) is moved  # another connector


def test_two_of_the_same_without_serial_numbers():
    a, b = mon("HWP12D3"), mon("HWP12D3", port="p2", device="D2")
    assert find_crt([a, b], b.key) is b and find_crt([a, b], "HWP12D3||p7") is None


def test_any_monitor_can_be_chosen():
    hidden = Display("D", (0, 0, 1, 1), 85, False, None, "p5")  # an adapter without EDID
    assert find_crt([mon(), hidden], hidden.key) is hidden


def made(level, d):
    return curve.describe(curve.Curve([[level] * 256] * 3, "sRGB", 90.0), d)


@pytest.fixture
def card(monkeypatch):
    seen = {}
    monkeypatch.setattr(curve, "load", lambda device, luts: seen.__setitem__(device, luts[0][5]) or True)
    monkeypatch.setattr(curve.sys, "platform", "win32")
    return seen


@pytest.mark.parametrize("serials", [("1", "2"), ("", "")])
def test_each_crt_has_its_own_curve(card, monkeypatch, serials):
    a, b = mon(serial=serials[0]), mon(serial=serials[1], port="p2", device="D2")
    monkeypatch.setattr(displays, "list_displays", lambda: [a, b])
    for d, level in ((a, 0.1), (b, 0.2)):
        curve.use(d)
        curve.adopt(made(level, d))
    curve.apply_now()
    assert card == {"D1": 0.1, "D2": 0.2}
    curve.switch(False)
    assert card["D2"] == pytest.approx(5 / 255) and not curve.active()["on"]
    curve.apply_now()
    assert card["D1"] == 0.1 and card["D2"] == pytest.approx(5 / 255)
    curve.adopt(None)
    assert curve.active() is None
    curve.use(a)
    assert curve.active()["luts"][0][5] == 0.1


def test_a_curve_from_before_there_were_several(card, monkeypatch):
    a = mon("HWP12D3", serial="77")
    monkeypatch.setattr(displays, "list_displays", lambda: [a])
    curve.FOLDER.mkdir(parents=True)
    (curve.FOLDER / "active.json").write_text(json.dumps({**made(0.3, None), "monitor": ["HWP12D3", ""]}))
    curve.use(a)
    curve.apply_now()
    assert curve.active() and card == {"D1": 0.3}
    curve.adopt(made(0.4, a))
    assert len(list(curve.FOLDER.glob("active*.json"))) == 1 and curve.active()["luts"][0][5] == 0.4


def test_a_monitor_without_a_curve_is_left_alone(card, monkeypatch):
    a, lcd = mon(), mon("GSM1111", analog=False, port="p2", device="D2")
    monkeypatch.setattr(displays, "list_displays", lambda: [a, lcd])
    curve.use(a)
    curve.adopt(made(0.1, a))
    assert "D2" not in card
