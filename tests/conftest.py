"""No test may touch this PC: not its video card, not what starts at login, not its sound."""
import pytest

from easydas import ai, chime, crash, curve, importer


@pytest.fixture(autouse=True)
def leave_this_pc_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(curve, "FOLDER", tmp_path / "curves")
    monkeypatch.setattr(importer, "STORE", tmp_path / "no-windas.zip")  # whatever is imported here, the tests must do without
    monkeypatch.setattr(curve, "autostart", lambda on: None)
    monkeypatch.setattr(curve, "start_watching", lambda: None)
    monkeypatch.setattr(curve, "load", lambda device, luts: True)
    monkeypatch.setattr(crash, "_folder", tmp_path)
    monkeypatch.setattr(ai, "HOME", tmp_path / "home")
    monkeypatch.setattr(curve, "_who", None)
    monkeypatch.setattr(crash, "_state", {})
    monkeypatch.setattr(chime, "play", lambda name: None)
