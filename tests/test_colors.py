"""Holding off whatever changes the colors, without touching this PC's settings."""
import json

import sys

import pytest

from easydas import colors, session
from easydas.procedure import Cancelled

ON = bytes.fromhex("43420100 0a020100 2a06 90ddb1d906 2a2b0e 12 43420100 1000 c614a6959 6cea1e8e4ee01 00000000".replace(" ", ""))


windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows' own settings")


def test_night_light_data():
    assert colors._parse_night(ON) is True and colors._parse_night(b"something else entirely, and long") is None
    assert colors._parse_night(ON[:23] + ON[25:]) is False


@pytest.fixture
def pc(tmp_path, monkeypatch):
    class Pc:
        night, amd, apps = False, {1: (0, 0), 4: (130, 100)}, []
    pc = Pc()

    def amd_set(device, values):
        pc.amd = {k: (values.get(k, now), d) for k, (now, d) in pc.amd.items()}
        return True
    for name, f in dict(night_light=lambda: pc.night, amd_settings=lambda d: pc.amd, amd_set=amd_set, color_filter=lambda: False,
                        hdr_on=lambda d: False, running_apps=lambda: pc.apps, video_card=lambda d: "AMD Radeon").items():
        monkeypatch.setattr(colors, name, f)
    monkeypatch.setattr(colors, "NOTE", tmp_path / "note.json")
    return pc


@windows
def test_neutral(pc):
    with colors.neutral("X", lambda s: None) as hold:
        assert hold() == [] and pc.amd[4] == (100, 100)
        assert json.loads(colors.NOTE.read_text())["amd"] == {"4": 130}
        pc.night = True  # its schedule turns it on in the middle: only the person can really turn it off
        assert [f.name for f in hold()] == ["Night light"]
    assert pc.amd[4] == (130, 100) and not colors.NOTE.exists()


def test_put_back_after_a_crash(pc):
    colors.NOTE.write_text(json.dumps({"device": "X", "amd": {"4": 130}}))
    pc.amd = {4: (100, 100)}
    colors.put_back(lambda s: None)
    assert pc.amd[4] == (130, 100) and not colors.NOTE.exists()


@windows
def test_programs_have_to_be_closed_by_hand(pc):
    pc.apps = ["f.lux"]
    asked = []

    class Ui:
        def confirm(self, text):
            asked.append(text)
            pc.apps = [] if len(asked) == 1 else pc.apps
            return len(asked) == 1
    with colors.neutral("X", lambda s: None) as hold:
        look = session.color_guard(hold, Ui(), every=0)
        look()
        assert len(asked) == 1 and "f.lux" in asked[0]
        pc.apps = ["f.lux"]
        with pytest.raises(Cancelled):
            look()
