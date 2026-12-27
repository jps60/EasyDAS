"""The window: a guided calibration, one step per page.

Work runs in a worker thread; the two sides talk only through queues.
"""
from __future__ import annotations

import gc
import json
import queue
import re
import sys
import threading
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, ttk

from . import EasyDasError, ai, backup, chime, clean_env, colorimeters, colors, crash, curve, displays, fonts, links, locks, phosphor, session, titlebar
from .autocal import AutoOperator
from .ecs import SerialTransport, connect, exit_service
from .guide_page import GuidePage
from .importer import import_from, status
from .patterns import Pattern, PatternWindow, Stage, examples
from .procedure import Cancelled
from .widgets import (ACCENT, BAD, BG, CARD, GOOD, LINE, LIT, MUTED, SIDE, TEXT, WARN, Button, card, check_row, font, label,
                      setup)

SETTINGS = Path.home() / "EasyDAS" / "settings.json"
WARM_SECONDS = 2 * 3600
NO_PORT = "Choose the port that the service cable is on"

PAGES = [("connect", "Connect"), ("warm", "Warm up"), ("look", "Check the picture"),
         ("calibrate", "White balance"), ("finish", "Finish")]
EXTRA = [("guide", "Adjust by hand"), ("screens", "Test screens"), ("advanced", "Advanced")]

THIS_ONE = Pattern(105)
SCREENS = [
    ("Black", Pattern(10), "In a dark room this should be truly black. A gray glow or thin slanted lines mean that the "
     "black level (G2) is too high. White balance corrects that."),
    ("Near black", Pattern(100), "Ten squares, from almost black to dark gray. At least 7 should be visible, "
     "on a completely black background. After a calibration with the curve on, all ten."),
    ("Gray steps", Pattern(2), "Sixteen bars from black to white. All should be a neutral gray, with no color tint."),
    ("White", Pattern(3), "Should be one even white, without colored patches. Colored patches: degauss from the "
     "monitor's menu first."),
    ("Grid", Pattern(0), "Lines should be straight, reach the edges evenly and look white. Colored fringes mean that "
     "the convergence is off."),
    ("Dots", Pattern(4), "Each dot should be sharp and white. Look at the corners as well as the middle."),
    ("Text", Pattern(1), "The letters should be equally sharp in the middle and in the corners."),
    ("Red", Pattern(3, 0), "One even red. Patches of another color are a purity fault: degauss first."),
    ("Green", Pattern(3, 1), "One even green."),
    ("Blue", Pattern(3, 2), "One even blue."),
]

STAGES = ["Black level", "9300K", "6500K", "5000K", "sRGB", "Check", "Curve"]


def stages_of(p, md) -> list[str]:
    """The big steps of a white balance, for the row at the top of its page."""
    if not hasattr(p, "adjusted"):  # a procedure from Sony's files
        return STAGES
    found = [stage_of(s.name) for s in p.steps]
    return list(dict.fromkeys(["Black level", *found])) + ([] if md.needs_person else ["Check", "Curve"])


def stage_of(name: str) -> str:
    """Which of them this belongs to. The names of our own stages end with the white: "Dark gray, 9300K"."""
    return "sRGB" if name.startswith("sRGB") else name.rpartition(", ")[2] if ", " in name else "Black level"


GUIDE = {  # plain words for the steps that need a person
    "screen size": ("Check the size of the picture",
                    ["The white area should fill the screen evenly.",
                     "If it looks right, change nothing and press OK. White balance does not depend on it."]),
    "warm-up": ("Let the monitor warm up", ["Colors drift until the monitor is warm. Sony asks for two hours.",
                                             "Press OK when it has been on that long."]),
}


WIND_DOWN = [("stopping", "Stop the calibration"), ("write", "Put the old settings back"),
             ("check", "Save them for good and check every one"), ("unlock", "Unlock the monitor's own buttons")]


def ago(seconds: float) -> str:
    m = int(seconds // 60)
    return f"{m // 60} h {m % 60:02} min" if m >= 60 else f"{m} min"


class Screens(threading.Thread):
    """Shows test screens while nothing else is going on, without blocking the window."""

    def __init__(self, crt, post):
        super().__init__(daemon=True)
        self.crt, self.post, self.q = crt, post, queue.Queue()
        self.start()

    def run(self):
        try:
            with colors.neutral(self.crt.device, lambda t: self.post(("log", t))) as hold:
                self._serve(hold)
        except EasyDasError as e:
            self.post(("screen", None))
            self.post(("error", str(e)))

    def _serve(self, hold):
        w, shown = None, None
        try:
            while True:
                try:
                    want = self.q.get(timeout=0.4)
                except queue.Empty:
                    if shown and not w.is_shown():  # clicked away
                        shown = None
                        self.post(("screen", None))
                    continue
                if want == "quit":
                    return
                if want is None:
                    if w:
                        w.hide()
                else:
                    if w is None:
                        if bad := hold():
                            self.post(("error", "These colors are not the real ones. " + " ".join(
                                f"{f.name}: {f.detail}." for f in bad)))
                        doc = curve.active()  # these are for judging the picture, so show it the way it is used
                        w = PatternWindow(self.crt.device, self.crt.rect, not (doc and doc["on"]))
                        w.let_dismiss()
                    w.show(want)
                shown = want
                self.post(("screen", want))
        finally:
            if w:
                w.close()

    def close(self):
        self.q.put("quit")
        self.join(8)


class App(GuidePage):
    def __init__(self, root: tk.Tk, args=None):
        self.root = root
        root.title("EasyDAS")
        self.k = setup(root)
        self.to_ui: queue.Queue = queue.Queue()
        self.answer: queue.Queue = queue.Queue()
        self.stop = threading.Event()
        self.worker: threading.Thread | None = None
        self.busy = ""  # what the worker is doing
        self.crt, self.covers, self.found = None, True, []
        self.md, self.ports = None, {}
        try:
            saved = json.loads(SETTINGS.read_text())
        except (OSError, ValueError):
            saved = {}

        def var(key, default=""):
            return tk.StringVar(value=getattr(args, key, None) or saved.get(key) or default)

        self.data = getattr(args, "data", None)
        self.port, self.model, self.driver = var("port"), var("model"), var("colorimeter", "argyll")
        self.tone = var("tone", "sRGB")
        self.monitor = saved.get("monitor", "")  # key of the one that was chosen
        self.names: list[str] | None = None  # the models WinDAS knows
        self.ai_seen = self._ai_size()
        self.at_login = tk.BooleanVar(value=saved.get("at_login", True))
        self.skip_size = tk.BooleanVar(value=True)
        self.warm_since = saved.get("warm_since")
        # What each check found: (state, detail)
        self.cable = ("todo", "Not checked yet")
        self.meter = ("todo", "Not checked yet")
        self.looked = False
        self.findings: list | None = None  # what changes colors on this PC
        self.card_checked = tk.BooleanVar(value=False)
        self.outcome = ("", "")
        self.leaving = False
        self.paused, self.pauses = threading.Event(), 0  # Esc: the run waits while this is set
        self.escapes, self.escape_at, self.escape_down = 0, 0.0, False
        self.rushed = False  # Esc was pressed often enough: put everything back without asking
        self.stage: Stage | None = None
        self.g2_help = False  # the instructions are on the CRT, not yet the squares
        self.result = self.ended = None
        self.run_state: dict = {}
        self.screens: Screens | None = None
        self.showing: Pattern | None = None
        self.banner: tuple[str, str] | None = None
        self.closing = False
        self.g2_seen = None
        self.called, self.asked_at = None, 0.0  # the last question that made a sound, and when
        self.log_file = SETTINGS.parent / "logs" / time.strftime("%Y%m%d-%H%M%S.txt")
        self.page, self.logbox, self.live, self.asking = "connect", None, {}, None

        self.failing = False  # showing an error right now: another one there must not start this over
        root.report_callback_exception = lambda kind, e, tb: self._window_error(e)
        self.cut_off = crash.begin(SETTINGS.parent, self.log_file)
        crash.forget_native()

        self._build()
        self.rescan()
        if self.cut_off:
            self._log_now(f"Last time the program was cut off while: {self.cut_off['doing'] or 'nothing was running'}. "
                          f"Report: {self.cut_off['report']}")
        self._place_window()
        root.protocol("WM_DELETE_WINDOW", self.close)
        # Garbage is collected in _tick only. Left to itself, Python may do that in the worker thread, and cleaning up
        # parts of a window there can freeze both threads.
        gc.disable()
        root.after(50, self._poll)
        root.after(1000, self._tick)
        if colors.NOTE.exists():  # the program did not get to this last time
            colors.put_back(self._log_now)

    # ------------------------------------------------------------ frame of the window
    def px(self, n):
        return round(n * self.k)

    def _place_window(self):
        """Open on a screen that is not the CRT, so that test screens do not hide the instructions."""
        w, h = self.px(1080), self.px(900)
        others = [d for d in self.found if not self.crt or d.device != self.crt.device]
        x, y, sw, sh = (sorted(others, key=lambda d: not d.primary) or self.found)[0].rect if self.found else (
            0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight())
        w, h = min(w, sw), min(h, sh - self.px(80))
        self.root.geometry(f"{w}x{h}+{x + (sw - w) // 2}+{y + max(0, (sh - h) // 2 - self.px(20))}")
        if self.root.state() != "withdrawn":  # tests keep it hidden
            self.root.update_idletasks()
            if sys.platform.startswith("linux"):
                self.root.attributes("-zoomed", True)
            else:
                self.root.state("zoomed")
        self.root.minsize(min(w, self.px(860)), min(h, self.px(640)))

    def _build(self):
        px = self.px
        self.bar = None
        ground = tuple(v >> 8 for v in self.root.winfo_rgb(SIDE))
        self.art = tk.PhotoImage(master=self.root, data=phosphor.corner(
            px(230), px(138), self.k, ground, 0.95, 0.2, (px(18), px(58))), format="ppm")
        if titlebar.available():
            try:
                self.bar = titlebar.TitleBar(self.root, self.art, (SIDE, px(230)), BG, MUTED, LIT, self.k, self.close)
                self.bar.pack(side="top", fill="x")
            except (OSError, AttributeError, tk.TclError) as e:  # keep the standard one
                print(f"Standard title bar: {e}")
        self.side = tk.Frame(self.root, bg=SIDE, width=px(230))
        self.side.pack(side="left", fill="y")
        self.side.pack_propagate(False)
        panes = tk.PanedWindow(self.root, orient="vertical", bg=LINE, sashwidth=px(5), bd=0, sashrelief="flat",
                               sashcursor="sb_v_double_arrow")
        panes.pack(side="left", fill="both", expand=True)
        main, low = tk.Frame(panes, bg=BG), tk.Frame(panes, bg=BG)
        panes.add(main, stretch="always", minsize=px(260))
        panes.add(low, stretch="never", height=px(190), minsize=px(90))
        head = tk.Frame(low, bg=BG, height=px(46))
        head.pack(fill="x", padx=px(28))
        head.pack_propagate(False)
        label(head, "Details", 10, MUTED, True).pack(side="left")
        self.stop_button = Button(head, "Stop", self.request_stop, "danger", self.k)
        frame = tk.Frame(low, bg=BG)
        frame.pack(fill="both", expand=True, padx=px(28), pady=(0, px(14)))
        self.logbox = tk.Text(frame, state="disabled", wrap="word", height=1, bg=CARD, fg=MUTED, relief="flat",
                              font=(fonts.MONO, 9), padx=px(10), pady=px(8), highlightthickness=0)
        bar = ttk.Scrollbar(frame, command=self.logbox.yview)
        self.logbox.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.logbox.pack(side="left", fill="both", expand=True)

        # The page scrolls when it does not fit
        self.canvas = tk.Canvas(main, bg=BG, highlightthickness=0)
        slide = ttk.Scrollbar(main, command=self.canvas.yview, style="Page.Vertical.TScrollbar")
        self.canvas.configure(yscrollcommand=slide.set)
        slide.pack(side="right", fill="y")
        self.canvas.pack(fill="both", expand=True, padx=(px(28), 0), pady=(px(22), px(10)))
        self.body = tk.Frame(self.canvas, bg=BG)
        item = self.canvas.create_window(0, 0, window=self.body, anchor="nw")
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(item, width=e.width - px(14)))
        self.body.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=(0, 0, e.width, e.height)))

        def wheel(e):
            if self.body.winfo_height() > self.canvas.winfo_height():
                self.canvas.yview_scroll(-e.delta // 120, "units")
        self.root.bind_all("<Key>", self._key)
        self.root.bind_all("<KeyRelease-Escape>", lambda e: setattr(self, "escape_down", False))
        self.root.bind_all("<MouseWheel>", lambda e: None if str(e.widget).startswith(str(self.logbox)) else wheel(e))

    def log(self, text):
        self.to_ui.put(("log", text))

    def _log_now(self, text):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", text + "\n")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")
        try:
            self.log_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%H:%M:%S')} {text}\n")
        except OSError:
            pass

    # ------------------------------------------------------------ what is done
    def warm_for(self) -> float:
        return max(0.0, time.time() - self.warm_since) if self.warm_since else 0.0

    def state(self, page) -> str:
        if page == "connect":
            both = {self.cable[0], self.meter[0]}
            return "good" if self.crt and both == {"good"} else "bad" if "bad" in both else "todo"
        if page == "warm":
            return "good" if self.warm_for() >= WARM_SECONDS else "busy" if self.warm_since else "todo"
        if page == "look":
            return "good" if self.looked else "todo"
        if page == "calibrate":
            return {"done": "good", "stopped": "warn"}.get(self.ended, "busy" if self.busy == "calibrate" else "todo")
        return "todo"

    def go(self, page):
        if self.busy in ("calibrate", "restore") and page != "calibrate":
            return
        if page not in ("look", "screens", "finish"):
            self.close_screens()
        self.page, self.banner = page, None
        if page in ("look", "calibrate", "screens"):
            self.look_at_colors()
        self.render()

    def look_at_colors(self):
        """Find out in the background what changes colors: it takes a moment."""
        if self.crt and not self.busy:
            device = self.crt.device
            threading.Thread(target=lambda: self.to_ui.put(("set", "findings", colors.check(device))), daemon=True).start()

    # ------------------------------------------------------------ drawing
    def _side(self):
        px = self.px
        for w in self.side.winfo_children():
            w.destroy()
        above = titlebar.height(self.k) if self.bar else 0  # that part of the picture is in the title bar
        top = tk.Canvas(self.side, bg=SIDE, width=px(230), height=px(138) - above, highlightthickness=0)
        top.pack(anchor="nw")
        top.create_image(0, -above, image=self.art, anchor="nw")
        if not self.crt:
            top.create_text(px(21), px(96) - above, text="No CRT chosen" if self.found else "No CRT found", anchor="nw", fill=WARN, font=font(10))

        def item(key, name, mark, color):
            here = key == self.page
            f = tk.Frame(self.side, bg=CARD if here else SIDE, cursor="hand2")
            f.pack(fill="x")
            edge = tk.Frame(f, bg=f["background"], width=px(9))
            edge.pack(side="left", fill="y")
            for i, c in enumerate(phosphor.STRIPES if here else ()):
                tk.Frame(edge, bg="#%02x%02x%02x" % tuple(round(v * 0.85) for v in c)).place(
                    x=px(3) * i, y=0, width=px(2), relheight=1)
            a = tk.Label(f, text=mark, width=3, fg=color, bg=f["background"], font=font(11, True))
            b = tk.Label(f, text=name, fg=TEXT if here else MUTED, bg=f["background"], font=font(11, here), anchor="w")
            a.pack(side="left", padx=(px(2), 0), pady=px(8))
            b.pack(side="left", fill="x", expand=True)
            for w in (f, a, b):
                w.bind("<Button-1>", lambda e: self.go(key))

        for i, (key, name) in enumerate(PAGES, 1):
            mark, color = {"good": ("✓", GOOD), "warn": ("!", WARN), "bad": ("!", BAD), "busy": ("…", ACCENT)}.get(
                self.state(key), (str(i), MUTED))
            item(key, name, mark, color)
        tk.Frame(self.side, bg=LINE, height=1).pack(fill="x", padx=px(20), pady=px(14))
        for key, name in EXTRA:
            item(key, name, "", MUTED)
        if not self.busy:
            foot = tk.Frame(self.side, bg=SIDE)
            foot.pack(side="bottom", fill="x", padx=px(20), pady=px(14))
            self.links(foot)

    def links(self, parent):
        def link(text, do):
            w = label(parent, text, 9, MUTED, cursor="hand2")
            w.pack(anchor="w", pady=self.px(1))
            w.bind("<Button-1>", lambda e: do())
            w.bind("<Enter>", lambda e: w.configure(fg=TEXT))
            w.bind("<Leave>", lambda e: w.configure(fg=MUTED))
        for text, url in (("GitHub", links.GITHUB), ("Buy me a coffee", links.COFFEE)):
            if url:
                link(text, lambda u=url: webbrowser.open(u))
        link("Credits", lambda: self.go("credits"))

    def page_credits(self):
        self.head("Credits", "This program stands on other people's work.")
        for name, url, text in (
                ("WinDAS-Decomp and SonyDAS-Decomp, by Shank Mods", links.DECOMP, "The protocols and the file formats were worked out there."),
                ("Besley, by The Besley Project Authors", "https://github.com/indestructible-type/Besley", "The typeface of the name in the corner."),
                ("ArgyllCMS, by Graeme Gill", links.ARGYLL, "Reads the colorimeters. Included as a separate program, under the "
                 "GNU AGPL 3.")):
            c = self.card(name)
            label(c, text, 10, MUTED, wrap=1).pack(fill="x", pady=(0, self.px(6)))
            self.button(c, url.split("//")[1].rstrip("/"), lambda u=url: webbrowser.open(u), side="top", anchor="w")
        c = self.card("Sony")
        label(c, "EasyDAS is not made or endorsed by Sony, and contains no files of Sony's. The chassis data and the recipes are its own.",
              10, MUTED, wrap=1).pack(fill="x")

    def render(self):
        self._side()
        for w in self.body.winfo_children():
            w.destroy()
        self.live = {}
        self.canvas.yview_moveto(0)
        if self.busy and self.busy != "restore" and self.run_state.get("phase") not in [k for k, _ in WIND_DOWN]:
            self.stop_button.pack(side="right")
        else:
            self.stop_button.pack_forget()
        if self.banner:
            kind, text = self.banner
            c = card(self.body, self.k, {"bad": BAD, "good": GOOD}[kind])
            c.pack(fill="x", pady=(0, self.px(14)))
            label(c, text, 10, wrap=1).pack(fill="x")
        if self.leaving:
            self._leave_card()
        old = None if self.busy else session.unfinished()
        if self.cut_off and self.cut_off["doing"] and not self.busy:
            self._cut_off_card(old)
        if old:
            c = card(self.body, self.k, BAD)
            c.pack(fill="x", pady=(0, self.px(14)))
            label(c, "The monitor still holds a mix of old and new settings", 12, bold=True).pack(fill="x")
            label(c, "A calibration was cut off before it could finish or put things back. Leave the monitor on. Check the "
                  "cable on the Connect page, then put the old settings back.", 10, MUTED, wrap=1).pack(fill="x", pady=(0, self.px(8)))
            Button(c, "Put the old settings back", lambda: self.do_restore(old, sure=True), "primary", self.k).pack(anchor="w")
        self.ask_at = tk.Frame(self.body, bg=BG)
        self.ask_at.pack(fill="x")
        if self.paused.is_set():
            self._paused_card()
        getattr(self, f"page_{self.page}")()
        if self.asking and not self.paused.is_set():
            self._show_ask()

    def _cut_off_card(self, old):
        c = card(self.body, self.k, WARN)
        c.pack(fill="x", pady=(0, self.px(14)))
        label(c, "EasyDAS did not close normally last time", 12, bold=True).pack(fill="x")
        label(c, f"It was cut off while {self.cut_off['doing']}: a crash, a power cut, or something else that ended it. "
              + ("What to do about the monitor is below." if old else
                 "The monitor was not left half changed, so you can simply start again."),
              10, MUTED, wrap=1).pack(fill="x", pady=(0, self.px(8)))
        f = tk.Frame(c, bg=CARD)
        f.pack(fill="x")

        def seen():
            self.cut_off = None
            self.render()
        if self.cut_off["report"]:
            self.button(f, "Show the report", lambda: show_file(self.cut_off["report"]))
        self.button(f, "OK", seen)

    def _window_error(self, e):
        """Something in the window itself went wrong. Keep the report, say so, and go on: the worker may be busy."""
        path = crash.report(e, "the window")
        if self.failing:
            return
        self.failing = True
        try:
            self._log_now(f"Unexpected error in the window: {e!r}. Report: {path}")
            self.banner = ("bad", f"Something went wrong in this window: {e!r}. "
                           + ("The work on the monitor goes on. " if self.busy else "") + f"The report is in {path}")
            self.render()
        except Exception as again:  # the page itself is what fails: the log line has to do
            crash.report(again, "showing an error")
        finally:
            self.failing = False

    def head(self, title, text):
        label(self.body, title, 20, bold=True).pack(fill="x")
        label(self.body, text, 11, MUTED, wrap=1).pack(fill="x", pady=(self.px(4), self.px(16)))

    def card(self, title=None):
        c = card(self.body, self.k)
        c.pack(fill="x", pady=(0, self.px(12)))
        if title:
            label(c, title, 12, bold=True).pack(fill="x", pady=(0, self.px(6)))
        return c

    def button(self, parent, text, command, kind="plain", on=None, **pack):
        b = Button(parent, text, command, kind, self.k)
        b.enable(not self.busy if on is None else on and not self.busy)
        b.pack(**{"side": "left", "padx": (0, self.px(8)), "pady": self.px(3), **pack})
        return b

    def steps(self, parent, lines):
        for i, t in enumerate(lines, 1):
            f = tk.Frame(parent, bg=parent["background"])
            f.pack(fill="x", pady=self.px(2))
            tk.Label(f, text=f"{i}.", width=3, fg=ACCENT, bg=f["background"], font=font(11, True)).pack(side="left", anchor="n")
            label(f, t, 11, wrap=1).pack(side="left", fill="x", expand=True)

    def next_bar(self, to, ready=True, text="Continue"):
        f = tk.Frame(self.body, bg=BG)
        f.pack(fill="x", pady=(self.px(4), 0))
        self.button(f, text, lambda: self.go(to), "primary" if ready else "plain", side="right", padx=0)

    # ------------------------------------------------------------ pages
    def files_card(self):
        """Sony's own files, for the procedures that EasyDAS has nothing of its own for. Nobody needs them for white balance."""
        c = self.card("Sony's other procedures")
        have = status()
        if self.busy == "files":
            check_row(c, "busy", "Looking for WinDAS and verifying it...", "", self.k)
        else:
            check_row(c, "good" if have else "todo", f"WinDAS: {have}" if have else "Not added",
                      "They are in the list above, if there are any for this model." if have else
                      "EasyDAS has everything it needs for white balance. Sony's WinDAS also has procedures for geometry, focus and convergence. "
                      "If you own a copy, you can add it here: the folder, or a .zip that contains it. It is only read, never run.", self.k)
        f = tk.Frame(c, bg=CARD)
        f.pack(fill="x", pady=(self.px(8), 0))
        self.button(f, "Choose a folder...", lambda: self.pick_files(False))
        self.button(f, "Choose a .zip...", lambda: self.pick_files(True))

    def pick_files(self, zipped):
        path = (filedialog.askopenfilename(title="A .zip that contains WinDAS", filetypes=[("Zip archive", "*.zip")])
                if zipped else filedialog.askdirectory(title="The WinDAS folder", mustexist=True))
        if path:
            self.do_import(Path(path))

    def do_import(self, path):
        def job():
            r = import_from(path, check=self._check_stop)
            self.log(f"Imported from {r.source}\n{r}")
            for what, names in (("missing", r.missing), ("different", r.different)):
                for n in names:
                    self.log(f"  {what}: {n}")
            self.to_ui.put(("imported",))
        self.start("files", job)

    def page_connect(self):
        self.head("Connect everything", "Three things have to answer before anything else can happen. "
                  "These checks only read. They change nothing in the monitor.")
        c = self.card()
        if self.crt:
            text = f"Shown on {self.crt.device.strip(chr(92) + '.')}, " + (f"model {self.md.mdl_name}" if self.md else "model not known: choose it below")
            if self.covers:
                text += ". It is the only screen in use, so test screens will cover this window for a moment"
            wb = session.white_balance(self.md) if self.md else None
            if self.md and wb not in session.TESTED:
                text += (". White balance has not been tested on this model yet, so keep an eye on it" if wb else
                         ". This model has no white balance procedure")
            if self.md and (other := session.says_otherwise(self.md, self.crt)):
                text = f"{other}. Choose \"Detect it\" below, unless you know better"
            right = check_row(c, "bad" if not self.md else "good" if wb in session.TESTED else "warn", self.crt.model, text, self.k)
        else:
            many = sum(displays.likely(d, self.names or ()) for d in self.found) > 1
            right = check_row(c, "bad", "Monitor", "Several CRTs are connected. Choose the one that the service cable goes to." if many
                              else "No Sony-type CRT was recognised. Turn it on and extend the desktop to it, then look again. If it "
                              "is on, choose it here: some adapters hide its name.", self.k)
        self.button(right, "Look again", self.rescan, padx=0)
        if len(self.found) > 1 or not self.crt:
            f = tk.Frame(c, bg=CARD)
            f.pack(fill="x", padx=(self.px(40), 0), pady=(0, self.px(4)))
            by_label = {d.label: d for d in sorted(self.found, key=lambda d: not displays.likely(d, self.names or ()))}
            pick = tk.StringVar(value=self.crt.label if self.crt else "Choose the monitor to calibrate")
            box = ttk.Combobox(f, textvariable=pick, values=list(by_label), state="disabled" if self.busy else "readonly", font=font(10))
            box.bind("<<ComboboxSelected>>", lambda e: self._monitor_chosen(by_label[pick.get()]))
            self.button(f, "Show me", lambda: self.show_screen(THIS_ONE), on=self.crt is not None, side="right", padx=0)
            box.pack(side="left", fill="x", expand=True, padx=(0, self.px(8)))
        if self.crt and self.names and (self.md is None or self.model.get().strip()):
            f = tk.Frame(c, bg=CARD)
            f.pack(fill="x", padx=(self.px(40), 0), pady=(0, self.px(8)))
            label(f, "Model, as on the label at the back", 10, MUTED).pack(side="left", padx=(0, self.px(8)))
            model = tk.StringVar(value=self.model.get() or "Choose")
            box = ttk.Combobox(f, textvariable=model, values=["Detect it", *sorted(set(self.names))], state="readonly", font=font(10))
            box.bind("<<ComboboxSelected>>", lambda e: self._model_chosen("" if model.get() == "Detect it" else model.get()))
            box.pack(side="left", fill="x", expand=True)

        right = check_row(c, "busy" if self.busy == "cable" else self.cable[0], "Service cable", self.cable[1], self.k)
        self.button(right, "Check", self.do_probe, "plain" if self.cable[0] == "good" else "primary", padx=0)
        box = ttk.Combobox(c, textvariable=self.port, values=list(self.ports), state="readonly", font=font(10))
        box.pack(fill="x", padx=(self.px(40), 0), pady=(0, self.px(8)))
        box.bind("<<ComboboxSelected>>", lambda e: self._port_changed())
        label(c, "Only the port chosen here is ever used, so other devices are left alone.", 9, MUTED).pack(
            fill="x", padx=(self.px(40), 0))

        right = check_row(c, "busy" if self.busy == "meter" else self.meter[0], "Colorimeter", self.meter[1], self.k)
        self.button(right, "Take a reading", self.do_measure, "plain" if self.meter[0] == "good" else "primary", padx=0)
        if self.cable[0] == "bad":
            t = self.card("If the monitor does not answer")
            self.steps(t, ["Is the monitor turned on, and is this the right port?",
                           "Cable to monitor: TXD goes to RXD, RXD to TXD, GND to GND. Leave +5V unconnected.",
                           "Using an Arduino as the adapter? Then RESET must be wired to GND, and same names go "
                           "together: RX to RXD, TX to TXD.",
                           "Still silent: turn the monitor off, swap the two data wires, and try again."])
        if self.meter[0] == "bad":
            t = self.card("If the colorimeter is not found")
            self.steps(t, ["Close other calibration programs: only one can use it at a time.",
                           "Some models, the DTP94 among them, need the USB driver from ArgyllCMS (argyllcms.com).",
                           "Unplug it, plug it in again, and take another reading."])
        self.next_bar("warm", self.state("connect") == "good")

    def _monitor_chosen(self, d):
        self.close_screens()
        if self.crt is None or d.key != self.crt.key:
            self.cable, self.looked, self.findings, self.warm_since = ("todo", "Not checked yet"), False, None, None
            self.model.set("")
        self.monitor = d.key
        self.rescan()
        self.save_settings()

    def _model_chosen(self, name):
        self.model.set(name)
        self.cable = ("todo", "Not checked yet")
        self.rescan()
        self.save_settings()

    def _port_changed(self):
        self.cable = ("todo", "Not checked yet")
        self.render()

    def page_warm(self):
        self.head("Let the monitor warm up", "Colors drift while a CRT warms up. Sony asks for two hours before white "
                  "balance. One hour is the least that makes sense.")
        c = self.card()
        self.live["warm"] = label(c, "", 24, bold=True)
        self.live["warm"].pack(fill="x")
        self.live["warm_text"] = label(c, "", 11, MUTED, wrap=1)
        self.live["warm_text"].pack(fill="x", pady=(0, self.px(8)))
        self.live["warm_bar"] = b = ttk.Progressbar(c, style="Bar.Horizontal.TProgressbar", maximum=WARM_SECONDS)
        b.pack(fill="x", pady=(0, self.px(10)))
        c = self.card("When was the monitor turned on?")
        f = tk.Frame(c, bg=CARD)
        f.pack(fill="x")
        for text, s in (("Just now", 0), ("30 minutes ago", 1800), ("1 hour ago", 3600), ("Over 2 hours ago", WARM_SECONDS)):
            self.button(f, text, lambda s=s: self.set_warm(s))
        c = self.card("Meanwhile")
        self.steps(c, ["Leave the monitor on, showing a normal picture. Do not let it go to sleep.",
                       "Wipe the middle of the glass with a soft dry cloth.",
                       "Plan to work in a dark room.",
                       "Look at the test screens on the next page."])
        self._tick_labels()
        self.next_bar("look", self.warm_for() >= WARM_SECONDS)

    def set_warm(self, seconds):
        self.warm_since = time.time() - seconds
        self.save_settings()
        self.render()

    def screen_buttons(self, parent, names=None):
        f = tk.Frame(parent, bg=parent["background"])
        f.pack(fill="x")
        shown = [s for s in SCREENS if not names or s[0] in names]
        for i, (name, p, _) in enumerate(shown):
            b = Button(f, name, lambda p=p: self.show_screen(p), "primary" if p == self.showing else "plain", self.k, 112)
            b.enable(not self.busy and self.crt is not None)
            b.grid(row=i // 5, column=i % 5, padx=(0, self.px(8)), pady=self.px(4), sticky="w")
        now = next((s for s in SCREENS if s[1] == self.showing), None)
        label(parent, now[2] if now else "Choose a screen. It opens on the CRT.", 11, TEXT if now else MUTED,
              wrap=1).pack(fill="x", pady=(self.px(10), self.px(6)))
        if now:
            f = tk.Frame(parent, bg=parent["background"])
            f.pack(fill="x")
            self.button(f, "  Hide test pattern  ", lambda: self.show_screen(None), "stop")
            label(f, "You can also click on the CRT or press Esc. Left and Right show the other patterns.", 10, MUTED).pack(side="left")

    def page_look(self):
        self.head("Check the picture", "Dim the room and look at these on the CRT. White balance fixes color tints and "
                  "gray blacks. It does not fix size, straightness, focus or colored fringes.")
        self.screen_buttons(self.card(), ("Black", "Near black", "Gray steps", "White", "Grid"))
        self.color_card()
        c = self.card("How does it look?")
        for what, then in (("Black glows gray, or grays and whites are tinted", "Continue. The next step corrects that."),
                           ("Crooked, wrong size, blurred, or colored fringes",
                            "Fix that first, from the monitor's own menu or with the procedures under Advanced.")):
            label(c, what, 11, bold=True).pack(fill="x")
            label(c, then, 10, MUTED, wrap=1).pack(fill="x", pady=(0, self.px(8)))
        f = tk.Frame(self.body, bg=BG)
        f.pack(fill="x", pady=(self.px(4), 0))
        self.button(f, "Shape and focus are fine, continue", self.looks_fine, "primary", side="right", padx=0)

    def color_card(self):
        c = self.card("Is this PC changing the colors?")
        if self.findings is None:
            check_row(c, "busy", "Looking...", "", self.k)
            return
        for f in self.findings:
            state = {"good": "good", "auto": "good", "block": "bad", "look": "good" if self.card_checked.get() else "warn"}[f.state]
            right = check_row(c, state, f.name, f.detail, self.k)
            if f is self.findings[0]:
                self.button(right, "Look again", self.look_at_colors, padx=0)
            elif f.state == "look" and not self.card_checked.get():
                self.button(right, "I checked it", lambda: (self.card_checked.set(True), self.render()), padx=0)

    def colors_ok(self) -> bool:
        return self.findings is not None and all(
            f.state in ("good", "auto") or f.state == "look" and self.card_checked.get() for f in self.findings)

    def looks_fine(self):
        self.looked = True
        self.go("calibrate")

    def page_screens(self):
        self.head("Test screens", "Show any of these on the CRT at any time.")
        self.screen_buttons(self.card())

    def page_calibrate(self):
        if self.busy in ("calibrate", "restore"):
            return self.page_running()
        old = bool(self.md and self.md.needs_person)
        self.head("White balance", "The program does each step that a colorimeter can judge. The black level is set by you." if old else
                  "You set the black level by eye, put the colorimeter on the screen, and the program does "
                  "the rest: 9300K, 6500K, 5000K and sRGB.")
        warm = self.warm_for()
        c = self.card("Before you start")
        check_row(c, self.state("connect") if self.state("connect") != "todo" else "bad", "Monitor, cable and colorimeter",
                  "All answer" if self.state("connect") == "good" else "Finish the checks on the Connect page", self.k)
        check_row(c, "good" if warm >= WARM_SECONDS else "warn", "Warmed up",
                  f"On for {ago(warm)}" if self.warm_since else "Say on the Warm up page when it was turned on", self.k)
        check_row(c, "good" if self.looked else "warn", "Picture checked",
                  "" if self.looked else "Shape and focus should be right first", self.k)
        self.color_card()
        f = tk.Frame(self.body, bg=BG)
        f.pack(fill="x", pady=(0, self.px(12)))
        label(f, "This writes to the monitor. Do not turn it off or unplug the cable while it runs.", 10, WARN).pack(side="left")
        self.button(f, "Start white balance", self.do_white_balance, "primary",
                    self.state("connect") == "good" and self.colors_ok(), side="right", padx=0)
        c = self.card("What will happen")
        self.steps(c, ["A fresh backup is made, and the program asks the monitor whether it has the settings of the chosen model.",
                       "When it is your turn, it says so and plays a chime. That is for the black level.",
                       "Everything with a number to reach is automatic. It can take an hour. Esc brings you back here at any time.",
                       "If a target cannot be reached, the program stops and asks you what to do."] if old else
                   ["A fresh backup is made.",
                       "On the CRT: instructions, then ten dark squares. Up and Down, then Enter.",
                       "On the CRT: a circle for the colorimeter. Put it there, then Enter.",
                       "The rest is automatic: the colors, the black level, and a curve for the video card that lifts the shadows. It "
                       "goes back over some steps, and it plays a chime when it is done. Esc brings you back here at any time. The screen will change brightness and color a lot: that is normal.",
                       "If a target cannot be reached, the program stops and asks you what to do."])
        for text, v in (("Leave the picture size alone (recommended)", self.skip_size),
                        *(() if old else [("Load the curve whenever Windows starts (recommended)", self.at_login)])):
            tk.Checkbutton(c, text=text, variable=v, bg=CARD, fg=TEXT, selectcolor=BG, activebackground=CARD,
                           activeforeground=TEXT, font=font(10), anchor="w", highlightthickness=0).pack(
                fill="x", pady=(self.px(6), 0))

    def page_winding_down(self):
        """Stopping, and putting the old settings back."""
        r, now = self.run_state, self.run_state["phase"]
        self.head("Closing safely" if self.closing else "Putting the old settings back",
                  "Leave the monitor on and the cable connected until this says that it is finished.")
        c = self.card()
        at = [k for k, _ in WIND_DOWN].index(now)
        for i, (key, text) in enumerate(WIND_DOWN):
            if key == "stopping" and self.busy == "restore":
                continue
            check_row(c, "good" if i < at else "busy" if i == at else "todo", text, "", self.k)
            if i == at and key in ("write", "check"):
                self.live["bar"] = b = ttk.Progressbar(c, style="Bar.Horizontal.TProgressbar", maximum=1)
                b["value"] = r.get("part", 0)
                b.pack(fill="x", padx=(self.px(40), 0), pady=self.px(6))

    def page_stopped(self):
        """How a calibration that did not finish has ended."""
        kind, text = self.outcome
        title, color = {"back": ("Your old settings are back", GOOD), "same": ("Nothing was changed", GOOD),
                        "mixed": ("The monitor keeps the mixed settings", WARN),
                        "broken": ("The old settings are NOT all back", BAD)}[kind]
        self.head("Stopped", "The calibration did not finish." if kind != "broken" else
                  "Do not turn the monitor off yet.")
        c = card(self.body, self.k, color)
        c.pack(fill="x", pady=(0, self.px(14)))
        label(c, title, 16, color, True).pack(fill="x")
        label(c, text, 11, wrap=1).pack(fill="x", pady=(self.px(4), self.px(10)))
        if kind != "broken":
            label(c, "It is safe to turn the monitor off, unplug the cable and close this program.", 11, bold=True, wrap=1).pack(
                fill="x", pady=(0, self.px(10)))
        f = tk.Frame(c, bg=CARD)
        f.pack(fill="x")
        close = Button(f, "Close EasyDAS", self.close, "primary" if self.closing and kind != "broken" else "plain", self.k)
        again = Button(f, "Back to white balance", lambda: self.go("calibrate"),
                       "plain" if self.closing or kind == "broken" else "primary", self.k)
        for b in (close, again):
            b.pack(side="left", padx=(0, self.px(8)))

    # ------------------------------------------------------------ Esc
    ESCAPES, ESCAPE_TIME = 4, 5.0  # how often, and how many seconds until it starts over

    def _escape(self):
        """First: the test pattern goes away and the run waits. Pressed on and on: put everything back."""
        phase = self.run_state.get("phase")
        if self.busy != "calibrate" or phase in [k for k, _ in WIND_DOWN]:
            return  # nothing can disturb the restore
        now = time.monotonic()
        if not self.paused.is_set():
            self.pause()
        elif now - self.escape_at > self.ESCAPE_TIME:
            self.escapes = 1  # long ago: count from the pause again
        self.escapes, self.escape_at = self.escapes + 1, now
        if self.escapes >= self.ESCAPES:
            self.stop_and_restore()
        else:
            self.render()

    def pause(self):
        self.pauses += 1
        self.paused.set()
        self.escapes = 0
        if self.stage:
            try:
                self.stage.pause()
            except EasyDasError as e:
                self._log_now(str(e))
        self._log_now("Paused")
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def resume(self):
        self.escapes = 0
        self.paused.clear()
        self._log_now("Going on")
        if self.stage:
            try:
                self.stage.resume()
            except EasyDasError as e:
                self._log_now(str(e))
        self.asked_at = time.monotonic()
        self.render()

    def stop_and_restore(self):
        self.rushed = True
        self.request_stop()

    def _paused_card(self):
        c = card(self.ask_at, self.k, WARN)
        c.pack(fill="x", pady=(0, self.px(16)))
        left = self.ESCAPES - self.escapes
        if self.escapes >= 2:
            label(c, f"Press Esc {left} more time{'s' if left > 1 else ''} to restore your old settings", 24, WARN, True,
                  wrap=1).pack(fill="x")
            label(c, "Or press Enter to go on with the calibration.", 13, wrap=1).pack(fill="x", pady=(self.px(4), self.px(12)))
        else:
            label(c, "Paused", 24, WARN, True).pack(fill="x")
            label(c, "The monitor holds a mix of old and new settings, so do not turn it off yet. Go on, or stop and get your "
                  "old settings back.", 13, wrap=1).pack(fill="x", pady=(self.px(4), self.px(12)))
        f = tk.Frame(c, bg=CARD)
        f.pack(fill="x")
        Button(f, "Continue (Enter)", self.resume, "primary", self.k).pack(side="left", padx=(0, self.px(8)))
        Button(f, "Stop and put my old settings back", self.stop_and_restore, "danger", self.k).pack(side="left")

    def covers_now(self) -> bool:
        """Is the CRT the only screen at this moment? The others may be turned off in the middle of a run."""
        try:
            return session.covers_everything(displays.list_displays())
        except EasyDasError:
            return self.covers

    def blind(self, s) -> bool:
        """Can this step be done with just the pattern on the CRT and the keyboard?"""
        return bool(s.adjust) and not s.trouble

    def _leave_card(self):
        c = card(self.body, self.k, WARN)
        c.pack(fill="x", pady=(0, self.px(14)))
        label(c, "Close EasyDAS now?", 15, bold=True).pack(fill="x")
        label(c, "A calibration is running, and the monitor holds a mix of old and new settings. Closing means: stop, put "
              "all the old settings back, save and check them. You will see each step, and be told when it is safe.", 11,
              wrap=1).pack(fill="x", pady=(self.px(4), self.px(10)))
        f = tk.Frame(c, bg=CARD)
        f.pack(fill="x")
        Button(f, "Stop, put everything back, then close", self.leave, "danger", self.k).pack(side="left", padx=(0, self.px(8)))
        Button(f, "Keep calibrating", self.stay, "primary", self.k).pack(side="left")

    def leave(self):
        self.leaving, self.closing = False, True
        self.request_stop()

    def stay(self):
        self.leaving = False
        self.render()

    def page_running(self):
        r = self.run_state
        if r.get("phase") in [k for k, _ in WIND_DOWN]:
            return self.page_winding_down()
        self.head(r.get("title", "Working"), "Do not turn the monitor off or unplug anything.")
        c = self.card()
        if r.get("stages"):
            f = tk.Frame(c, bg=CARD)
            f.pack(fill="x", pady=(0, self.px(12)))
            for i, name in enumerate(["Backup", *r["stages"]]):
                at = r["stage"]
                mark, color = ("✓", GOOD) if i < at else ("●", ACCENT) if i == at else ("○", MUTED)
                tk.Label(f, text=f"{mark} {name}", fg=color, bg=CARD, font=font(10, i == at)).pack(
                    side="left", padx=(0, self.px(18)))
        self.live["doing"] = label(c, r.get("doing", ""), 13, bold=True)
        self.live["doing"].pack(fill="x")
        self.live["bar"] = b = ttk.Progressbar(c, style="Bar.Horizontal.TProgressbar", maximum=1)
        if r.get("stage") == 0:
            b.pack(fill="x", pady=self.px(8))
            b["value"] = r.get("part", 0)
        g = tk.Frame(c, bg=CARD)
        g.pack(fill="x", pady=(self.px(10), 0))
        for i, h in enumerate(("", "x", "y", "Brightness (cd/m²)")):
            tk.Label(g, text=h, fg=MUTED, bg=CARD, font=font(10), anchor="w").grid(row=0, column=i, sticky="w")
            g.columnconfigure(i, minsize=self.px(90 if i == 0 else 170))
        self.live["grid"] = {}
        for j, name in enumerate(("Target", "Reading"), 1):
            tk.Label(g, text=name, fg=MUTED, bg=CARD, font=font(11), anchor="w", width=10).grid(row=j, column=0, sticky="w")
            for i in range(3):
                w = tk.Label(g, text="-", fg=TEXT, bg=CARD, font=font(13, True), anchor="w")
                w.grid(row=j, column=i + 1, sticky="w")
                self.live["grid"][name, i] = w
        self.live["time"] = label(c, "", 10, MUTED)
        self.live["time"].pack(fill="x", pady=(self.px(10), 0))
        self._numbers()
        self._tick_labels()

    def _numbers(self):
        grid = self.live.get("grid")
        if not grid:
            return
        t, r = self.run_state.get("goal"), self.run_state.get("reading")
        for i, (key, digits) in enumerate((("x", 3), ("y", 3), ("Y", 1))):
            want = getattr(t, key) if t else None
            grid["Target", i].configure(text=f"{want[0]:.{digits}f} ±{want[1]:g}" if want else "-")
            got = getattr(r, key) if r else None
            ok = want and got is not None and abs(got - want[0]) <= want[1]
            grid["Reading", i].configure(text=f"{got:.{digits}f}" if got is not None else "-",
                                         fg=(GOOD if ok else WARN) if want else TEXT)

    def curve_card(self, made=None):
        doc = curve.active()
        if not doc:
            return
        c = self.card("Shadows")
        label(c, "A curve in the video card lifts the shadows, so that black can be really black. It belongs to this calibration and to "
              "this PC: another computer or a console on this monitor will show darker shadows.", 10, MUTED, wrap=1).pack(fill="x")
        if made:
            g = tk.Frame(c, bg=CARD)
            g.pack(fill="x", pady=(self.px(8), 0))
            for i, (lv, want, got, _) in enumerate([("Gray", "Wanted", "Got", 0), *made.checks]):
                for j, v in enumerate((lv, want, got)):
                    label(g, v if not i else f"{v:.2f}" if j else str(v), 10, MUTED if not i or j < 2 else GOOD).grid(
                        row=j, column=i, sticky="w", padx=(0, self.px(18)))
        f = tk.Frame(c, bg=CARD)
        f.pack(fill="x", pady=(self.px(8), 0))

        def flip():
            self.close_screens()  # the next one is opened with, or without, the curve
            curve.switch(not doc["on"])
            self.render()
        check_row(f, "good" if doc["on"] else "warn", "On" + (", also after a restart" if doc.get("at_login", True) else "")
                  if doc["on"] else "Off", "Compare with and without it on your own pictures.", self.k)
        self.button(f, "Turn it off" if doc["on"] else "Turn it on", flip)

    def page_finish(self):
        if self.ended != "done":
            self.head("Finish", "This page compares the result once white balance has finished.")
            self.next_bar("calibrate", True, "Go to White balance")
            return
        res = self.result
        if res.faults:
            self.head("Finished, but the picture is not right", "The adjustments were made, but the check at the end found "
                      "something wrong. Your old settings are one click away.")
            c = card(self.body, self.k, BAD)
            c.pack(fill="x", pady=(0, self.px(12)))
            for f in res.faults:
                label(c, f, 12, BAD, True, wrap=1).pack(fill="x")
            Button(c, "Put the old settings back", lambda: self.do_restore(res.backup), "danger", self.k).pack(
                anchor="w", pady=(self.px(8), 0))
        elif res.checks:
            self.head("Finished", "Checked at the end: white and black are right in every preset.")
        else:
            last = {n: t.met(x) for n, t, x in res.adjustments}
            self.head("Finished", f"{sum(last.values())} of {len(last)} automatic adjustments are on target. The finished "
                      "picture was not checked.")
        if res.checks:
            c = self.card("How it looks now")
            g = tk.Frame(c, bg=CARD)
            g.pack(fill="x")
            for j, row in enumerate([("", "White", "Brightness", "Black"), *(
                    (k.preset, f"x={k.white.x:.3f} y={k.white.y:.3f}", f"{k.white.Y:.0f} cd/m\u00b2",
                     f"{k.black.Y:.2f} cd/m\u00b2") for k in res.checks)]):
                for i, text in enumerate(row):
                    bad = j and res.checks[j - 1].faults
                    label(g, text, 11, MUTED if not j else BAD if bad else GOOD if i else TEXT, bool(j) and not i).grid(
                        row=j, column=i, sticky="w", padx=(0, self.px(26)), pady=self.px(1))
        if res.curve:
            self.curve_card(res.curve)
        if res.notes:
            c = card(self.body, self.k, WARN)
            c.pack(fill="x", pady=(0, self.px(12)))
            label(c, "Good to know", 12, WARN, True).pack(fill="x")
            for note in res.notes:
                label(c, note, 11, wrap=1).pack(fill="x", pady=(self.px(4), 0))
        self.screen_buttons(self.card("See for yourself"), ("Black", "Near black", "Gray steps", "White", "Grid"))
        c = self.card("Last checks")
        self.steps(c, ["Take the colorimeter off the screen.",
                       *(["Choose the color temperature that you want from the monitor's own menu."] if self.md and self.md.needs_person else
                         ["The monitor is now on 6500K with full contrast. Leave its brightness, contrast and color alone: they are part "
                          "of the calibration.",
                          "Open the monitor's own menu with its front buttons. If it stays locked, turn the "
                          "monitor off and on."]),
                       "Turn the monitor off and on again. The new colors should still be there."])
        c = self.card("Results")
        g = tk.Frame(c, bg=CARD)
        g.pack(fill="x")
        last = {n: (t, r) for n, t, r in res.adjustments}
        for j, (n, (t, r)) in enumerate(last.items()):
            for i, (text, color) in enumerate(((n, TEXT), (str(t), MUTED), (str(r), GOOD if t.met(r) else WARN))):
                tk.Label(g, text=text, fg=color, bg=CARD, font=font(9), anchor="w").grid(
                    row=j, column=i, sticky="w", padx=(0, self.px(16)), pady=self.px(1))
        c = self.card("Not happy with it?")
        label(c, f"The old settings are in {res.backup}", 10, MUTED, wrap=1).pack(fill="x", pady=(0, self.px(6)))
        f = tk.Frame(c, bg=CARD)
        f.pack(fill="x")
        self.button(f, "Put the old settings back", lambda: self.do_restore(res.backup), "danger")
        if links.GITHUB or links.COFFEE:
            self.links(self.card("If this helped"))

    def page_advanced(self):
        self.head("Advanced", "For people who know what they do. Steps that a colorimeter cannot judge are left to you. A backup is "
                  "made before each run.")
        c = self.card("Procedures")
        self.listbox = lb = tk.Listbox(c, selectmode="extended", height=min(15, len(self.procs()) or 1), bg=BG, fg=TEXT,
                                       selectbackground=ACCENT, relief="flat", highlightthickness=1, activestyle="none",
                                       highlightbackground=LINE, font=(fonts.MONO, 10), exportselection=False)
        for name, title, bad, _ in self.procs():
            lb.insert("end", f" {name:<14} {title}" + ("   (cannot run yet)" if bad else ""))
        lb.pack(fill="x", pady=(0, self.px(8)))
        f = tk.Frame(c, bg=CARD)
        f.pack(fill="x")
        self.button(f, "Run selected", self.do_selected)
        label(f, "Ctrl-click for several. They run from top to bottom.", 10, MUTED).pack(side="left")
        self.files_card()
        c = self.card("Backups")
        f = tk.Frame(c, bg=CARD)
        f.pack(fill="x")
        self.button(f, "Back up now", self.do_backup)
        self.button(f, "Restore a backup...", self.pick_restore)
        self.button(f, "Copy all memory", self.do_dump)
        if self.busy == "backup":
            self.live["bar"] = b = ttk.Progressbar(c, style="Bar.Horizontal.TProgressbar", maximum=1)
            b.pack(fill="x", pady=self.px(8))
        label(c, f"Backups are kept in {backup.FOLDER}. Each run makes its own.", 10, MUTED, wrap=1).pack(fill="x")
        c = self.card("Setup")
        for text, var, values in (("Colorimeter driver", self.driver, sorted(colorimeters.drivers())),
                                  ("Curve", self.tone, [*curve.TONES, "None"]),
                                  ("Model (empty: detect)", self.model, None)):
            f = tk.Frame(c, bg=CARD)
            f.pack(fill="x", pady=self.px(3))
            label(f, text, 10, MUTED, width=22).pack(side="left")
            if values:
                w = ttk.Combobox(f, textvariable=var, values=values, state="readonly", font=font(10))
                if var is self.driver:
                    w.bind("<<ComboboxSelected>>", lambda e: setattr(self, "meter", ("todo", "Not checked yet")))
            else:
                w = tk.Entry(f, textvariable=var, bg=BG, fg=TEXT, insertbackground=TEXT, relief="flat", font=font(10),
                             highlightthickness=1, highlightbackground=LINE)
            w.pack(side="left", fill="x", expand=True, ipady=self.px(3))
            if not values:
                self.button(f, "Load", self.rescan, padx=(self.px(8), 0))
        for e in colorimeters.load_errors:
            label(c, f"Colorimeter module failed to load: {e}", 10, BAD, wrap=1).pack(fill="x")
        self.curve_card()
        self.ai_card()

    def ai_card(self):
        now = ai.allowed()
        c = self.card("AI assistants")
        label(c, "An assistant such as Claude can use this program: look at settings, measure, and help to find out what is wrong. It "
              "can only change something while you allow it here, for two hours at a time. The settings that protect the monitor "
              "are always out of its reach, and what it does is shown in Details below.", 10, MUTED, wrap=1).pack(fill="x")
        f = tk.Frame(c, bg=CARD)
        f.pack(fill="x", pady=self.px(6))
        for text, level in (("Only look", None), ("Try changes", "try"), ("Try and save", "save")):
            self.button(f, text, lambda v=level: (ai.allow(v), self.render()), "stop" if level and level == now else
                        "primary" if level == now else "plain")
        label(c, {None: "It can look and measure, and change nothing.", "try": "It can change picture settings. They are undone when it "
                  "disconnects.", "save": "It can also save changes, run a calibration and put backups back."}[now], 10,
              WARN if now else MUTED, wrap=1).pack(fill="x")
        f = tk.Frame(c, bg=CARD)
        f.pack(fill="x", pady=(self.px(6), 0))

        def copy():
            self.root.clipboard_clear()
            self.root.clipboard_append(ai.config())
            self._log_now("Copied. Paste it into the MCP settings of your assistant")
        self.button(f, "Copy the setup for an assistant", copy, on=True)

    @staticmethod
    def _ai_size() -> int:
        try:
            return ai.log_file().stat().st_size
        except OSError:
            return 0

    def _follow_ai(self):
        """Show what an assistant does in another process."""
        size = self._ai_size()
        if size < self.ai_seen:  # a new day, a new file
            self.ai_seen = 0
        if size > self.ai_seen:
            with open(ai.log_file(), encoding="utf-8", errors="replace") as f:
                f.seek(self.ai_seen)
                text = f.read(20000)
                self.ai_seen = f.tell()
            for line in text.splitlines()[-40:]:
                self._log_now(line)

    # ------------------------------------------------------------ setup
    def rescan(self):
        self.banner = None
        try:
            self.found = displays.list_displays()
        except EasyDasError as e:
            self.found, self.banner = [], ("bad", str(e))
        if not self.names:
            self.names = session.model_names(self.data)
        self.crt = displays.find_crt(self.found, self.monitor, self.names or ())
        self.covers = session.covers_everything(self.found)
        curve.use(self.crt)
        curve.refresh()
        self.ports = {f"{p}  {d}": p for p, d in session.list_ports()}
        known = {p: text for text, p in self.ports.items()}
        have = self._port_name()
        self.port.set(known.get(have) or (next(iter(self.ports)) if len(self.ports) == 1 else
                                          NO_PORT if self.ports else "No serial port found. Plug in the cable, then look again"))
        self.md, self._procs = None, None
        if self.crt or self.model.get().strip():
            try:
                self.md = session.choose_model(self.data, self.model.get().strip() or None, self.crt)
                self._log_now(f"Loaded {self.md.mdl_name}, chassis {self.md.chassis.name}")
            except (EasyDasError, OSError) as e:
                self.banner = ("bad", str(e))
        self.render()

    def procs(self):
        """(name, title, reason it cannot run, model data it belongs to) of every procedure for this model."""
        if self._procs is None and self.md:
            self._procs = []
            sony = None if self.data else session.sony_model(self.md.mdl_name)
            for md in filter(None, (self.md, sony)):
                for name in md.model.procedures + md.model.touch_up:
                    try:
                        p = md.load_procedure(name)
                        self._procs.append((name, p.title + (" (Sony's)" if md is sony else ""), (p.check(md) or [""])[0], md))
                    except EasyDasError as e:
                        self._procs.append((name, "(missing)", str(e), md))
        return self._procs or []

    def _port_name(self):
        p = self.port.get()
        if p in self.ports:
            return self.ports[p]
        return p if re.fullmatch(r"COM\d+|/dev/\S+", p) else ""

    # ------------------------------------------------------------ worker
    def start(self, kind, job):
        """Run job() in the worker thread. Read all widgets before calling this."""
        if self.worker and self.worker.is_alive():
            return
        alone = kind in ("meter", "files", "guide")  # needs no service cable
        if self.md is None and not alone:
            self.banner = ("bad", "The monitor's model data is not loaded. See the Connect page.")
            return self.render()
        if not alone and not self._port_name():
            self.banner = ("bad", "Choose the port of the service cable on the Connect page first.")
            return self.render()
        self.close_screens()
        self.stop.clear()
        while not self.answer.empty():
            self.answer.get_nowait()
        self.busy, self.banner, self.asking, self.closing, self.leaving = kind, None, None, False, False
        self.rushed, self.escapes = False, 0
        self.paused.clear()
        if kind not in ("calibrate", "restore"):
            self.run_state = {}
        if self.bar and kind in ("calibrate", "restore"):
            self.bar.set_shutdown_reason("The monitor holds a mix of old and new settings. Stop in EasyDAS first")

        def body():
            crash.doing({"calibrate": "calibrating the monitor", "restore": "putting settings back into the monitor",
                         "meter": "checking the colorimeter", "guide": "adjusting by hand", "cable": "checking the cable"}.get(kind, f"working ({kind})"))
            try:
                job()
            except Exception as e:  # show all of them: a silent dead worker would look like a hang
                known = isinstance(e, (EasyDasError, OSError, ValueError))
                text = str(e) if known else f"Unexpected error: {e!r}. The report is in {crash.report(e, kind)}"
                self.log(text if isinstance(e, Cancelled) or not known else f"Error: {text}")
                self.to_ui.put(("failed", kind, text, "broken" if isinstance(e, session.Unfinished) else
                                getattr(e, "monitor", "same")))
            finally:
                crash.doing("")
                self.to_ui.put(("done",))

        self.worker = threading.Thread(target=body)
        self.worker.start()
        self.render()

    def request_stop(self):
        if self.stop.is_set() or self.run_state.get("phase") in [k for k, _ in WIND_DOWN]:
            return  # already on its way
        self.stop.set()
        self.paused.clear()
        self.answer.put(None)
        self._log_now("Stopping at the next safe point...")
        if self.busy == "calibrate":
            self.run_state["phase"], self.asking = "stopping", None
            self.render()

    def _check_stop(self):
        while self.paused.is_set() and not self.stop.wait(0.03):
            pass
        if self.stop.is_set():
            raise Cancelled("Stopped by you")

    def _ask(self, *msg):
        self._check_stop()
        self.to_ui.put(("ask", *msg))
        r = self.answer.get()
        self._check_stop()
        return r

    # The Ui that session.HumanOperator talks to (called from the worker)
    def action(self, s, values, info):
        title = s.title.lower()
        if title == "warm-up" and self.warm_for() >= WARM_SECONDS:
            self.log("      the monitor is warm already")
            return "press", "OK"
        if title == "screen size" and self.run_state.get("skip_size"):
            self.log("      leaving the picture size alone")
            return "press", "OK"
        return self._ask("action", s, values, info)

    def confirm(self, text):
        with session.uncovered(self.stage, self.covers_now):
            return self._ask("choice", text, [("Yes, go on", True, "primary"), ("No, stop", False, "plain")])

    def confirm_restore(self, text):
        self.stop.clear()  # Stop was obeyed; this question comes after it
        while not self.answer.empty():
            self.answer.get_nowait()
        if self.closing or self.rushed:
            return True  # that is what was promised
        return self._ask("choice", text, [("Yes, put them back", True, "primary"), ("No, leave it as it is", False, "plain")])

    def prompt(self, text):
        return self._ask("prompt", text)

    # ------------------------------------------------------------ jobs
    def _with_port(self, port, f):
        t = SerialTransport(port)
        try:
            return f(t)
        finally:
            t.close()

    def do_probe(self):
        port = self._port_name()

        md = self.md

        def job():
            said = self._with_port(port, lambda t: session.say_hello(t, md))
            self.log(f"The monitor answers on {port} ({said})")
            self.to_ui.put(("set", "cable", ("good", f"The monitor answers on {port}")))
        self.start("cable", job)

    def do_measure(self):
        driver = self.driver.get()

        def job():
            with colorimeters.create(driver, self.prompt) as c:
                r = c.measure()
            self.log(str(r))
            self.to_ui.put(("set", "meter", ("good", f"Works. It reads {r.Y:.2f} cd/m² where it is now")))
        self.start("meter", job)

    def do_dump(self):
        port, path = self._port_name(), backup.new_path("raw")

        def progress(name):
            self._check_stop()
            self.log(f"  reading {name}")

        def job():
            self._with_port(port, lambda t: backup.raw_dump(t, path, progress))
            self.log(f"Saved {path}")
            self.to_ui.put(("note", f"Saved {path}"))
        self.start("dump", job)

    def do_backup(self):
        md, port = self.md, self._port_name()

        def progress(i, n):
            self._check_stop()
            if i % 10 == 0:
                self.to_ui.put(("part", i / n))

        def job():
            path = backup.new_path(md.chassis.name)

            def run(t):
                mon = md.open(t)
                connect(mon, md.chassis)
                return backup.save_registers(mon, md, path, progress=progress)
            failed = self._with_port(port, run)
            self.log(f"Saved {path}")
            self.to_ui.put(("note", f"Saved {path}"))
            if failed:
                self.log("Could not read:\n  " + "\n  ".join(failed))
                raise EasyDasError(f"Saved {path}, but {len(failed)} settings could not be read. See the details.")
        self.start("backup", job)

    def pick_restore(self):
        path = filedialog.askopenfilename(initialdir=backup.FOLDER, filetypes=[("Register backup", "*.json")])
        if path:
            self.do_restore(Path(path))

    def do_restore(self, path, sure=False):
        md, port = self.md, self._port_name()
        self.run_state = dict(phase="write", part=0, since=time.time())

        def job():
            if not sure and not self._ask("choice", f"Put the settings in {Path(path).name} back into the monitor, for good?",
                                          [("Yes, put them back", True, "primary"), ("Cancel", False, "plain")]):
                return

            def run(t):
                mon = md.open(t, True)
                connect(mon, md.chassis)
                back = session.put_back(md, mon, Path(path), self.log, on_phase=self._phase)
                exit_service(mon, md.chassis)
                return back
            self.to_ui.put(("restored", str(self._with_port(port, run))))
        self.page = "calibrate"
        self.start("restore", job)

    def _phase(self, phase, part):
        """From the worker: what is going on. Not every step, or the window would be swamped."""
        if phase in ("backup", "run", "verify", "curve"):
            self._check_stop()
        now = phase, round(part, 2)
        if now != getattr(self, "_last_phase", None):
            self._last_phase = now
            self.to_ui.put(("phase", phase, part))

    def do_white_balance(self):
        name = session.white_balance(self.md) if self.md else None
        if not name:
            self.banner = ("bad", "There is no white balance procedure for this model.")
            return self.render()
        self.calibrate([name])

    def do_selected(self):
        chosen = [self.procs()[i] for i in self.listbox.curselection()]
        if len({id(p[3]) for p in chosen}) > 1:
            self.banner = ("bad", "Run EasyDAS's own procedures and Sony's one after the other, not together.")
            return self.render()
        self.calibrate([p[0] for p in chosen], ask=True, md=chosen[0][3] if chosen else None)

    def calibrate(self, names, ask=False, md=None):
        md, port, driver, crt, covers = md or self.md, self._port_name(), self.driver.get(), self.crt, self.covers
        try:
            if crt is None:
                raise EasyDasError("No Sony-type CRT is active. See the Connect page.")
            if not names:
                raise EasyDasError("Choose a procedure first.")
            procs = [md.load_procedure(n) for n in names]
        except (EasyDasError, OSError) as e:
            self.banner = ("bad", str(e))
            return self.render()
        wb = names == [session.white_balance(md)]
        self.run_state = dict(title=procs[0].title.strip() if len(procs) == 1 else f"{len(procs)} procedures", stage=0,
                              phase="backup", stages=wb and stages_of(procs[0], md), white=wb, doing="Backing up", since=time.time(), skip_size=wb and self.skip_size.get())
        self.ended, self.page, self.aim = None, "calibrate", self.tone.get()
        self.login = self.at_login.get()

        def job():
            if ask and not self.confirm("This writes to the monitor's service memory, after a backup:\n\n"
                                        + "\n".join(f"{p.name}  {p.title}" for p in procs)):
                raise Cancelled("Nothing was changed")
            if (other := session.says_otherwise(md, crt)) and not self.confirm(f"{other}. Wrong values can spoil the picture. Go on anyway?"):
                raise Cancelled("Nothing was changed")
            self._with_port(port, lambda t: self._calibrate(t, md, procs, driver, crt, covers))
        self.start("calibrate", job)

    def _calibrate(self, t, md, procs, driver, crt, covers):
        stage, login = None, self.login

        def log(text):
            self._check_stop()
            self.log(text)

        def prompt(text):  # needs the program's window
            with session.uncovered(stage, self.covers_now):
                return self.prompt(text)

        app = self

        class Gated:
            """The colorimeter, but a reading during which the pattern was taken away is made again."""

            def measure(self):
                while True:
                    app._check_stop()
                    count = app.pauses
                    r = col.measure()
                    app._check_stop()
                    if count == app.pauses:
                        return r
                    app.log("      reading again after the pause")
                    time.sleep(1.5)

        try:
            stage = self.stage = Stage(PatternWindow(crt.device, crt.rect))
            self.to_ui.put(("focus",))
            with colors.neutral(crt.device, self.log) as hold, colorimeters.create(driver, prompt) as col:
                guard = session.color_guard(hold, self)
                guard()
                meter = Gated()
                human = session.HumanOperator(self, stage, self.covers_now, meter)
                op = AutoOperator(meter, human, session.signal_changer(crt.device, stage, human, log), log=log)
                op.tone = self.aim if self.aim in curve.TONES else ""
                op.place = lambda: session.place_meter(self.prompt, stage, meter, log)
                measure = op.measure

                def stoppable():
                    self._check_stop()
                    guard()
                    r = measure()
                    self.to_ui.put(("reading", op.goal, r))
                    return r
                op.measure = stoppable

                def on_step(s):
                    self._check_stop()
                    guard()
                    if s.name:
                        self.to_ui.put(("step", s.name))
                res = session.calibrate(md, md.open(t), procs, op, stage, self, self.log, on_step=on_step,
                                        on_phase=self._phase, mode_back=lambda: displays.restore_mode(crt.device))
            for note in res.notes:
                self.log(f"Good to know: {note}")
            self.log("Finished. Automatic adjustments:")
            for name, target, reading in res.adjustments:
                self.log(f"  {name}: wanted {target}, got {reading}")
        finally:
            if stage:
                stage.close()
            displays.restore_mode(crt.device)
        if res.curve:  # now that nothing needs a flat video card any more
            curve.adopt(curve.describe(res.curve, crt), login)
        elif res.checks or md.needs_person:
            curve.adopt(None)
        self.to_ui.put(("finished", res))

    # ------------------------------------------------------------ test screens
    def show_screen(self, p):
        if self.crt is None or self.busy:
            return
        if self.screens is None or not self.screens.is_alive():
            self.screens = Screens(self.crt, self.to_ui.put)
        self.showing = p
        self.screens.q.put(p)
        self.render()

    def close_screens(self):
        if self.screens:
            self.screens.close()
            self.screens = None
        self.showing = None

    # ------------------------------------------------------------ messages from the worker
    def _poll(self):
        try:
            self._messages()
        except Exception as e:
            self._window_error(e)
        finally:  # without this the window would never hear from the worker again
            self.root.after(50, self._poll)

    def _messages(self):
        redraw = False
        try:
            while True:
                kind, *rest = self.to_ui.get_nowait()
                if kind == "log":
                    self._log_now(rest[0])
                elif kind == "part":
                    self.run_state["part"] = rest[0]
                    if "bar" in self.live:
                        self.live["bar"]["value"] = rest[0]
                elif kind == "phase":
                    phase, part = rest
                    if self.run_state.get("phase") == "stopping" and phase in ("backup", "run", "verify", "curve"):
                        continue
                    redraw |= phase != self.run_state.get("phase")
                    self.run_state.update(phase=phase, part=part)
                    if phase in ("verify", "curve"):
                        self.run_state.update(stage=len(self.run_state["stages"] or STAGES) - (phase == "verify"), goal=None, doing=(
                            "Checking the finished picture" if phase == "verify" else "Making the curve that lifts the shadows"))
                    if "bar" in self.live:
                        self.live["bar"]["value"] = part
                elif kind == "restored":
                    self.page, self.outcome, self.ended = "stopped", ("back", rest[0] + "."), "stopped"
                elif kind == "reading":
                    self.run_state["goal"], self.run_state["reading"] = rest
                    self._numbers()
                elif kind == "step":
                    redraw |= self._stage(rest[0])
                elif kind == "ask":
                    self.asking, redraw = rest, redraw or not self._update_values(rest)
                elif kind == "set":
                    setattr(self, *rest)
                    redraw |= rest[0] == "findings" and not self.busy
                elif kind == "focus":
                    if sys.platform == "darwin":  # opening the pattern window took the keyboard away
                        from . import mac

                        mac.come_forward()
                elif kind == "guide":
                    redraw |= self._guide_message(*rest)
                elif kind == "note":
                    self.banner = ("good", rest[0])
                elif kind == "imported":
                    self.rescan()
                elif kind == "finished":
                    self.result, self.ended, self.page = rest[0], "done", "finish"
                    chime.play("finished")
                elif kind == "error":
                    self.banner, redraw = ("bad", rest[0]), True
                elif kind == "screen":
                    if self.showing != rest[0] and self.screens and self.screens.q.empty():
                        self.showing, redraw = rest[0], True
                elif kind == "failed":
                    what, text, monitor = rest
                    if what in ("cable", "meter"):
                        setattr(self, what, ("bad", text))
                    elif what in ("calibrate", "restore"):
                        self.page, self.ended, self.outcome = "stopped", "stopped", ("broken" if what == "restore" else monitor, text)
                    else:
                        self.banner = ("bad", text)
                elif kind == "done":
                    was, self.busy, self.asking, self.leaving, redraw = self.busy, "", None, False, True
                    self.paused.clear()
                    self.stage = None
                    if self.bar:
                        self.bar.set_shutdown_reason("")
                    if self.closing and was not in ("calibrate", "restore"):
                        self.root.after(10, self.close)
                    elif self.page in ("look", "calibrate"):
                        self.look_at_colors()
        except queue.Empty:
            pass
        if redraw:
            self.render()

    def _stage(self, name) -> bool:
        """Follow the procedure. True if the page has to be drawn again."""
        r = self.run_state
        row = r.get("stages") or STAGES
        if row is not STAGES:
            r["doing"], old = name, r.get("stage")
            r["stage"] = row.index(stage_of(name)) + 1 if stage_of(name) in row else old or 1
            if "doing" in self.live:
                self.live["doing"].configure(text=name)
            return r["stage"] != old
        hit = next((i for i, s in enumerate(STAGES, 1) if s.lower() in name.lower()), None)
        if name.startswith(("Color Temp", "Confirm")):  # announcements: the black level still comes after the first
            hit = None
        r["doing"] = name.strip()
        if name.startswith("Drive (9300K)") or name.startswith("Cutoff Max (9300K)"):
            r["stage"] = min(r.get("stage", 1), 2)  # it can come back here after fine-tuning the black level
        if "doing" in self.live:
            self.live["doing"].configure(text=r["doing"])
        r.setdefault("stage", 1)
        old, r["stage"] = r["stage"], max(r["stage"], hit or 1)
        return r["stage"] != old

    def _tick(self):
        self.root.after(1000, self._tick)
        if self.paused.is_set() and self.escapes >= 2 and time.monotonic() - self.escape_at > self.ESCAPE_TIME:
            self.escapes = 1  # the countdown is over, the pause is not
            self.render()
        self._tick_labels()
        self._follow_ai()
        gc.collect(2 if int(time.monotonic()) % 15 == 0 else 1)

    def _tick_labels(self):
        if "time" in self.live and self.run_state:
            self.live["time"].configure(text=f"Running for {ago(time.time() - self.run_state['since'])}")
        if "warm" in self.live:
            s = self.warm_for()
            left = WARM_SECONDS - s
            self.live["warm"].configure(text="Ready" if left <= 0 else ago(s) if self.warm_since else "Not started")
            self.live["warm_text"].configure(text="It has been on for over two hours." if left <= 0 else
                                             f"Ready at {time.strftime('%H:%M', time.localtime(time.time() + left))}, "
                                             f"in {ago(left + 59)}." if self.warm_since else
                                             "Say below when the monitor was turned on.")
            self.live["warm_bar"]["value"] = min(s, WARM_SECONDS)

    # ------------------------------------------------------------ "your turn"
    def _reply(self, value):
        self.asking = None
        for w in self.ask_at.winfo_children():
            w.destroy()
        self.live.pop("sliders", None)
        self.answer.put(value)

    # Everything that comes up during a calibration can be done from the keyboard, with the other screens off.
    def _key(self, e):
        if e.keysym == "Escape" and self.busy == "calibrate":
            if not self.escape_down:  # holding it down counts once
                self.escape_down = True
                self._escape()
            return
        if self.paused.is_set():
            if e.keysym in ("Return", "KP_Enter"):
                self.resume()
            return
        if isinstance(e.widget, (tk.Entry, ttk.Combobox, tk.Text, tk.Listbox)) and e.keysym not in ("Escape",):
            return
        if self.showing and not self.busy:  # test screens
            at = next((i for i, s in enumerate(SCREENS) if s[1] == self.showing), 0)
            if e.keysym == "Escape":
                self.show_screen(None)
            elif e.keysym in ("Left", "Right"):
                self.show_screen(SCREENS[(at + (1 if e.keysym == "Right" else -1)) % len(SCREENS)][1])
            return
        if self.busy == "guide" and not self.asking:
            if e.keysym in ("Return", "KP_Enter"):
                self._guide_next()
            elif e.keysym == "Escape":
                self.request_stop()
            return
        if not self.asking or self.leaving:
            return
        if e.keysym in ("Return", "KP_Enter"):
            # A key that is still held down from the previous question must not answer this one.
            if self.live.get("enter") and time.monotonic() - self.asked_at > 0.8:
                self.live["enter"]()
            return
        if e.keysym in ("h", "H") and self.asking[0] == "action" and self.asking[1] is self.g2_seen and not self.g2_help:
            self._show_examples()
            return
        nudges = self.live.get("nudges")
        if not nudges or self.g2_help:
            return
        step = {"Right": 1, "Left": -1, "Prior": 10, "Next": -10}.get(e.keysym)
        if e.keysym in ("Up", "Down"):
            if len(nudges) == 1:
                step = 1 if e.keysym == "Up" else -1
            else:
                self.live["at"] = (self.live["at"] + (1 if e.keysym == "Down" else -1)) % len(nudges)
                self._mark_slider()
        if step:
            nudges[self.live["at"]](step)
        self._hint()

    def _hint(self):
        """With only the CRT, a dim line on it has to do instead of this window. Not for G2: it would dazzle."""
        if self.stage and self.asking and self.asking[0] == "action" and self.covers_now():
            s, values = self.asking[1], self.asking[2]
            if self.blind(s) and s.title.strip() != "G2" and s.stage != "black level":
                _, name, value, _, _ = values[self.live["at"]]
                try:
                    self.stage.note(f"{s.title}:  {name} = {value}     Left/Right: change   Up/Down: choose   Enter: OK   Esc: menu")
                except EasyDasError as e:
                    self._log_now(str(e))

    def _mark_slider(self):
        for i, w in enumerate(self.live["names"]):
            w.configure(fg=ACCENT if i == self.live["at"] and len(self.live["names"]) > 1 else TEXT)

    def _show_ask(self):
        for w in self.ask_at.winfo_children():
            w.destroy()
        if self.asking is not self.called:
            self.called, self.asked_at = self.asking, time.monotonic()
            chime.play("your turn")  # the person may not be looking, or may have turned this screen off
            if self.busy == "calibrate":
                self.root.focus_force()
        c = card(self.ask_at, self.k, ACCENT)
        c.pack(fill="x", pady=(0, self.px(16)))
        label(c, "YOUR TURN", 9, ACCENT, True).pack(fill="x")
        kind, *rest = self.asking
        getattr(self, f"_ask_{kind}")(c, *rest)
        self.canvas.yview_moveto(0)

    def _ask_choice(self, c, text, options):
        label(c, text, 12, wrap=1).pack(fill="x", pady=(self.px(4), self.px(10)))
        f = tk.Frame(c, bg=CARD)
        f.pack(fill="x")
        self.live["enter"] = lambda: self._reply(options[0][1])
        for name, value, kind in options:
            Button(f, name, lambda v=value: self._reply(v), kind, self.k).pack(side="left", padx=(0, self.px(8)))

    def _ask_prompt(self, c, text):
        label(c, text, 12, wrap=1).pack(fill="x", pady=(self.px(4), self.px(10)))
        entry = None
        if self.driver.get() == "manual" and text != session.PLACE:
            entry = tk.Entry(c, bg=BG, fg=TEXT, insertbackground=TEXT, relief="flat", font=font(12), highlightthickness=1,
                             highlightbackground=LINE)
            entry.pack(fill="x", pady=(0, self.px(10)), ipady=self.px(4))
            entry.bind("<Return>", lambda e: self._reply(entry.get()))
            entry.focus_set()
        else:
            self.live["enter"] = lambda: self._reply("")
            label(c, "Or press Enter.", 10, MUTED).pack(fill="x", pady=(0, self.px(8)))
        Button(c, "Continue" if entry else "Done, continue", lambda: self._reply(entry.get() if entry else ""), "primary",
               self.k).pack(anchor="w")

    def _start_squares(self):
        """The instructions were read: now the squares themselves."""
        self.g2_help = False
        self.asked_at = time.monotonic()
        if self.stage:
            self.stage.show(Pattern(100))
        self.render()

    def _show_examples(self):
        """Back to the examples for a moment, for somebody who has only the CRT."""
        self.g2_help = True
        self.live["enter"] = self._start_squares
        if self.stage:
            self.stage.show(Pattern(103))

    def _examples(self, c, big: bool):
        cv = tk.Canvas(c, bg=CARD, highlightthickness=0, height=self.px(300 if big else 270))
        cv.pack(fill="x", pady=self.px(8))

        def paint(e):
            cv.delete("all")
            w = min(e.width, self.px(1000))
            examples(cv, 2, 2, w - 4, e.height - 4)
        cv.bind("<Configure>", paint)

    def _ask_action(self, c, s, values, info):
        key = re.sub(r"\s*\(.*\)", "", s.title).strip().lower()
        if s.stage == "black level" and not self.md.needs_person:
            key = "g2"
        if key == "g2":
            if self.g2_seen is not s:
                self.g2_seen, self.g2_help = s, True
                if self.stage:
                    self.stage.show(Pattern(103 if self.covers_now() else 10))
            if self.g2_help:
                label(c, "Next: set the black level", 15, bold=True).pack(fill="x", pady=(self.px(2), self.px(4)))
                label(c, "Ten dark squares will appear on the CRT. Compare them with these examples and press the key below the one "
                      "that matches. Make the room dark, and keep the colorimeter off the screen.", 11, wrap=1).pack(fill="x")
                self._examples(c, True)
                Button(c, "        Press ENTER to begin        ", self._start_squares, "primary", self.k * 1.5).pack(anchor="w")
                self.live["enter"] = self._start_squares
                return
            label(c, "Now look at the CRT. Which one is it?", 18, bold=True).pack(fill="x", pady=(self.px(2), 0))
            self._examples(c, False)
        own = key in GUIDE and (key != "screen size" or self.run_state.get("white"))
        title, lines = GUIDE[key] if own else (s.title, None)
        if key != "g2":
            label(c, title, 15, bold=True).pack(fill="x", pady=(self.px(2), self.px(6)))
        if key == "g2":
            pass  # the examples say it all
        elif lines:
            self.steps(c, lines)
        elif s.lines:
            label(c, "\n".join(s.lines), 11, wrap=1).pack(fill="x")
        if s.trouble:
            t = card(c, self.k, WARN)
            t.pack(fill="x", pady=(self.px(10), self.px(4)))
            label(t, "The program could not reach this target by itself", 12, WARN, True).pack(fill="x")
            label(t, s.trouble + ".", 10, wrap=1).pack(fill="x", pady=(self.px(2), self.px(6)))
            self.steps(t, ["Is something tinting the picture, such as Night light? Is the colorimeter still flat on the CRT, and the "
                           "room dark? Put that right, then press Measure to see if the numbers move.",
                           "To give up safely, press Stop at the bottom and let it put your old settings back.",
                           "Press OK only to accept the picture as it is, or after setting the values yourself with the sliders."])
        note = label(c, info, 11, GOOD, wrap=1)
        note.pack(fill="x")
        sliders, nudges, names = [], [], []
        for i, (_, name, value, lo, hi) in enumerate(values):
            f = tk.Frame(c, bg=CARD)
            f.pack(fill="x", pady=(self.px(8), 0))
            names.append(label(f, name, 11, bold=True, width=14))
            names[-1].pack(side="left")
            shown = label(f, str(value), 16, bold=True, width=5)

            def move(v, i=i):
                _, _, now, lo, hi = self.asking[2][i] if self.asking else (0, 0, v, v, v)
                v = max(lo, min(hi, int(float(v))))
                if self.asking and v != now:
                    self._send_value(i, v)

            def nudge(d, i=i):
                if self.asking:
                    move(self.asking[2][i][2] + d, i)

            nudges.append(nudge)
            for d in (-10, -1):
                Button(f, f"{d:+}", lambda d=d, n=nudge: n(d), k=self.k).pack(side="left", padx=(0, self.px(4)))
            bar = tk.Scale(f, from_=lo, to=hi, orient="horizontal", showvalue=False, bg=ACCENT, troughcolor=LINE,
                           highlightthickness=0, bd=0, sliderrelief="flat", activebackground="#5580c8",
                           sliderlength=self.px(18), width=self.px(12))
            bar.set(value)
            bar.pack(side="left", fill="x", expand=True, padx=self.px(8))
            bar.bind("<ButtonRelease-1>", lambda e, b=bar, m=move: m(b.get()))
            for d in (1, 10):
                Button(f, f"{d:+}", lambda d=d, n=nudge: n(d), k=self.k).pack(side="left", padx=(self.px(4), 0))
            shown.pack(side="left", padx=(self.px(12), 0))
            sliders.append((bar, shown))
        f = tk.Frame(c, bg=CARD)
        f.pack(fill="x", pady=(self.px(14), 0))
        for n, b in enumerate(s.buttons or ["CANCEL"]):
            text = {"OK": "OK, continue", "CANCEL": "Cancel", "READJUST": "Adjust again"}.get(b, b.capitalize())
            Button(f, text, lambda b=b: self._reply(("press", b)), "plain" if n or b == "CANCEL" else "primary",
                   self.k).pack(side="left", padx=(0, self.px(8)))
        self.live.update(nudges=nudges, names=names, at=0)
        if s.trouble:
            label(c, "Enter does nothing here, so that a wrong result is not accepted by accident.", 10, MUTED).pack(fill="x")
        elif s.buttons and s.buttons[0] != "CANCEL":
            self.live["enter"] = lambda: self._reply(("press", s.buttons[0]))
            keys = "Left and Right: one step.  Page Up and Page Down: ten.  " if values else ""
            keys += "Up and Down: choose.  " if len(values) > 1 else ""
            label(c, keys + "Enter: " + ("OK" if s.buttons[0] == "OK" else s.buttons[0].capitalize())
                  + ".  This also works with this screen turned off.", 10, MUTED, wrap=1).pack(fill="x", pady=(self.px(8), 0))
        self._mark_slider()
        self._hint()
        if key != "g2":
            Button(f, "Measure", lambda: self._reply(("measure",)), k=self.k).pack(side="right")
        self.live["sliders"] = (s, sliders, note)

    def _send_value(self, i, v):
        """Pass a new value on but keep the card, so that the slider stays under the mouse."""
        self.asking = None
        self.answer.put(("set", i, v))

    def _update_values(self, ask) -> bool:
        """The same screen again with new values: change the numbers in place."""
        if ask[0] != "action" or "sliders" not in self.live or self.live["sliders"][0] is not ask[1]:
            return False
        _, sliders, note = self.live["sliders"]
        self._hint_later = self.root.after_idle(self._hint)
        for (bar, shown), (_, _, value, _, _) in zip(sliders, ask[2]):
            bar.set(value)
            shown.configure(text=str(value))
        note.configure(text=ask[3])
        return True

    # ------------------------------------------------------------ the end
    def save_settings(self):
        try:
            SETTINGS.parent.mkdir(parents=True, exist_ok=True)
            SETTINGS.write_text(json.dumps(dict(monitor=self.crt.key if self.crt else self.monitor, port=self._port_name(), model=self.model.get(), colorimeter=self.driver.get(), tone=self.tone.get(), at_login=self.at_login.get(),
                                                warm_since=self.warm_since), indent=1))
        except OSError:
            pass

    def close(self):
        """The window's X. Never leaves a monitor half changed without saying so."""
        if self.worker and self.worker.is_alive():
            if self.busy == "calibrate" and self.run_state.get("phase") in ("run", "verify", "curve"):
                self.leaving = True
            elif self.busy == "restore" or self.run_state.get("phase") in ("stopping", "write", "check", "unlock"):
                self.closing = True  # already on its way: just say so
            elif not self.closing:
                self.closing = True
                self.request_stop()
            self.render()
            return
        try:
            self.close_screens()
            self.save_settings()
        finally:
            self.root.destroy()
            crash.end()


def show_file(path) -> None:
    """Open the folder with this file selected, so that it can be sent to somebody."""
    import subprocess

    if sys.platform == "win32":
        subprocess.Popen(f'explorer /select,"{path}"')
    else:
        subprocess.Popen(["open", "-R", str(path)] if sys.platform == "darwin" else ["xdg-open", str(Path(path).parent)], env=clean_env())


def first_copy() -> bool:
    """Two windows would fight over the cable and the color settings: bring the first one forward instead."""
    first_copy.lock = locks.hold("EasyDAS-calibration-window")
    if first_copy.lock:
        return True
    if sys.platform == "win32":
        import ctypes

        u = ctypes.WinDLL("user32")
        u.FindWindowW.restype = ctypes.c_void_p
        if h := u.FindWindowW("TkTopLevel", "EasyDAS"):
            u.ShowWindow(ctypes.c_void_p(h), 9)
            u.SetForegroundWindow(ctypes.c_void_p(h))
    else:
        tell("EasyDAS is open already.")
    return False


def tell(text: str) -> None:
    """A message without our own window."""
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, text, "EasyDAS", 0x10)
        return
    print(text, file=sys.stderr)
    try:
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("EasyDAS", text)
        root.destroy()
    except tk.TclError:
        pass


def main(args=None):
    displays.dpi_aware()
    if not first_copy():
        return
    crash.watch(SETTINGS.parent)
    try:
        root = tk.Tk()
        App(root, args)
    except Exception as e:  # the hidden console would swallow this, and nothing at all would seem to happen
        path = crash.report(e, "starting")
        crash.end()
        tell(f"EasyDAS could not start: {e!r}\n\nThe report is in {path}")
        raise SystemExit(1) from e
    root.mainloop()
