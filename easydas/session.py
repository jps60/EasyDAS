"""What the command line and the GUI have in common: finding things, the human operator, calibrating."""
from __future__ import annotations

import json
import os
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from . import EasyDasError, alive, backup, curve, displays, importer, own
from .colorimeters import Colorimeter
from .datafiles import ModelData, load_model, load_model_db
from .ecs import Monitor, SerialTransport, connect, enter_service, exit_service
from .patterns import Pattern
from .procedure import Cancelled, Procedure, Runner, Screen


def choose_model(folder, wanted: str | None, crt: displays.Display | None):
    """The model `wanted`, or else the attached CRT. folder: a WinDAS folder given on purpose, to use instead of our own data."""
    if folder:
        return _from_folder(folder, wanted, crt)
    if wanted:
        return own.load(wanted)
    if crt is None:
        raise EasyDasError("Could not tell which monitor to use. Give its model, for example --model CPD-G520")
    name = crt.edid.name.lower() if crt.edid else ""
    hits = list(crt.models) or [m for m in own.models() if len(m) > 3 and m.lower() in name]
    longest = max(map(len, hits), default=0)  # P1130 fits better than P113
    hits = [m for m in hits if len(m) == longest]
    if hits and len({own.table("models")[m][0] for m in hits}) == 1:  # several names of one monitor are no problem
        return own.load(hits[0])
    raise EasyDasError(f"It is not clear which model {crt.model} is. Choose the model that is on its label")


def says_otherwise(md, crt: displays.Display | None) -> str:
    """The chosen model needs other values than what the monitor calls itself."""
    try:
        real = choose_model(None, None, crt)
    except EasyDasError:
        return ""  # it does not say, or nothing that we know
    if not isinstance(md, own.OwnModel) or real.variant == md.variant or md.mdl_name.startswith(real.mdl_name):  # a version of it
        return ""
    return f"The monitor says that it is a {crt.model}. {md.mdl_name} is chosen, which needs other values"


def _from_folder(folder, wanted, crt) -> ModelData:
    wanted = wanted or next(iter(crt.models if crt else ()), "")
    try:
        for r in load_model_db(folder):
            if r.name.lower() == wanted.lower():
                return load_model(folder, r.mdl)
    except EasyDasError:
        pass  # no model list: treat it as a file name
    if not wanted:
        raise EasyDasError("Give the model as well: --model CPD-G520")
    return load_model(folder, wanted)


def sony_model(name: str) -> ModelData | None:
    """The same model in the WinDAS files that somebody imported, for the procedures that we have none of our own for."""
    if importer.status() is None:
        return None
    root = importer.data_root()
    return next((load_model(root, r.mdl) for r in load_model_db(root) if r.name.lower() == name.lower()), None)


def model_names(folder=None) -> list[str]:
    if not folder:
        return own.models()
    try:
        return [r.name for r in load_model_db(folder)]
    except (EasyDasError, OSError):
        return []


FLAT_PANELS = {"aivt", "el1", "lcdtv", "slm1", "st21", "m1", "m1_box", "nt1"}  # chassis that are not CRTs
TESTED: set[str] = set()  # recipes that were run on a real monitor


def white_balance(md: ModelData) -> str | None:
    """The model's own white balance procedure."""
    if md.chassis.name.lower() in FLAT_PANELS:
        return None
    if isinstance(md, own.OwnModel):
        return md.variant
    return next((n for n in md.model.procedures if re.search(r"_\d*wb", n.lower())), None)


def say_hello(t, md: ModelData | None) -> str:
    """Does the monitor answer? Changes nothing in it. Returns what it said, for the log."""
    if md is None or md.chassis.name.upper() == "CR1":
        return "status " + backup.probe(t).hex(" ")
    mon = md.open(t)
    connect(mon, md.chassis)
    regs = [h for h, r in md.bus.registers.items() if r.name.strip() in ("G2", "R_DRIVE", "CONTRAST") and r.group]
    if isinstance(md, own.OwnModel):
        regs = [md.role("contrast"), md.role("brightness")]
    if not regs:
        raise EasyDasError(f"There is no known way to check a {md.chassis.name} monitor")
    return ", ".join(f"{mon.name(h).strip()} {mon.read(h)}" for h in regs)


def list_ports() -> list[tuple[str, str]]:
    from serial.tools import list_ports as lp

    # Linux lists ports that the PC does not have. Those say nothing about themselves
    return [(p.device, p.description) for p in sorted(lp.comports()) if not (p.device.startswith("/dev/ttyS") and p.hwid == "n/a")]


def find_port(log: Callable[[str], None] = print, open_port=SerialTransport) -> str:
    """Say hello on every serial port and return the one where a CR1 monitor answers."""
    ports = list_ports()
    for port, desc in ports:
        try:
            t = open_port(port, 1.5)
            try:
                backup.probe(t)
            finally:
                t.close()
        except EasyDasError as e:
            log(f"  {desc}: {e}")
            continue
        log(f"Monitor found on {port}")
        return port
    raise EasyDasError("No monitor answered on any serial port. Check that the adapter's RX, TX and GND go to the "
                      "service connector inside the monitor, try swapping RX and TX, and make sure it is on"
                      if ports else "This PC has no serial port. Plug in the service cable")


class Ui(Protocol):
    def action(self, s: Screen, values: list[tuple[int, str, int, int, int]], info: str) -> tuple:
        """Show a screen; values are (handle, name, value, low, high).
        Returns ("press", button), ("set", index, value) or ("measure",)."""

    def confirm(self, text: str) -> bool: ...

    def confirm_restore(self, text: str) -> bool:
        """Like confirm, but it must work even after the person has pressed Stop."""


def covers_everything(all_displays: list[displays.Display]) -> bool:
    """True if a pattern on the CRT hides the desktop: a single screen, or mirrored ones."""
    return len({d.device for d in all_displays}) == 1


@contextmanager
def uncovered(display, covers):
    """Take the pattern away while the person has to read something, then put it back.
    covers: does the pattern hide the program? True, False or a function that tells."""
    pattern = display.visible if display and (covers() if callable(covers) else covers) else None
    if pattern is not None:
        display.hide()
    try:
        yield
    finally:
        if pattern is not None:
            display.show(pattern)


class HumanOperator:
    """Lets a person answer a screen through a Ui."""

    PEEK = 3.0  # seconds a change is shown for when the pattern and the controls share a screen

    def __init__(self, ui: Ui, display, covers_ui=False, colorimeter: Colorimeter | None = None):
        self.ui, self.display, self.covers, self.col = ui, display, covers_ui, colorimeter

    def _hides(self, s: Screen) -> bool:
        """Must the pattern go away for this screen? Not if the Ui can do without the program's window."""
        covers = self.covers() if callable(self.covers) else self.covers
        return covers and not getattr(self.ui, "blind", lambda s: False)(s)

    def screen(self, runner: Runner, s: Screen) -> str:
        info = ""
        if s.adjust and self._hides(s):
            runner.sleep(self.PEEK)
        while True:
            values = [(h, s.labels[i] if s.labels else runner.mon.name(h), runner.mon.read(h), *runner.mon.limits(h))
                      for i, h in enumerate(s.adjust)]
            for h in s.readbacks:
                info += f"{runner.mon.name(h)} = {runner.mon.read(h)}  "
            with uncovered(self.display, self._hides(s)):
                act = self.ui.action(s, values, info)
            info = ""
            if act[0] == "press":
                return act[1]
            if act[0] == "set":
                runner.write_adjust(s.adjust[act[1]], act[2])
                self._trigger(runner, s)
                if self._hides(s):
                    runner.sleep(self.PEEK)
            elif act[0] == "measure":
                info = f"{self.col.measure()}  " if self.col else "No colorimeter is open  "

    @staticmethod
    def _trigger(runner: Runner, s: Screen) -> None:
        """'Adjust and show the result' steps start a self-measurement after each change."""
        from .procedure import ADJUST_RESULT

        if s.step.op == ADJUST_RESULT:
            (reg,) = s.step.u16s(0x4A, 1, None)
            if reg != 0xFFFF:
                runner.mon.write(reg, s.step.s16(0x4C))
                runner.sleep(0.3)

    def change_signal(self, signal, timing) -> None:
        what = f"{timing.width} x {timing.height} at {timing.fv_hz:.1f} Hz" if timing else f"number {signal}"
        with uncovered(self.display, self.covers):
            go = self.ui.confirm(f"The procedure needs video signal {what}, which could not be set "
                                 "automatically.\nSet it now if you can. Continue?")
        if not go:
            raise EasyDasError("Stopped: the video signal was not available")


def signal_changer(device: str, window, human: HumanOperator, log):
    """Switches this PC to a procedure's video mode, or asks the person to."""
    def change(signal, timing):
        if timing and displays.set_mode(device, timing.width, timing.height, timing.fv_hz):
            log(f"  video mode {timing.width} x {timing.height} at {timing.fv_hz:.0f} Hz")
            time.sleep(3)  # CRTs take a moment to lock
        else:
            human.change_signal(signal, timing)
        window.move(displays.current_rect(device))
    return change


PLACE = ("Place the colorimeter flat against the middle of the CRT, with no gap, and leave it there until the "
         "calibration has finished.")


def place_meter(prompt: Callable[[str], object], display, col: Colorimeter, log=print, sleep=time.sleep,
                strict: bool = False) -> None:
    """Ask for the colorimeter to be put on the screen, then check that it sees the screen change."""
    text = PLACE
    before = display.visible
    for _ in range(3):
        display.show(Pattern(102 if text is PLACE else 104))  # says so on the CRT too: the other screens may be off
        prompt(text)
        levels = []
        for p in (Pattern(3), Pattern(10)):
            display.show(p)
            sleep(1)
            levels.append(col.measure().Y)
        if before:
            display.show(before)
            sleep(1)
        white, black = levels
        log(f"      colorimeter check: white {white:.2f}, black {black:.2f} cd/m2")
        if white > 1 and white > 1.5 * black:
            return
        text = (f"The colorimeter does not see the screen changing (white {white:.1f}, black {black:.1f} cd/m2). "
                "Check that its sensor is flat against the glass, in the middle of the CRT.")
    if strict:
        raise EasyDasError(text)
    log("      WARNING: the colorimeter does not seem to see the CRT. Going on, because you said it is in place.")


def color_guard(hold: Callable[[], list], ui: Ui, every: float = 20) -> Callable[[], None]:
    """Call the result often: now and then it makes sure that nothing on the PC changes the colors."""
    due = [0.0]

    def look():
        if time.monotonic() < due[0]:
            return
        while bad := hold():
            if not ui.confirm("Something on this PC is changing the colors:\n" + "\n".join(
                    f"{f.name}: {f.detail}" for f in bad) + "\nTurn it off, then go on."):
                raise Cancelled("Stopped, because something on this PC changes the colors")
        due[0] = time.monotonic() + every
    return look


@dataclass
class Result:
    backup: Path
    adjustments: list
    notes: list = field(default_factory=list)  # what the person should know, in plain words
    checks: list = field(default_factory=list)  # how each preset looks when all is done
    curve: curve.Curve | None = None  # for the video card

    @property
    def faults(self) -> list[str]:
        return [f"{c.preset}: {f}" for c in self.checks for f in c.faults] + (self.curve.faults if self.curve else [])


class Unfinished(EasyDasError):
    """The monitor could not be put back. The message says what to do."""


def marker(folder: Path | None = None) -> Path:
    """Exists while a calibration has changed the monitor and has neither finished nor been undone."""
    return (folder or backup.FOLDER) / "unfinished.txt"


def unfinished(folder: Path | None = None) -> Path | None:
    """The backup to put back if the program or the PC died in the middle of a calibration."""
    try:
        path, pid = marker(folder).read_text(encoding="utf-8").splitlines()[:2]
    except (OSError, ValueError):
        return None
    if int(pid) != os.getpid() and alive(int(pid)):
        return None  # another copy is still at it
    return Path(path) if Path(path).exists() else None


def calibrate(md: ModelData, mon: Monitor, procedures: list[Procedure], operator, display, ui: Ui,
              log: Callable[[str], None] = print, sleep=time.sleep, backup_folder: Path | None = None,
              on_step: Callable[[object], None] = lambda step: None,
              on_phase: Callable[[str, float], None] = lambda phase, part: None,
              mode_back: Callable[[], None] = lambda: None) -> Result:
    """Check, back up, unlock, run. The monitor stays read-only until the backup is on disk.

    on_phase is told what is going on, with how far it is from 0 to 1: backup, run, write and check (while
    putting the old settings back), unlock.

    mode_back returns the PC to the video mode from before. The monitor's size and position settings are those of the mode
    it shows, so a backup must be put back in the mode that it was made in.
    """
    if not procedures:
        raise EasyDasError("No procedure was chosen")
    if md.chassis.name.lower() in FLAT_PANELS:
        raise EasyDasError(f"{md.mdl_name} is not a CRT. This program is only for CRTs")
    for p in procedures:
        if bad := p.check(md):
            raise EasyDasError(f"{p.name} cannot run on this monitor:\n  " + "\n  ".join(bad))
    mon.allow_writes = False
    connect(mon, md.chassis, sleep)
    path = backup.new_path(md.chassis.name, backup_folder)
    log("Backing up the monitor's settings...")
    failed = backup.save_registers(mon, md, path, "before " + ", ".join(p.name for p in procedures),
                                   lambda i, n: on_phase("backup", i / n))
    log(f"Backup saved: {path}")
    if failed:
        log("Could not read:\n  " + "\n  ".join(failed))
        if not ui.confirm(f"{len(failed)} settings could not be read, so the backup is incomplete. "
                          "If something goes wrong, these cannot be put back. It is safer to stop, and to check the cable. Continue anyway?"):
            raise EasyDasError("Stopped before changing anything")

    if mon.glitches:
        rate = 100 * mon.glitches / mon.packets
        log(f"{mon.glitches} of {mon.packets} messages had to be repeated ({rate:.1f}%)")
        if rate > 2 and not ui.confirm(f"The connection is unreliable: {rate:.0f}% of messages failed at first. "
                                       "Shorter wires or a better ground usually help. Continue anyway?"):
            raise EasyDasError("Stopped before changing anything")

    md.prepare(mon, procedures)
    on_phase("run", 0)
    runner = md.runner(mon, display, operator, log, sleep)
    runner.progress = on_step
    marker(backup_folder).write_text(f"{path}\n{os.getpid()}\n", encoding="utf-8")
    mon.allow_writes = True
    try:
        enter_service(mon, md.chassis, sleep)
        md.begin(mon)
        for p in procedures:
            runner.run(p)
        # These two set contrast and brightness the way the newer chassis want them. An older one can have registers of the same
        # names that mean something else (127 is the most, and 22 the middle, on an N2H), so there Sony's script has the last word.
        checks, tone = [], None
        if not md.needs_person:
            on_phase("verify", 0)
            checks = operator.verify(runner) if hasattr(operator, "verify") else []
            on_phase("curve", 0)
            tone = operator.make_curve(runner) if hasattr(operator, "make_curve") else None
        display.hide()
        backup.restore_picture_modes(mon, md, path, log, sleep)
        marker(backup_folder).unlink(missing_ok=True)
    except BaseException as stopped:
        log(f"Stopped part way: {stopped or type(stopped).__name__}")
        display.hide()
        if ui.confirm_restore("The calibration did not finish, so the monitor holds a mix of old and new settings. "
                              "Put the old settings back now?"):
            stopped.monitor = "mixed"  # what became of the monitor, for whoever catches this
            mode_back()
            sleep(4)  # it takes the monitor a moment to lock, and to recall that mode's size
            put_back(md, mon, path, log, sleep, on_phase, backup_folder)
            stopped.monitor = "back"
        else:
            stopped.monitor = "mixed"
            marker(backup_folder).unlink(missing_ok=True)
            log(f"The monitor keeps the mixed settings. To go back later, restore {path}")
        raise
    finally:
        on_phase("unlock", 0)
        try:
            exit_service(mon, md.chassis, sleep)
            log("The monitor's own buttons work again")
        except EasyDasError as e:
            log(f"Could not unlock the monitor's buttons: {e}. Turning it off and on normally does that")
        mon.allow_writes = False
    return Result(path, list(getattr(operator, "results", [])), list(getattr(operator, "notes", [])), checks, tone)


@contextmanager
def mode_of(path: Path, log, sleep):
    """The PC in the video mode that a backup was made in: size and position in it are those of that mode."""
    try:
        want = json.loads(Path(path).read_text(encoding="utf-8")).get("mode")
    except (OSError, ValueError):
        want = None  # restore_registers says what is wrong with the file
    now, crt = curve.video_mode() if want else None, curve.chosen()
    if not now or not crt or abs(now[2] - want[2]) <= 1 and now[:2] == want[:2]:
        yield
        return
    if displays.set_mode(crt.device, *want):
        log(f"  video mode {want[0]} x {want[1]} at {want[2]} Hz, which this backup was made in")
        sleep(4)
        try:
            yield
        finally:
            displays.restore_mode(crt.device)
    else:
        log(f"  NOTE: this backup was made at {want[0]} x {want[1]}, {want[2]} Hz. The size of the picture may need adjusting now")
        yield


def put_back(md: ModelData, mon: Monitor, path: Path, log=print, sleep=time.sleep,
             on_phase=lambda phase, part: None, backup_folder: Path | None = None) -> backup.Restored:
    """Restore a backup for good. Raises Unfinished, with instructions, if that did not work."""
    marker(backup_folder).parent.mkdir(parents=True, exist_ok=True)  # if this is cut off, the next start offers it again
    marker(backup_folder).write_text(f"{path}\n{os.getpid()}\n", encoding="utf-8")
    try:
        with mode_of(path, log, sleep):
            r = backup.restore_registers(mon, md, path, True, log, sleep, lambda what, i, n: on_phase(what, i / n))
    except EasyDasError as e:
        raise Unfinished(f"The old settings are NOT all back: {e}. Leave the monitor on, check the cable, and put "
                         "them back again") from e
    if r.left:
        raise Unfinished(f"{r}. Everything else is back. Turn the monitor off and on, choose the resolution that was in use before, and "
                         "put them back again. If the same ones differ each time and the picture is right, they are most likely "
                         "something that the monitor measures by itself, and nothing is wrong")
    marker(backup_folder).unlink(missing_ok=True)
    curve.adopt(backup.curve_of(path))  # a curve only fits the settings that it was made for
    return r
