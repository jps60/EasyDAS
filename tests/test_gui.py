"""Drives the real window against the simulated monitor."""
import functools
import gc
import threading
import time
import tkinter as tk

import pytest

from easydas import autocal, chime, colorimeters, colors, displays, gui, guide, own, session
from easydas.colorimeters import Reading
from easydas.datafiles import load_model
from easydas.ecs import Monitor
from easydas.patterns import Pattern
from easydas.procedure import Cancelled
from easydas.sim import START, SimColorimeter, SimDisplay, SimTransport, build_demo

CRT = displays.Display("X", (0, 0, 640, 480), 85, True,
                       displays.Edid("HWP12D3", "", "", 45, 2002, True, (40, 30)))


PAUSE = threading.Event()


class Screen(SimDisplay):
    def __init__(self):
        super().__init__()
        self.notes = []

    def note(self, text):
        self.notes.append(text)

    def let_dismiss(self): ...

    def is_shown(self):
        return self.visible is not None


@pytest.fixture
def app(tmp_path, monkeypatch):
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    data = build_demo(tmp_path / "data")
    md = load_model(data, "DEMO")
    sim, screen = SimTransport(md.bus, START), Screen()
    monkeypatch.setattr(gui, "SETTINGS", tmp_path / "settings.json")
    monkeypatch.setattr(gui.displays, "list_displays", lambda: [CRT])
    monkeypatch.setattr(gui.displays, "restore_mode", lambda d: None)
    monkeypatch.setattr(gui.backup, "FOLDER", tmp_path / "backups")
    monkeypatch.setattr(colors, "NOTE", tmp_path / "note.json")
    played = []
    monkeypatch.setattr(chime, "play", played.append)  # silent: somebody may be working next to this
    monkeypatch.setattr(colors, "check", lambda d: [colors.Finding("good", "Night light", "Off")])
    monkeypatch.setattr(session.time, "sleep", lambda s: None)
    monkeypatch.setattr(gui.backup, "probe", lambda t: b"\0\0")
    monkeypatch.setattr(gui.session, "list_ports", lambda: [("COM8", "somebody else's"), ("COM9", "cable")])
    opened = []
    monkeypatch.setattr(gui, "SerialTransport", lambda p: opened.append(p) or sim)
    monkeypatch.setattr(gui, "PatternWindow", lambda *a: screen)
    monkeypatch.setattr(session.HumanOperator, "PEEK", 0)
    monkeypatch.setattr(autocal.time, "sleep", lambda s: None)
    monkeypatch.setattr(colorimeters, "create", lambda d, p: SimColorimeter(Monitor(sim, md.bus), screen))
    a = gui.App(root, type("Args", (), dict(data=data, model="DEMO")))
    a.sim, a.demo, a.screen, a.opened, a.played = sim, md, screen, opened, played
    yield a
    a.closing = True  # after a failed test the worker must not wait for an answer about restoring
    a.stop.set()
    a.answer.put(None)
    a.close_screens()
    a.worker and a.worker.join(10)
    root.destroy()
    del a, root
    gc.collect()  # here, in the thread that made the window
    gc.enable()


def pump(app, until, seconds=20):
    end = time.time() + seconds
    while not until():
        assert time.time() < end, "timed out: " + app.logbox.get("1.0", "end")[-800:]
        app.root.update()
        PAUSE.wait(0.005)  # time.sleep is switched off in these tests


def idle(app):
    return not app.worker.is_alive() and not app.busy


def tilt(app):
    return Monitor(app.sim, app.demo.bus).read(app.demo.bus.by_name("TILT").handle)


def test_every_page_draws(app):
    for page, _ in gui.PAGES + gui.EXTRA:
        app.go(page)
        app.root.update()
        assert app.body.winfo_children(), page


def test_no_files_of_anybody_are_needed(app, tmp_path):
    app.data = None
    app.model.set("P1130")
    app.names = None
    app.rescan()
    assert app.page == "connect" and app.md.family == "CR1" and "GDM-FW900" in app.names
    app.model.set("")
    app.rescan()
    assert app.md.mdl_name == "P1130"  # by what the monitor says about itself
    app.go("advanced")
    app.do_import(tmp_path / "data" / "WinDAS")
    pump(app, lambda: idle(app))
    assert app.banner[0] == "bad" and "no WinDAS folder" in app.banner[1] and app.md


def test_never_guesses_a_port(app):
    app.do_probe()
    assert app.opened == [] and app.banner[0] == "bad"
    app.port.set("COM9  cable")
    app.do_probe()
    pump(app, lambda: idle(app))
    assert app.opened == ["COM9"] and app.cable[0] == "good"


def test_guided_run(app):
    app.port.set("COM9  cable")
    for step in (app.do_probe, app.do_measure):
        step()
        pump(app, lambda: idle(app))
    assert app.state("connect") == "good"
    app.set_warm(gui.WARM_SECONDS)
    app.looks_fine()
    assert app.page == "calibrate" and app.state("warm") == "good"
    pump(app, app.colors_ok)
    app.do_white_balance()
    pump(app, lambda: app.asking)
    assert app.asking == ["prompt", session.PLACE]
    app._reply("")
    pump(app, lambda: idle(app))
    assert app.banner is None and app.page == "finish" and app.ended == "done"
    text = app.logbox.get("1.0", "end")
    assert text.count("wanted") == 4 and "Backup saved" in text and "colorimeter check" in text
    assert app.log_file.exists() and session.unfinished() is None
    assert len(list((app.log_file.parent.parent / "backups").glob("*.json"))) == 1  # one run, one backup


def test_adjust_by_hand_and_stop(app):
    app.port.set("COM9  cable")
    app.calibrate(["demo_tilt"])
    pump(app, lambda: app.asking)
    assert app.asking[0] == "action" and app.screen.visible  # one screen: the pattern stays, the keyboard does it
    assert "Tilt" in app.screen.notes[-1] and "Esc" in app.screen.notes[-1]
    card = app.live["sliders"]
    app._send_value(0, 121)
    pump(app, lambda: app.asking)
    assert tilt(app) == 121 and app.live["sliders"] is card  # the slider was not rebuilt
    app.request_stop()
    pump(app, lambda: app.asking and app.asking[0] == "choice")
    app._reply(True)
    pump(app, lambda: idle(app))
    assert tilt(app) == START["TILT"] and app.page == "stopped" and app.outcome[0] == "back"


def words(app):
    out, todo = [], [app.body]
    while todo:
        w = todo.pop()
        todo += w.winfo_children()
        if isinstance(w, tk.Label):
            out.append(w["text"])
    return " | ".join(out)


def test_closing_in_the_middle(app):
    app.port.set("COM9  cable")
    app.calibrate(["demo_tilt"])
    pump(app, lambda: app.asking)
    app._send_value(0, 125)
    pump(app, lambda: app.asking)
    app.close()
    assert "Close EasyDAS now?" in words(app) and app.worker.is_alive()
    app.stay()
    assert "Close EasyDAS now?" not in words(app) and app.asking and tilt(app) == 125
    app.close()
    app.leave()
    assert "Closing safely" in words(app)
    pump(app, lambda: idle(app))  # without asking anything more
    assert tilt(app) == START["TILT"] and app.root.winfo_exists()
    assert "Your old settings are back" in words(app) and "safe to turn the monitor off" in words(app)


def test_cable_falls_out_while_putting_back(app, monkeypatch):
    app.port.set("COM9  cable")
    app.calibrate(["demo_tilt"])
    pump(app, lambda: app.asking)
    app._send_value(0, 125)
    pump(app, lambda: app.asking)
    monkeypatch.setattr(app.sim, "read", lambda n: b"")
    app.request_stop()
    pump(app, lambda: app.asking and app.asking[0] == "choice")
    app._reply(True)
    pump(app, lambda: idle(app))
    assert app.outcome[0] == "broken" and "NOT all back" in words(app) and "Do not turn the monitor off" in words(app)
    assert "mix of old and new" in words(app)  # and there is a button to try again
    monkeypatch.setattr(app.sim, "read", lambda n: type(app.sim).read(app.sim, n))
    app.do_restore(session.unfinished(), sure=True)
    pump(app, lambda: idle(app))
    assert tilt(app) == START["TILT"] and app.outcome[0] == "back" and session.unfinished() is None


def test_screens(app):
    app.go("look")
    app.show_screen(Pattern(10))
    pump(app, lambda: app.screen.visible == Pattern(10))
    app.screen.hide()  # clicked away
    pump(app, lambda: app.showing is None)


def test_meter_that_is_not_on_the_screen():
    class Blind:
        def measure(self):
            return Reading(0.5, 0.5, 0.5)

    asked, log, screen = [], [], SimDisplay()
    screen.show(Pattern(2))
    session.place_meter(asked.append, screen, Blind(), log.append, lambda s: None)
    assert len(asked) == 3 and "does not see" in asked[1] and "WARNING" in log[-1]
    assert screen.visible == Pattern(2)


def press(app, key):
    app._key(type("E", (), dict(widget=app.root, keysym=key)))


def test_chime():
    import io
    import wave
    for name in chime.NOTES:
        with wave.open(io.BytesIO(chime.sound(name))) as f:
            v = memoryview(f.readframes(f.getnframes())).cast("h")
            assert 0.4 < f.getnframes() / f.getframerate() < 1.2 and 2000 < max(map(abs, v)) < 14000 and abs(v[-1]) < 50


def test_all_from_the_keyboard(app):
    app.port.set("COM9  cable")
    app.calibrate(["demo_tilt"])
    pump(app, lambda: app.asking)
    for key, want in (("Right", 121), ("Up", 122), ("Prior", 132), ("Next", 122), ("Left", 121), ("Down", 120)):
        press(app, key)
        pump(app, lambda: app.asking)
        assert tilt(app) == want, key
    press(app, "Return")  # too soon after the question came up
    assert app.asking
    app.asked_at -= 1
    press(app, "Return")
    pump(app, lambda: idle(app))
    assert app.ended == "done" and app.played[0] == "your turn" and app.played[-1] == "finished"


def test_target_out_of_reach_is_explained(app, monkeypatch):
    def adjust(*a, **k):
        raise autocal.CannotAdjust("Closest result is far off")
    monkeypatch.setattr(autocal, "adjust", adjust)
    app.port.set("COM9  cable")
    app.calibrate(["demo_wb"])
    pump(app, lambda: app.asking)
    app._reply(True)  # the colorimeter is in place
    pump(app, lambda: app.asking and app.asking[0] == "action")
    assert "could not reach this target" in words(app) and "Night light" in words(app) and "far off" in words(app)
    app.asked_at -= 1
    press(app, "Return")
    assert app.asking  # Enter must not accept a wrong white
    app._reply(("press", "CANCEL"))
    pump(app, lambda: app.asking and app.asking[0] == "choice")
    app._reply(True)
    pump(app, lambda: idle(app))
    assert app.outcome[0] == "back"


def test_another_copy_is_left_alone(app, monkeypatch):
    import json
    import subprocess
    import sys
    other = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    monkeypatch.setattr(colors, "amd_set", lambda *a: pytest.fail("touched the driver"))
    colors.NOTE.write_text(json.dumps({"device": "X", "amd": {"4": 130}, "pid": other.pid}))
    colors.put_back(lambda s: None)
    assert colors.NOTE.exists()
    folder = gui.backup.FOLDER
    folder.mkdir(exist_ok=True)
    (folder / "b.json").write_text("{}")
    session.marker().write_text(f"{folder / 'b.json'}\n{other.pid}\n")
    assert session.unfinished() is None
    other.communicate(b"x")
    session.marker().write_text(f"{folder / 'b.json'}\n999999999\n")
    assert session.unfinished() == folder / "b.json"
    session.marker().unlink()
    colors.NOTE.unlink()


def esc(app, times=1, hold=False):
    for i in range(times):
        press(app, "Escape")
        if not hold:
            app.escape_down = False
        app.root.update()


def started(app, name="demo_tilt"):
    app.port.set("COM9  cable")
    app.calibrate([name])


def test_escape_goes_back_to_the_program_and_enter_goes_on(app):
    started(app)
    pump(app, lambda: app.asking)
    esc(app)
    assert app.screen.visible is None and "Paused" in words(app) and app.worker.is_alive()
    press(app, "Return")
    pump(app, lambda: app.screen.visible)
    assert "Paused" not in words(app) and app.asking
    press(app, "Up")
    pump(app, lambda: app.asking)
    assert tilt(app) == 121
    app.asked_at -= 1
    press(app, "Return")
    pump(app, lambda: idle(app))
    assert app.ended == "done"


def test_escape_counts_down_to_the_restore(app, monkeypatch):
    started(app)
    pump(app, lambda: app.asking)
    press(app, "Up")
    pump(app, lambda: app.asking)
    esc(app)
    assert "more time" not in words(app)
    esc(app)
    assert "Press Esc 2 more times to restore your old settings" in words(app)
    app.escape_at -= 6  # wait too long: it starts over, still paused
    app._tick()
    assert "more time" not in words(app) and "Paused" in words(app)
    esc(app)
    assert "Press Esc 2 more times" in words(app)
    esc(app)
    assert "Press Esc 1 more time to" in words(app)
    esc(app)
    pump(app, lambda: idle(app))
    assert app.outcome[0] == "back" and tilt(app) == START["TILT"] and "safe to turn the monitor off" in words(app)


def test_holding_escape_down_only_pauses(app):
    started(app)
    pump(app, lambda: app.asking)
    esc(app, 50, hold=True)
    assert app.paused.is_set() and app.escapes == 1 and not app.stop.is_set()


@pytest.mark.parametrize("when", ["at once", "backup", "place", "measuring", "restoring"])
@pytest.mark.parametrize("name", ["demo_wb"])
def test_spamming_escape_at_any_stage(app, name, when):
    before = dict(app.sim.mem)
    started(app, name)
    if when == "backup":
        pump(app, lambda: app.run_state.get("part", 0) > 0 or app.asking)
    elif when != "at once":
        pump(app, lambda: app.asking)
        if when != "place":
            app._reply("")
            pump(app, lambda: app.run_state.get("reading"))
    esc(app, 4 if when == "restoring" else 40)
    end = time.time() + 20
    while not idle(app):
        esc(app, 3)  # and on, and on
        press(app, "Return")
        assert time.time() < end
    esc(app, 10)
    changed = {k for k in app.sim.mem if app.sim.mem[k] != before.get(k) and k[0] != (1, 0xF1)}
    assert not changed and app.page == "stopped" and app.outcome[0] in ("back", "same"), app.outcome
    assert session.unfinished() is None and "safe to turn the monitor off" in words(app)


def test_a_reading_during_a_pause_is_made_again(app):
    started(app, "demo_wb")
    pump(app, lambda: app.asking)
    app._reply("")
    pump(app, lambda: app.run_state.get("reading"))
    for _ in range(5):
        esc(app)
        assert app.paused.is_set()
        press(app, "Return")
        for _ in range(3):
            app.root.update()
    pump(app, lambda: idle(app))
    assert app.ended == "done" and all(t.met(x) for _, t, x in app.result.adjustments)


def test_credits_and_links(app, monkeypatch):
    side = lambda: [w["text"] for f in app.side.winfo_children() for w in f.winfo_children() if isinstance(w, tk.Label)]
    app.render()
    assert "Credits" in side() and "Buy me a coffee" in side()
    monkeypatch.setattr(gui.links, "COFFEE", "")
    monkeypatch.setattr(gui.links, "GITHUB", "")
    app.render()
    assert "GitHub" not in side() and "Buy me a coffee" not in side()  # no address, no link
    monkeypatch.setattr(gui.links, "GITHUB", "https://example.org/x")
    app.render()
    assert "GitHub" in side()
    app.go("credits")
    assert "Shank Mods" in words(app) and "Graeme Gill" in words(app)


def test_the_whole_flow_with_only_a_crt(app, monkeypatch):
    """The recipe for a P1130 on a simulated aged tube, from the keyboard, looking only at the CRT."""
    import test_cr1
    md = own.load("P1130")
    sim = test_cr1.Presets(md, test_cr1.AGED)
    monkeypatch.setattr(gui, "SerialTransport", lambda p: sim)
    monkeypatch.setattr(colorimeters, "create", lambda d, p: test_cr1.DarkTube(Monitor(sim, md.bus), app.screen))
    monkeypatch.setattr(displays, "set_mode", lambda *a: True)
    quick = dict(sleep=lambda s: None)  # a real CRT needs time to settle, this one does not
    monkeypatch.setattr(gui, "AutoOperator", functools.partial(autocal.AutoOperator, settle=0, **quick))
    monkeypatch.setattr(session, "calibrate", functools.partial(session.calibrate, **quick))
    monkeypatch.setattr(session, "place_meter", functools.partial(session.place_meter, **quick))
    monkeypatch.setattr(displays, "current_rect", lambda d: CRT.rect)
    app.data = None
    app._model_chosen("P1130")
    app.port.set("COM9  cable")
    app.set_warm(gui.WARM_SECONDS)
    app.calibrate(["CR1-1"])
    pump(app, lambda: app.asking)
    assert app.screen.visible.kind == "g2help"
    press(app, "Up")  # nothing to adjust yet
    app.asked_at -= 1
    press(app, "Return")
    assert app.screen.visible.kind == "nearblack" and app.asking[0] == "action"
    g2 = md.role("screen")
    press(app, "Up")
    pump(app, lambda: app.asking)
    assert Monitor(sim, md.bus).read(g2) == 101 and app.screen.visible.kind == "nearblack"
    assert not app.screen.notes  # no text that could dazzle
    app.asked_at -= 1
    press(app, "Return")
    pump(app, lambda: app.asking and app.asking[0] == "prompt")
    assert app.screen.visible.kind == "place"
    app.asked_at -= 1
    press(app, "Return")
    pump(app, lambda: idle(app), 90)
    assert app.ended == "done" and app.result.faults == [] and len(app.result.checks) == 3
    assert "right in every preset" in words(app) and app.played.count("your turn") == 2 and app.played[-1] == "finished"


def test_a_bad_result_is_not_called_good(app):
    from easydas.autocal import Check, Target
    white, black = Reading.from_xyY(0.278, 0.277, 110), Reading.from_xyY(0.2, 0.2, 2.5)
    c = Check("9300K", white, black, Target((0.283, 0.005), (0.298, 0.005), (112, 2)))
    app.result, app.ended = session.Result(app.log_file, [], [], [c]), "done"
    app.go("finish")
    assert "not right" in words(app) and "black glows" in words(app) and "white has" in words(app)


def test_an_error_in_the_window_is_shown_and_survived(app, tmp_path):
    app.to_ui.put(("set",))  # makes the message loop stumble
    app.to_ui.put(("error", "later message"))
    pump(app, lambda: app.banner == ("bad", "later message"))
    assert "Unexpected error in the window" in app.logbox.get("1.0", "end")
    assert list((tmp_path / "logs").glob("crash-*.txt"))
    app.root.report_callback_exception(ValueError, ValueError("boom"), None)
    assert "boom" in words(app)


def test_a_page_that_always_fails_does_not_loop(app, monkeypatch):
    monkeypatch.setattr(app, "page_connect", lambda: 1 / 0)
    app.page = "connect"
    app._window_error(ValueError("first"))
    assert not app.failing


def test_the_next_start_tells_about_a_cut_off_run(app):
    app.cut_off = dict(doing="calibrating the monitor", report="C:/x/crash.txt")
    app.render()
    assert "did not close normally" in words(app) and "simply start again" in words(app)


@pytest.mark.parametrize("on, flat", [(True, False), (False, True), (None, True)])
def test_screens_after_a_calibration_show_the_curve(app, monkeypatch, on, flat):
    from easydas import curve
    asked = []
    monkeypatch.setattr(gui, "PatternWindow", lambda device, rect, flat=True: asked.append(flat) or app.screen)
    monkeypatch.setattr(app.screen, "close", lambda: None, raising=False)
    monkeypatch.setattr(curve, "active", lambda: None if on is None else {"on": on})
    s = gui.Screens(CRT, lambda m: None)
    s.q.put(Pattern(100))
    s.close()
    assert asked == [flat]


def test_choosing_between_two_crts(app, monkeypatch):
    import json

    from easydas.displays import Display, Edid
    two = [Display(f"D{i}", (0, 0, 1, 1), 85, i == 1, Edid("SNY0350", "GDM-F520", str(i), 1, 2001, True, (40, 30)), f"p{i}")
           for i in (1, 2)]
    monkeypatch.setattr(gui.displays, "list_displays", lambda: two)
    app.go("connect")
    app.rescan()
    assert app.crt is None and "Several CRTs" in words(app)
    app.cable = ("good", "")
    app._monitor_chosen(two[1])
    assert app.crt is two[1] and app.cable[0] == "todo"  # the cable has to be checked again
    app.rescan()
    assert app.crt is two[1] and json.loads(gui.SETTINGS.read_text())["monitor"] == two[1].key


def test_the_switch_for_assistants(app):
    from easydas import ai
    app.go("advanced")
    assert "change nothing" in words(app)
    ai.allow("save")
    app.render()
    assert "run a calibration" in words(app)
    ai.log_file().parent.mkdir(parents=True, exist_ok=True)
    ai.log_file().write_text("12:00:00 AI: read_settings" + chr(10))
    app._follow_ai()
    app._follow_ai()
    assert app.logbox.get("1.0", "end").count("AI: read_settings") == 1


@pytest.mark.parametrize("model, name", [
    ("CPD-G520", "CR1-1"), ("CPD-G420", "CR1-2"), ("GDM-C520", "CR1-6"), ("GDM-200PS", "N3-8"), ("GDM-FW900", "G1W-1"), ("gdm-w900", "DOS-24W1-1")])
def test_every_family_finds_its_white_balance(model, name):
    assert session.white_balance(session.choose_model(None, model, None)) == name


# ---------------------------------------------------------------- adjusting by hand
class ByHand:
    """Reads a monitor with knobs, which somebody turns the way the window says."""

    def __init__(self, app, knobs, own):
        self.app, self.knobs, self.own, self.stage = app, knobs, own, "bright"

    def __enter__(self):
        return self

    def __exit__(self, *e): ...

    def measure(self):
        p = self.app.screen.visible
        if not self.own and p and p.number == 3 and p.color < 3:  # the program looks at the tube's own colors
            (x, y), peak = self.knobs.TUBE[p.color]
            return Reading.from_xyY(x, y, peak)
        if not self.own and p and p.number in (3, 10):
            return Reading.from_xyY(0.31, 0.33, 100 if p.number == 3 else 0.01)
        PAUSE.wait(0.1)  # a real one is much slower still, and the window has to keep up
        now = self.app.g_now
        a = now["advice"]
        shows = now["stage"] if self.own else "bright" if p.ire == 100 else "dark"  # what is on the screen: the window may lag behind
        if a and now["stage"] == self.stage == shows and not a.good and a.turns:
            self.knobs.turn(self.stage, a.turns[0])
        self.stage = shows
        return self.knobs.look(self.stage)


def test_a_second_enter_does_not_skip_the_next_picture(app):
    s = guide.Session(guide.KINDS[0], (0.313, 0.329))
    app._guide_setup()
    app.busy, seen = "guide", []

    def measure():
        seen.append(s.stage)
        app.g_now = {"stage": "bright"}  # the window lags behind and never gets to the dark one
        app._guide_next()
        if len(seen) == 12:
            app.stop.set()
        return Reading.from_xyY(0.313, 0.329, 100) if s.stage == "bright" else Reading.from_xyY(0.35, 0.33, 5)
    try:
        with pytest.raises(Cancelled):
            app._guide_loop(s, measure, lambda at: None, lambda text: None, False)
    finally:
        app.busy = ""
        app.stop.clear()
    assert seen == ["bright"] + ["dark"] * 11


@pytest.mark.parametrize("own", [False, True])
def test_adjusting_by_hand(app, monkeypatch, own):
    from test_guide import Knobs
    knobs = Knobs()
    monkeypatch.setattr(colorimeters, "create", lambda d, p: ByHand(app, knobs, own))
    app.go("guide")
    app.g_source.set("The monitor itself, or another device" if own else CRT.label)
    app.g_kind.set("Ikegami HTM-1550R, HTM-2050R")
    app.go("guide")
    app.do_guide()
    asked, texts = [], set()

    def follow():
        if app.asking:
            asked.append(app.asking[1])
            app._reply("")
        elif app.g_now and "g_text" in app.live:
            texts.add(app.live["g_text"].cget("text"))
            if app.g_now["settled"]:
                app._guide_next()
        return idle(app)
    pump(app, follow, 60)
    assert app.g_done["finished"] and set(app.g_done["last"]) == {"bright", "dark"}
    for r, off in ((app.g_done["last"]["bright"], 0.004), (app.g_done["last"]["dark"], 0.008)):
        assert abs(r.x - 0.313) < off and abs(r.y - 0.329) < off
    assert app.opened == [] and "Good" in texts and any("more" in t.lower() for t in texts)
    assert any("CONTRAST to MANUAL" in t for t in asked) == own
    assert any("wanted" in w.cget("text").lower() for f in app.body.winfo_children() for c in f.winfo_children()
               for w in c.winfo_children() if isinstance(w, tk.Label))


def test_stopping_by_hand_is_no_error(app, monkeypatch):
    from test_guide import Knobs
    monkeypatch.setattr(colorimeters, "create", lambda d, p: ByHand(app, Knobs(), True))
    app.go("guide")
    app.g_source.set("The monitor itself, or another device")
    app.do_guide()
    pump(app, lambda: app.asking)
    app._reply("")
    pump(app, lambda: app.g_now["advice"])
    app.request_stop()
    pump(app, lambda: idle(app))
    app.root.update()
    assert not app.banner and app.g_done and not app.g_done["finished"]


def test_a_known_monitor_in_the_window(app, monkeypatch):
    from pretend import PretendMonitor, Tube
    app.data = None
    app.names = None
    app._model_chosen("CPD-200SF")
    assert app.md.needs_person
    m = PretendMonitor(app.md)
    monkeypatch.setattr(gui, "SerialTransport", lambda p: m)
    monkeypatch.setattr(colorimeters, "create", lambda *a: Tube(m, app.screen))
    monkeypatch.setattr(displays, "set_mode", lambda *a: True)
    monkeypatch.setattr(displays, "current_rect", lambda d: (0, 0, 640, 480))
    quick = dict(sleep=lambda s: None)
    monkeypatch.setattr(gui, "AutoOperator", functools.partial(autocal.AutoOperator, settle=0, **quick))
    monkeypatch.setattr(session, "calibrate", functools.partial(session.calibrate, **quick))
    app.port.set("COM9  cable")
    for page in ("connect", "calibrate", "advanced"):
        app.go(page)
        app.root.update()
    app.do_probe()
    pump(app, lambda: idle(app))
    assert app.cable[0] == "good"
    app.do_white_balance()

    def answer():
        if app.asking and app.asking[0] == "action":
            app._reply(("press", app.asking[1].buttons[0]))
        elif app.asking:
            app._reply(True if app.asking[0] == "choice" else "")
        return idle(app)
    pump(app, answer, 60)
    assert app.ended == "done", app.logbox.get("1.0", "end")[-1500:]
    app.root.update()
    assert not m.greeted and app.page == "finish"
