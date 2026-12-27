"""The window's page for adjusting by hand. Part of gui.App."""
from __future__ import annotations

import threading
import tkinter as tk
from tkinter import ttk

from . import EasyDasError, chime, colorimeters, colors, curve, guide, session
from .patterns import Pattern
from .procedure import Cancelled
from .widgets import BAD, BG, CARD, GOOD, LINE, MUTED, TEXT, WARN, Button, card, font, label

OWN = "The monitor itself, or another device"
INKS = ("#c2473f", "#3f9d58", "#4a72cc")


class GuidePage:
    def _guide_setup(self):
        """What was chosen on the page, with sensible values to begin with."""
        if not hasattr(self, "g_kind"):
            self.g_kind = tk.StringVar(value=guide.KINDS[0].name)
            self.g_white = tk.StringVar(value=next(iter(guide.WHITES)))
            self.g_source = tk.StringVar(value="")
            self.g_done = self.g_now = None
            self.g_next = threading.Event()  # not the queue for answers: a second Enter would answer the next question unseen
        shown = [d.label for d in self.found]
        if self.g_source.get() not in (*shown, OWN):
            self.g_source.set(self.crt.label if self.crt else OWN)
        return next(k for k in guide.KINDS if k.name == self.g_kind.get()), shown

    def page_guide(self):
        kind, shown = self._guide_setup()
        if self.busy == "guide" and self.g_now:
            return self._guide_running()
        self.head("Adjust by hand", "For any color CRT with its own controls, also without a service cable: the colorimeter looks, and "
                  "the program tells you which color needs more or less. It sends nothing to the monitor.")
        if self.g_done:
            self._guide_result()
        c = self.card()
        for text, var, values in (("What can you adjust?", self.g_kind, [k.name for k in guide.KINDS]),
                                  ("Which white do you want?", self.g_white, list(guide.WHITES)),
                                  ("What shows the test picture?", self.g_source, [*shown, OWN])):
            f = tk.Frame(c, bg=CARD)
            f.pack(fill="x", pady=self.px(4))
            label(f, text, 11, width=26).pack(side="left")
            box = ttk.Combobox(f, textvariable=var, values=values, state="disabled" if self.busy else "readonly", font=font(10))
            box.bind("<<ComboboxSelected>>", lambda e: self.render())
            box.pack(side="left", fill="x", expand=True)
        if kind.danger:
            d = card(self.body, self.k, BAD)
            d.pack(fill="x", pady=(0, self.px(12)))
            label(d, "Danger", 12, BAD, True).pack(fill="x")
            label(d, kind.danger, 11, wrap=1).pack(fill="x", pady=(self.px(4), 0))
        c = self.card("Before you start")
        own = self.g_source.get() == OWN
        self.steps(c, ["Let the monitor warm up for at least an hour, and make the room dark.", *kind.prepare,
                       "Set brightness and contrast the way you like them. They come first, because they change the colors a little.",
                       "Put the colorimeter flat on the middle of the screen" + (", where the white picture is." if own else ", when the program asks."),
                       "Then follow the big words. Small turns, and wait for the next reading. If it gets worse, turn the other way: on "
                       "some monitors these controls work backwards."])
        f = tk.Frame(self.body, bg=BG)
        f.pack(fill="x", pady=(self.px(4), 0))
        self.button(f, "Start", self.do_guide, "primary", side="right", padx=0)

    # ------------------------------------------------------------ while it runs
    def _guide_running(self):
        now = self.g_now
        bright, kind = now["stage"] == guide.BRIGHT, now["kind"]
        self.head("Bright: the white picture" if bright else "Dark: the gray picture",
                  "Now " + (" and ".join(now["controls"].values()) if len(now["controls"]) < 3 else ", ".join(now["controls"].values()))
                  + "." + ("" if len(now["controls"]) == 2 else " Leave green alone if you can: the others follow it."))
        if now["own"]:
            c = self.card("The picture")
            label(c, kind.own.get(now["stage"]) or ("Show an all-white picture." if bright else "Show a dark gray picture, or the white "
                  "one with the contrast turned down until the reading is about 5 cd/m\u00b2."), 12, wrap=1).pack(fill="x")
        c = self.card()
        self.live["g_text"] = label(c, "", 34, bold=True)
        self.live["g_text"].pack(fill="x", pady=(self.px(4), self.px(10)))
        self.live["g_bars"] = cv = tk.Canvas(c, bg=CARD, highlightthickness=0, height=self.px(44 * 3))
        cv.pack(fill="x")
        cv.bind("<Configure>", lambda e: self._guide_paint())
        self.live["g_numbers"] = label(c, "", 11, MUTED)
        self.live["g_numbers"].pack(fill="x", pady=(self.px(8), self.px(4)))
        f = tk.Frame(self.body, bg=BG)
        f.pack(fill="x")
        self.live["g_next"] = b = Button(f, "Next (Enter)", self._guide_next, "primary", self.k)
        b.pack(side="right")
        self.live["g_why"] = label(f, "", 10, MUTED)
        self.live["g_why"].pack(side="right", padx=self.px(12))
        self._guide_paint()

    def _guide_paint(self):
        now, cv = self.g_now, self.live.get("g_bars")
        if not now or not cv or not cv.winfo_exists():
            return
        a = now["advice"]
        color = MUTED if not a else WARN if a.trouble else GOOD if a.good else INKS[a.turns[0].color]
        self.live["g_text"].configure(text=a.text if a else "Reading...", fg=color)
        wx, wy = now["white"]
        self.live["g_numbers"].configure(text=(f"x {a.reading.x:.3f} (wanted {wx:.3f})     y {a.reading.y:.3f} (wanted {wy:.3f})     "
                                               f"{a.reading.Y:.1f} cd/m\u00b2") if a else "")
        self.live["g_why"].configure(text="" if now["settled"] else "Goes on when it is good twice in a row. You can also go on as it is.")
        cv.delete("all")
        w, row, px = cv.winfo_width(), self.px(44), self.px
        x0, half = px(170), max(10, (w - px(170) - px(20)) / 2)
        mid = x0 + half
        for i, t in enumerate(sorted(a.turns, key=lambda t: t.color) if a else []):
            y = row * i + row / 2
            cv.create_text(0, y, text=t.control, anchor="w", fill=TEXT, font=font(11, True))
            cv.create_rectangle(x0, y - px(3), x0 + 2 * half, y + px(3), fill=LINE, width=0)
            at = mid + max(-1.0, min(1.0, t.off / 0.4)) * half
            cv.create_rectangle(min(mid, at), y - px(8), max(mid, at), y + px(8), fill=INKS[t.color], width=0)
            cv.create_line(mid, y - px(14), mid, y + px(14), fill=TEXT, width=max(1, px(2)))
        if a and a.turns:
            cv.create_text(x0, row * len(a.turns) + px(6), text="too little", anchor="w", fill=MUTED, font=font(9))
            cv.create_text(x0 + 2 * half, row * len(a.turns) + px(6), text="too much", anchor="e", fill=MUTED, font=font(9))

    def _guide_next(self):
        if self.busy == "guide" and not self.asking:
            self.g_next_from = self.g_now["stage"]
            self.g_next.set()

    def _guide_message(self, now) -> bool:
        """News from the worker. True if the page has to be drawn again."""
        old, self.g_now = self.g_now, now
        if now["settled"] and not (old and old["settled"] and old["stage"] == now["stage"]):
            chime.play("your turn")
        if old and old["stage"] == now["stage"] and "g_bars" in self.live:
            self._guide_paint()
            return False
        return True

    # ------------------------------------------------------------ the result
    def _guide_result(self):
        s = self.g_done
        c = self.card("Done" if s["finished"] else "Stopped")
        g = tk.Frame(c, bg=CARD)
        g.pack(fill="x")
        rows = [("", "Before", "Now", "Wanted")]
        for stage in s["last"]:
            a, b = s["first"][stage], s["last"][stage]
            rows.append((stage.capitalize(), *(f"x={r.x:.3f} y={r.y:.3f}  {r.Y:.1f} cd/m\u00b2" for r in (a, b)),
                         "x=%.3f y=%.3f" % s["white"]))
        for j, row in enumerate(rows):
            for i, text in enumerate(row):
                label(g, text, 11, MUTED if not j or i in (1, 3) else GOOD if i == 2 and s["finished"] else TEXT, bool(j) and not i).grid(
                    row=j, column=i, sticky="w", padx=(0, self.px(26)), pady=self.px(1))
        if s["finished"]:
            label(c, "If the monitor has a button for storing its settings, press it now. Then take the colorimeter off.", 11, wrap=1).pack(
                fill="x", pady=(self.px(8), 0))
        if s["curve"]:
            label(c, "The curve from the last white balance does not fit any more. Turn it off under Advanced.", 11, WARN, wrap=1).pack(
                fill="x", pady=(self.px(8), 0))

    # ------------------------------------------------------------ the worker's part
    def do_guide(self):
        kind, _ = self._guide_setup()
        white, driver = guide.WHITES[self.g_white.get()], self.driver.get()
        crt = next((d for d in self.found if d.label == self.g_source.get()), None)
        lifted = bool(crt and self.crt and crt.key == self.crt.key and (doc := curve.active()) and doc["on"])
        s = guide.Session(kind, white)
        self.g_done = None
        self.g_now = self._guide_news(s, crt is None)

        def job():
            finished = False
            try:
                if crt:
                    finished = self._guide_on(crt, driver, s)
                else:
                    with colorimeters.create(driver, self.prompt) as col:
                        self.prompt("Show an all-white picture on the monitor, and put the colorimeter flat on the middle of it.")
                        finished = self._guide_loop(s, col.measure, lambda stage: None, lambda text: None, True)
            except Cancelled:
                self.log("Stopped")
            finally:
                done = dict(finished=finished, first=dict(s.first), last=dict(s.last), white=white, curve=lifted) if s.last else None
                self.to_ui.put(("set", "g_done", done))
                for stage, r in s.last.items():
                    self.log(f"By hand, {stage}: {s.first[stage]} -> {r}")
        self.start("guide", job)

    def _guide_on(self, crt, driver, s) -> bool:
        """With this PC showing the pictures."""
        from . import gui

        stage = None

        def prompt(text):
            with session.uncovered(stage, self.covers_now):
                return self.prompt(text)
        try:
            stage = gui.PatternWindow(crt.device, crt.rect)
            with colors.neutral(crt.device, self.log) as hold, colorimeters.create(driver, prompt) as col:
                if bad := hold():
                    raise EasyDasError("Something on this PC is changing the colors. " + " ".join(
                        f"{f.name}: {f.detail}." for f in bad))
                session.place_meter(prompt, stage, col, self.log)
                real = []
                for c in (guide.RED, guide.GREEN, guide.BLUE):  # what this tube's own colors look like
                    stage.show(Pattern(3, c))
                    gui.time.sleep(1)
                    self._check_stop()
                    r = col.measure()
                    real.append((round(r.x, 4), round(r.y, 4)) if r.Y > 1 else None)
                (rx, _), (_, gy), (bx, _) = real if all(real) else guide.PHOSPHORS
                if all(real) and rx > 0.5 and gy > 0.45 and bx < 0.25:
                    s.phosphors = tuple(real)
                self.log(f"This tube's colors: {s.phosphors}")
                return self._guide_loop(s, col.measure, lambda at: stage.show(guide.PICTURE[at]), stage.note, False)
        finally:
            if stage:
                stage.close()

    @staticmethod
    def _guide_news(s, own) -> dict:
        """A copy for the window: the worker goes on changing the original."""
        return dict(stage=s.stage, advice=s.advice, settled=s.settled, controls=dict(s.controls), kind=s.kind, white=s.white, own=own)

    def _guide_loop(self, s, measure, show, note, own) -> bool:
        show(s.stage)
        self.g_next.clear()
        while True:
            self.to_ui.put(("guide", self._guide_news(s, own)))
            self._check_stop()
            a = s.add(measure())
            self.log(f"  {s.stage}: {a.reading}  {a.text}")
            note(a.text + ("     Enter: go on" if s.settled else ""))
            self.stop.wait(0.03)  # however fast the colorimeter is, the window has to keep up
            if not self.g_next.is_set():
                continue
            if self.g_next_from != s.stage:  # pressed for the picture before this one, which the window still showed
                self.g_next.clear()
                continue
            self._check_stop()
            was = s.stage
            if not s.go_on():
                return True
            if s.stage != was:
                show(s.stage)
                if own:
                    self.to_ui.put(("guide", self._guide_news(s, own)))
                    self.prompt(s.kind.own.get(s.stage) or "Now show the " + ("white picture." if s.stage == guide.BRIGHT else "dark one."))
            self.g_next.clear()

