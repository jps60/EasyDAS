"""More than one monitor: which one is meant, and which curve belongs to it."""
import json
import time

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


def test_names_are_held_until_let_go():
    import subprocess
    import sys

    from easydas import locks
    name = "EasyDAS-test-lock"
    p = subprocess.Popen([sys.executable, "-c", f"from easydas import locks; h = locks.hold({name!r}); print(bool(h), flush=True); input()"],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "True" and locks.held(name) and locks.hold(name) is None
    p.kill()
    p.stdin.close()  # in a virtual environment on Windows, only a launcher was killed: this ends the real one
    p.wait()
    for _ in range(50):
        if not locks.held(name):
            break
        time.sleep(0.1)
    assert not locks.held(name) and locks.hold(name)


@pytest.mark.parametrize("system", ["linux", "darwin"])
def test_what_starts_at_login(tmp_path, monkeypatch, system):
    import plistlib
    import shlex
    monkeypatch.setattr(curve.sys, "platform", system)
    text = curve._login_text(["/home/a b/EasyDAS", "curve", "watch"])
    got = (plistlib.loads(text.encode())["ProgramArguments"] if system == "darwin" else
           shlex.split(next(x for x in text.splitlines() if x.startswith("Exec="))[5:]))
    assert got == ["/home/a b/EasyDAS", "curve", "watch"]


def test_xrandr_list():
    if __import__("sys").platform != "linux":
        pytest.skip("X11")
    from easydas import x11
    text = """Screen 0: minimum 320 x 200
VGA-1 connected primary 1600x1200+0+0 (normal left inverted) 388mm x 291mm
   1600x1200     85.00*+  75.00
   1024x768      85.00    60.00
DP-1 connected 2560x1440+1600+0
   2560x1440     59.95*+
"""
    assert x11._listed(text, "VGA-1") == [(1600, 1200, "85.00", True), (1600, 1200, "75.00", False), (1024, 768, "85.00", False),
                                          (1024, 768, "60.00", False)]


def test_the_screens_of_this_machine():
    found = displays.list_displays()
    assert found and all(d.rect[2] > 0 for d in found)
    assert displays.current_rect(found[0].device) == found[0].rect
    with displays.keep_awake():
        pass


def test_a_colorimeter_that_keeps_misreading():
    from easydas.colorimeters import ColorimeterError
    from easydas.colorimeters.argyll import Argyll
    a = Argyll(prompt=lambda t: pytest.fail("the person cannot help with this"), timeout=2)
    a._key = lambda k: setattr(a, "_buf", a._buf + "Got 'Misread' error. Hit Esc or Q to give up, any other key to retry:")
    a._key(" ")
    with pytest.raises(ColorimeterError, match="(?i)misread"):
        a._until_ready()


def test_a_backup_goes_back_in_its_own_video_mode(tmp_path, monkeypatch):
    from easydas import session
    crt, did = Display("D1", (0, 0, 1024, 768), 85, True, None, "p"), []
    monkeypatch.setattr(displays, "list_displays", lambda: [crt])
    monkeypatch.setattr(displays, "set_mode", lambda *a: did.append(a) or a[1] != 1)
    monkeypatch.setattr(displays, "restore_mode", lambda d: did.append("back"))
    curve.use(crt)
    said = []
    for mode, want in (([1024, 768, 85], []), (None, []), ([1440, 1080, 90], [("D1", 1440, 1080, 90), "here", "back"]),
                       ([1, 1, 1], [("D1", 1, 1, 1), "here"])):
        did.clear()
        (tmp_path / "b.json").write_text(json.dumps({"mode": mode}))
        with session.mode_of(tmp_path / "b.json", said.append, lambda s: None):
            if want:
                did.append("here")
        assert did == want
    assert "may need adjusting" in said[-1]
