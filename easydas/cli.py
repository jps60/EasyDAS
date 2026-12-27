"""Command line. `easydas` alone opens the window."""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from pathlib import Path

from . import EasyDasError, __version__, backup, colorimeters, colors, curve, displays, own, session
from .autocal import AutoOperator
from .ecs import Monitor, SerialTransport, connect, exit_service
from .importer import import_from, status
from .patterns import KINDS, Pattern, PatternWindow
from .procedure import Procedure


class ConsoleUi:
    HELP = "Type a button name, 'N value' or 'N +/-steps' to change adjustment N, or m to measure."

    def action(self, s, values, info):
        if info:
            print("   ", info)
        for i, (_, name, v, lo, hi) in enumerate(values, 1):
            print(f"    {i}. {name:<16} {v}  ({lo}..{hi})")
        if values:
            print("   ", self.HELP)
        while True:
            text = input(f"  [{' / '.join(s.buttons) or 'CANCEL'}] > ").strip()
            for b in [*s.buttons, "CANCEL"]:
                if text and b.lower().startswith(text.lower()):
                    return "press", b
            if text.lower() == "m":
                return ("measure",)
            try:
                n, v = text.split()
                _, _, now, lo, hi = values[int(n) - 1] if int(n) > 0 else values[len(values)]
                new = now + int(v) if v[0] in "+-" else int(v)
                if lo <= new <= hi:
                    return "set", int(n) - 1, new
                print(f"  Must be {lo}..{hi}")
            except (ValueError, IndexError):
                print("  " + self.HELP)

    def confirm_restore(self, text):
        return self.confirm(text)

    def confirm(self, text):
        return input(f"{text} [y/N] ").strip().lower() in ("y", "yes")


def _attached_crt(a=None):
    """The CRT: the one given with --monitor, or else the only one."""
    try:
        all_, want = displays.list_displays(), getattr(a, "monitor", None)
        if want:
            hits = [d for d in all_ if want.lower() in d.label.lower()]
            if len(hits) != 1:
                raise SystemExit(f"--monitor {want} fits {len(hits)} of these:\n  " + "\n  ".join(d.label for d in all_))
            crt = hits[0]
        else:
            crt = displays.find_crt(all_, "", session.model_names(getattr(a, "data", None)))
        curve.use(crt)
        return crt
    except EasyDasError:
        return None


def _model(a, crt=None):
    md = session.choose_model(a.data, a.model, crt or _attached_crt(a))
    print(f"Model data: {md.mdl_name}, chassis {md.chassis.name}"
          + (f", UNVERIFIED files from {a.data}" if a.data else ""))
    return md


def _transport(a):
    if not a.port:
        ports = session.list_ports()
        if len(ports) > 1:  # do not send service commands to somebody's 3D printer
            raise EasyDasError("Which port is the service cable on? Add --port with one of these, or --port auto to "
                              "send a hello to all of them:\n  " + "\n  ".join(f"{p}  {d}" for p, d in ports))
        a.port = "auto"
    if a.port == "auto":
        a.port = session.find_port()
    return SerialTransport(a.port)


def _colorimeter(a, prompt=input):
    opts = dict(o.split("=", 1) for o in a.option)
    return colorimeters.create(a.colorimeter, prompt, **opts)


def _bar(i, n):
    if i % 25 == 0 or i == n - 1:
        print(f"\r  {i + 1}/{n}", end="\n" if i == n - 1 else "", flush=True)


# ---------------------------------------------------------------- commands
def cmd_info(a):
    print("Monitors:")
    all_ = displays.list_displays()
    for d in all_:
        e = d.edid
        made = f", made week {e.week} of {e.year}" if e else ""
        serial = f", serial {e.serial}" if e and e.serial else ""
        print(f"  {d.device}  {d.model}{made}{serial}, {d.rect[2]}x{d.rect[3]} @ {d.refresh} Hz"
              + (", analog" if e and e.analog else ""))
    crt = _attached_crt(a)
    print(f"CRT to calibrate: {crt.model if crt else 'not recognised, or more than one: use --monitor'}")
    if crt and session.covers_everything(all_):
        print("  It is the only screen in use. Extending the desktop to a second one makes calibrating easier.")
    print(f"WinDAS files (optional): {status() or 'none'}")
    print("Serial ports:")
    for p, desc in session.list_ports():
        print(f"  {p}  {desc}")
    if crt:
        print("What changes colors on the CRT:")
        for f in colors.check(crt.device):
            print(f"  {f.name}: {f.detail}")
    print("Colorimeters:")
    for name, cls in sorted(colorimeters.drivers().items()):
        found = cls.detect()
        print(f"  {name:<8} {cls.label}" + "".join(f"\n           connected: {d}" for d in found))
    for err in colorimeters.load_errors:
        print(f"  module failed to load: {err}")


def cmd_import(a):
    r = import_from(a.source)
    print(f"Found WinDAS in {r.source}\n{r}")
    for what, names in (("missing", r.missing), ("different", r.different)):
        for n in names[:20]:
            print(f"  {what}: {n}")
        if len(names) > 20:
            print(f"  ... and {len(names) - 20} more {what}")


def cmd_measure(a):
    with _colorimeter(a) as c:
        for _ in range(a.count):
            print(c.measure())


def cmd_probe(a):
    t = _transport(a)
    try:
        r = backup.probe(t)
    finally:
        t.close()
    print(f"A CR1-type monitor answered on {a.port} (status {r.hex(' ')})")


def cmd_dump(a):
    t = _transport(a)
    path = Path(a.output) if a.output else backup.new_path("raw")
    try:
        backup.raw_dump(t, path, lambda name: print(f"  {name}"))
    finally:
        t.close()
    print(f"Saved {path}")


def cmd_backup(a):
    md, t = _model(a), _transport(a)
    path = Path(a.output) if a.output else backup.new_path(md.chassis.name)
    try:
        mon = md.open(t)
        connect(mon, md.chassis)
        failed = backup.save_registers(mon, md, path, progress=_bar)
    finally:
        t.close()
    print(f"Saved {path}")
    if failed:
        print(f"{len(failed)} registers could not be read:\n  " + "\n  ".join(failed))


def cmd_restore(a):
    md, t = _model(a), _transport(a)
    try:
        if not a.yes and not ConsoleUi().confirm(f"Write the settings in {a.file} to the monitor?"):
            return
        mon = md.open(t, True)
        connect(mon, md.chassis)
        with session.mode_of(Path(a.file), print, time.sleep):
            r = backup.restore_registers(mon, md, Path(a.file), a.save)
        exit_service(mon, md.chassis)
    finally:
        t.close()
    if not a.save and r.changed:
        print("Add --save to keep the settings after the monitor is turned off")


def cmd_procedures(a):
    md = _model(a)
    for name in md.model.procedures + md.model.touch_up:
        try:
            p = md.load_procedure(name)
            bad = p.check(md)
            print(f"  {name:<14} {p.title}" + (f"\n       cannot run: {bad[0]}" if bad else ""))
        except EasyDasError as e:
            print(f"  {name:<14} {e}")


def cmd_models(a):
    found = {}
    for name in sorted(own.table("models"), key=str.lower):
        found.setdefault(own.table("models")[name][0].rsplit("-", 1)[0], []).append(name)
    for family in sorted(found):
        print(f"{family}\n  " + ", ".join(found[family]))


def cmd_show(a):
    """Print a procedure in readable form, with the targets that would be used."""
    from .autocal import parse_target

    md = _model(a)
    p = md.load_procedure(a.name)
    print(f"{p.name}: {p.title}")
    if isinstance(md, own.OwnModel):
        for s in p.steps:
            print(f"{s.index:4} {s.name}: {', '.join(re.sub(r'[$][{]ref[}]', 'REF', re.sub(r'[$][{]other.[}]', 'OTHER', r)) for r in s.roles)}")
        return
    for s in p.steps[:-1]:
        lines = [ln for m in s.messages for ln in md.messages.lines(m)] if s.op in (1, 2, 25, 27, 29) else []
        regs = [md.bus.registers[r].name if r in md.bus.registers else f"{r:04X}?" for r in s.adjust_regs]
        print(f"{s.index:4} code {s.op:<3}{s.name}" + (f"  adjusts {', '.join(regs)}" if regs else ""))
        for ln in lines:
            print(f"            | {ln}")
        if regs:
            t = parse_target(lines)
            print(f"            => {'automatic: ' + str(t) if t else 'needs a person'}")


def cmd_pattern(a):
    crt = _attached_crt(a) or displays.list_displays()[0]
    w = PatternWindow(crt.device, crt.rect)
    try:
        w.show(Pattern(a.number, a.color, a.ire, a.box))
        input("Press Enter to close the pattern ")
    finally:
        w.close()


def cmd_calibrate(a):
    all_ = displays.list_displays()
    crt = _attached_crt(a)
    if crt is None:
        raise EasyDasError("Which monitor? Add --monitor with a part of one of these:\n  " + "\n  ".join(d.label for d in all_))
    md, ui = _model(a, crt), ConsoleUi()
    names = a.procedure or [session.white_balance(md)]
    if names == [None]:
        raise EasyDasError(f"There is no white balance procedure for {md.mdl_name}")
    procs = [md.load_procedure(n) for n in names]
    print("Whatever a colorimeter cannot judge is left to you. `easydas show` lists those steps.")
    print(f"This will write to the service memory of the {crt.model} on {a.port}, running: "
          + ", ".join(f"{p.name} ({p.title})" for p in procs))
    if other := session.says_otherwise(md, crt):
        print(f"WARNING: {other}")
        if a.yes:
            raise EasyDasError("Leave --model out, or run it without --yes")
    if not a.yes and not ui.confirm("Start?"):
        return
    if a.unattended:
        from . import ai

        t = _transport(a)
        t.close()
        res = ai.run_alone(md, a.port, crt, procs, a.colorimeter, options=dict(o.split("=", 1) for o in a.option), g2=a.g2)
        return _report(res)
    t = _transport(a)
    window, covers = None, session.covers_everything(all_)

    def prompt(text):
        with session.uncovered(window, covers):
            return input(f"{text}\n[Enter] ")

    try:
        window = PatternWindow(crt.device, crt.rect)
        with colors.neutral(crt.device) as hold, _colorimeter(a, prompt) as col:
            guard = session.color_guard(hold, ui)
            guard()
            mon = md.open(t)
            human = session.HumanOperator(ui, window, covers, col)
            op = AutoOperator(col, human, session.signal_changer(crt.device, window, human, print))
            op.place = lambda: session.place_meter(prompt, window, col)
            res = session.calibrate(md, mon, procs, op, window, ui, on_step=lambda s: guard(),
                                    mode_back=lambda: displays.restore_mode(crt.device))
    finally:
        if window:
            window.close()
        displays.restore_mode(crt.device)
        t.close()
    if res.curve:
        curve.adopt(curve.describe(res.curve, crt))
    _report(res)


def _report(res):
    print(f"\nFinished. {len(res.adjustments)} automatic adjustments:")
    for name, target, reading in res.adjustments:
        print(f"  {name:<20} wanted {target}\n{'':23}got {reading}")
    if res.checks:
        print("The finished picture:" + ("" if not res.faults else "  NOT RIGHT"))
        for c in res.checks:
            print(f"  {c}" + (f"\n     {'; '.join(c.faults)}" if c.faults else ""))
    for note in res.notes:
        print(f"\nGood to know: {note}")
    print(f"Backup of the old settings: {res.backup}")


def cmd_demo(a):
    from .datafiles import load_model
    from .sim import START, SimColorimeter, SimDisplay, SimTransport, build_demo

    with tempfile.TemporaryDirectory() as tmp:
        md = load_model(build_demo(Path(tmp)), "DEMO")
        mon, display, ui = Monitor(SimTransport(md.bus, START), md.bus), SimDisplay(), ConsoleUi()
        col = SimColorimeter(mon, display)
        op = AutoOperator(col, session.HumanOperator(ui, display), lambda *x: None, 0, sleep=lambda s: None)
        res = session.calibrate(md, mon, [Procedure.load(md.procedure_path("demo_wb"))], op, display, ui,
                                sleep=lambda s: None, backup_folder=Path(tmp))
        _report(res)
        print(f"{col.readings} simulated readings. Nothing real was touched.")


def cmd_mcp(a):
    from . import ai

    if a.config:
        print(ai.config())
    else:
        ai.serve()


def cmd_tool(a):
    from . import ai

    if not a.name:
        for name, (needs, text, schema, _) in ai.TOOLS.items():
            print(f"{name}({', '.join(schema['properties'])})  [{needs}]\n    {text}")
        return
    try:
        out = ai.once(a.name, json.loads(a.arguments or "{}"))
    except ValueError as e:
        raise EasyDasError(f"The arguments are not JSON: {e}") from None
    print(json.dumps(out, indent=1, ensure_ascii=False))
    if out.get("finished") is False:
        raise EasyDasError(out["error"])


def cmd_curve(a):
    if a.what == "watch":
        return curve.watch()
    _attached_crt(a)
    if a.what in ("on", "off"):
        if not curve.active():
            raise EasyDasError("There is no curve yet. White balance makes one")
        curve.switch(a.what == "on")
    doc = curve.active()
    print("No curve" if not doc else f"Curve of {doc['made']}, {doc['tone']}, white {doc['white']:.0f} cd/m2: "
          + ("on" if doc["on"] else "off"))


def cmd_gui(a):
    from .gui import main as gui

    gui(a)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="easydas", description="Colorimeter-driven service calibration for Sony CRTs")
    p.add_argument("--version", action="version", version=__version__)
    p.set_defaults(func=cmd_gui, data=None, model=None, port=None, colorimeter="argyll", option=[])
    sub = p.add_subparsers(metavar="command")

    def add(name, func, text, *groups):
        c = sub.add_parser(name, help=text)
        c.set_defaults(func=func)
        if "data" in groups:
            c.add_argument("--data", help="use this WinDAS folder as it is, without verifying it")
            c.add_argument("--model", help="model, as on the label at the back. Default: the attached CRT")
            c.add_argument("--monitor", help="if there are several CRTs: a part of its name as shown by info")
        if "port" in groups:
            c.add_argument("--port", help="serial port of the service cable, or auto to look for the monitor on every port")
        if "col" in groups:
            c.add_argument("--colorimeter", default="argyll", help="driver name (default: argyll)")
            c.add_argument("--option", action="append", default=[], metavar="NAME=VALUE", help="driver option")
        return c

    add("gui", cmd_gui, "open the window (default)", "data", "port", "col")
    add("info", cmd_info, "list monitors, serial ports and colorimeters")
    c = add("import", cmd_import, "add Sony's procedures for geometry, focus and so on, from your own copy of WinDAS. Not needed for white balance")
    c.add_argument("source", help="the folder, or a .zip that contains it")
    add("demo", cmd_demo, "calibrate a simulated monitor")
    c = add("measure", cmd_measure, "take readings with the colorimeter", "col")
    c.add_argument("-n", "--count", type=int, default=1)
    c = add("pattern", cmd_pattern, "show a test pattern on the CRT")
    c.add_argument("number", type=int, choices=sorted(KINDS), help="0 crosshatch, 3 white, 13 window...")
    c.add_argument("--color", type=int, default=3, choices=[*range(7), *range(10, 17)])
    c.add_argument("--ire", type=int, default=100)
    c.add_argument("--box", type=int, default=50)
    add("probe", cmd_probe, "send one status read and see if a CR1 monitor answers", "port")
    c = add("dump", cmd_dump, "save all of a CR1 monitor's memory", "port")
    c.add_argument("--output")
    c = add("backup", cmd_backup, "save every named register", "data", "port")
    c.add_argument("--output")
    c = add("restore", cmd_restore, "write a register backup back", "data", "port")
    c.add_argument("file")
    c.add_argument("--save", action="store_true", help="also save permanently in the monitor")
    c.add_argument("--yes", action="store_true")
    add("models", cmd_models, "list the models that EasyDAS knows, by chassis")
    add("procedures", cmd_procedures, "list the model's procedures", "data")
    c = add("show", cmd_show, "print a procedure and which steps are automatic", "data")
    c.add_argument("name")
    c = add("mcp", cmd_mcp, "let an AI assistant use this program (Model Context Protocol on stdin and stdout)")
    c.add_argument("--config", action="store_true", help="print what to paste into the assistant's settings")
    c = add("tool", cmd_tool, "run one of the AI tools and print JSON; without a name: list them")
    c.add_argument("name", nargs="?")
    c.add_argument("arguments", nargs="?", help="a JSON object")
    c = add("curve", cmd_curve, "the video card's curve that belongs to the calibration")
    c.add_argument("what", nargs="?", default="status", choices=["status", "on", "off", "watch"])
    c = add("calibrate", cmd_calibrate, "back up, then run procedures", "data", "port", "col")
    c.add_argument("procedure", nargs="*", help="for example CR1-1. Default: the model's white balance")
    c.add_argument("--g2", type=int, choices=range(40, 221), metavar="40..220", help="with --unattended: start from this black "
                   "level instead of searching for it")
    c.add_argument("--unattended", action="store_true", help="the colorimeter is on the screen already: ask nothing, and put "
                   "all back if anything is unclear")
    c.add_argument("--yes", action="store_true", help="do not ask before starting")
    return p


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--pattern-window"]:  # the helper process of patterns.PatternWindow
        from .patterns import child

        child(argv[1], [int(x) for x in argv[2:6]], "as-is" not in argv[6:])
        return 0
    a = build_parser().parse_args(argv)
    try:
        a.func(a)
        return 0
    except EasyDasError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nStopped", file=sys.stderr)
        return 130
