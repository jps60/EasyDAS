"""Test patterns: this PC's video card stands in for the original's external pattern generator.

The window runs in its own process, so the calibration can block without freezing the picture and
the command line and the GUI can share it.
"""
from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import threading
from dataclasses import asdict, dataclass, replace

from . import EasyDasError, fonts

# Colour numbers used by procedures. 10..16 are the same colours inverted.
COLORS = {0: (1, 0, 0), 1: (0, 1, 0), 2: (0, 0, 1), 3: (1, 1, 1), 4: (1, 0, 1), 5: (1, 1, 0), 6: (0, 1, 1)}
KINDS = {0: "hatch", 1: "chars", 2: "gray", 3: "full", 4: "dots", 5: "checker", 6: "hatch4x3",
         7: "hatch5x4", 8: "hatchfine", 9: "full30", 10: "black", 11: "window", 12: "bars",
         13: "window", 14: "window",
         100: "nearblack", 101: "g2", 102: "place", 103: "g2help", 104: "again", 105: "this"}  # these are not Sony's
NEAR_BLACK = (2, 4, 6, 8, 10, 13, 16, 20, 25, 32)


@dataclass(frozen=True)
class Pattern:
    number: int = 10
    color: int = 3
    ire: int = 100
    box: int = 25  # window size, % of picture width and height
    exact: tuple[int, int, int] | None = None  # fill the screen with exactly these levels

    @property
    def kind(self) -> str:
        return KINDS.get(self.number, "black")

    def rgb(self) -> tuple[int, int, int]:
        """Foreground colour as 8-bit values. IRE is a voltage level, hence linear in code value."""
        if self.exact:
            return tuple(self.exact)
        level = {"full30": 30, "black": 0}.get(self.kind, self.ire if self.kind == "window" else 100)
        v = round(255 * level / 100)
        c = COLORS[self.color % 10]
        return tuple(v * x for x in c)

    def with_step(self, number: int, color: int) -> "Pattern":
        """Apply a procedure step's pattern and colour numbers; 255 means unchanged."""
        p = replace(self, exact=None) if (number, color) != (255, 255) else self
        if number != 255:
            if number not in KINDS:
                raise EasyDasError(f"Pattern {number} is not supported")
            p = replace(p, number=number)
            if number == 11:
                p = replace(p, ire=100, box=25)
            elif number == 14:
                p = replace(p, ire=100, box=50)
        if color != 255:
            if color % 10 not in COLORS or color > 16:
                raise EasyDasError(f"Colour {color} is not supported")
            p = replace(p, color=color)
        return p


def launcher() -> list[str]:
    """How to start this program again, packaged or not."""
    return [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "easydas"]


class PatternWindow:
    def __init__(self, device: str, rect: tuple[int, int, int, int], flat: bool = True):
        """flat: without any curve in the video card, for measuring. Otherwise as everything else is shown."""
        self.device = device
        self.visible: Pattern | None = None  # it starts hidden
        self.p = subprocess.Popen([*launcher(), "--pattern-window", device, *map(str, rect),
                                   *([] if flat else ["as-is"])],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self._wait()

    def _wait(self):
        line = self.p.stdout.readline().strip()
        if line != "ok":
            raise EasyDasError(f"Pattern window: {line or 'closed unexpectedly'}")

    def _send(self, msg: dict):
        try:
            self.p.stdin.write(json.dumps(msg) + "\n")
            self.p.stdin.flush()
        except OSError:
            raise EasyDasError("The pattern window was closed") from None
        self._wait()

    def show(self, p: Pattern) -> None:
        self._send(asdict(p))
        self.visible = p

    def move(self, rect) -> None:
        self._send({"rect": list(rect)})

    def note(self, text: str) -> None:
        """A dim line at the bottom edge that goes away by itself."""
        self._send({"note": text})

    def hide(self) -> None:
        """Uncover the desktop. The next show() brings the pattern back."""
        self._send({"hide": True})
        self.visible = None

    def let_dismiss(self) -> None:
        """From now on a click or Esc on the pattern hides it. Never used while calibrating."""
        self._send({"dismiss": True})

    def is_shown(self) -> bool:
        try:
            self.p.stdin.write('{"ask": true}\n')
            self.p.stdin.flush()
            return self.p.stdout.readline().strip() == "shown"
        except OSError:
            return False

    def close(self) -> None:
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            self.p.wait(5)
        except subprocess.TimeoutExpired:
            self.p.kill()
        self.p.stdout.close()


class Stage:
    """The pattern window, shared between the worker, which shows patterns, and the program's window, which can take
    them away at any moment. What the worker shows in the meantime appears when it is resumed."""

    def __init__(self, window):
        self.w, self.lock, self.paused, self.visible = window, threading.RLock(), False, None

    def show(self, p: Pattern) -> None:
        with self.lock:
            self.visible = p
            if not self.paused:
                self.w.show(p)

    def hide(self) -> None:
        with self.lock:
            self.visible = None
            self.w.hide()

    def pause(self) -> None:
        with self.lock:
            if not self.paused:
                self.paused = True
                self.w.hide()

    def resume(self) -> None:
        with self.lock:
            if self.paused:
                self.paused = False
                if self.visible is not None:
                    self.w.show(self.visible)

    def note(self, text: str) -> None:
        with self.lock:
            if not self.paused and self.visible is not None:
                self.w.note(text)

    def move(self, rect) -> None:
        with self.lock:
            self.w.move(rect)

    def close(self) -> None:
        with self.lock:
            self.w.close()


def _hex(c):
    return "#%02x%02x%02x" % tuple(c)


EXAMPLES = (("TOO DARK", "press \u2191", 0, 5, "#8a7030"), ("JUST RIGHT", "press Enter", 0, 2, "#2f8a61"),
            ("TOO BRIGHT", "press \u2193", 45, 0, "#8a7030"))


def examples(cv, x0: float, y0: float, w: float, h: float) -> None:
    """Three small pictures of how the ten squares can look, each with the key to press."""
    gap = w * 0.04
    pw, ph = (w - 2 * gap) / 3, h * 0.66
    for i, (name, key, ground, first, color) in enumerate(EXAMPLES):
        x = x0 + i * (pw + gap)
        cv.create_text(x, y0, text="EXAMPLE", fill="#4c4c50", anchor="nw", font=fonts.strong(-max(9, int(h // 20))))
        y = y0 + h * 0.07
        cv.create_rectangle(x, y, x + pw, y + ph, fill=_hex((ground,) * 3), outline=color, width=2)
        side = min(pw / 8, ph / 4)
        for j in range(first, 10):
            v = ground + 26 + 8 * j
            sx, sy = x + pw / 2 + (j % 5 - 2.5) * side * 1.4 + side * 0.2, y + ph / 2 + (j // 5 - 1) * side * 1.4 + side * 0.2
            cv.create_rectangle(sx, sy, sx + side, sy + side, fill=_hex((v, v, v)), width=0)
        cv.create_text(x + pw / 2, y + ph + h * 0.075, text=name, fill=color, font=fonts.plain(-max(10, int(h // 15))))
        cv.create_text(x + pw / 2, y + ph + h * 0.19, text=key, fill="#a8a8ac", font=fonts.strong(-max(13, int(h // 9))))


def draw(cv, w: int, h: int, p: Pattern) -> None:
    cv.delete("all")
    fg, bg = _hex(p.rgb()), "#000000"
    if p.color >= 10:
        fg, bg = bg, fg
    k = "full" if p.exact else p.kind
    cv.configure(background=bg)
    if k in ("full", "full30"):
        cv.create_rectangle(0, 0, w, h, fill=fg, width=0)
    elif k == "window":
        bw, bh = w * p.box / 200, h * p.box / 200
        cv.create_rectangle(w / 2 - bw, h / 2 - bh, w / 2 + bw, h / 2 + bh, fill=fg, width=0)
    elif k.startswith("hatch"):
        nx, ny = {"hatch": (16, 12), "hatch4x3": (4, 3), "hatch5x4": (5, 4), "hatchfine": (64, 48)}[k]
        for i in range(nx + 1):
            x = round(i * (w - 1) / nx)
            cv.create_line(x, 0, x, h, fill=fg)
        for i in range(ny + 1):
            y = round(i * (h - 1) / ny)
            cv.create_line(0, y, w, y, fill=fg)
    elif k == "dots":
        for x in range(12, w, 25):
            for y in range(12, h, 25):
                cv.create_rectangle(x, y, x + 1, y + 1, fill=fg, outline=fg)
    elif k == "checker":
        s = max(w // 16, 1)
        for i in range(0, w, s):
            for j in range(0, h, s):
                if (i // s + j // s) % 2 == 0:
                    cv.create_rectangle(i, j, i + s, j + s, fill=fg, width=0)
    elif k == "chars":
        line = "me" * (w // 14)
        for y in range(8, h, 16):
            cv.create_text(0, y, text=line, fill=fg, anchor="w", font=(fonts.MONO, -14))
    elif k == "g2":  # the second of Sony's sixteen gray bars, alone on the first one
        side = h / 5
        cv.create_rectangle((w - side) / 2, (h - side) / 2, (w + side) / 2, (h + side) / 2, fill=_hex((17,) * 3), width=0)
    elif k == "g2help":
        big, mid = fonts.strong(-h // 20), fonts.plain(-h // 36)
        cv.create_text(w / 2, h * 0.09, text="Next: set the black level", fill="#909090", font=fonts.strong(-h // 26))
        cv.create_text(w / 2, h * 0.17, fill="#808080", font=mid, text="Ten dark squares will appear. Compare them with these examples.")
        examples(cv, w * 0.06, h * 0.25, w * 0.88, h * 0.40)
        cv.create_text(w / 2, h * 0.76, text="Press ENTER to begin", fill="#c0c0c0", font=big)
        cv.create_text(w / 2, h * 0.86, fill="#707070", font=mid, justify="center",
                       text="Make the room dark. Keep the colorimeter off the screen.\nH: show this again      Esc: back to the program")
    elif k == "this":
        cv.create_text(w / 2, h * 0.45, text="This is the monitor that EasyDAS will calibrate", fill="#c0c0c0",
                       font=fonts.strong(-h // 20), width=w * 0.9, justify="center")
        cv.create_text(w / 2, h * 0.58, text="Click here or press Esc to go back", fill="#707070", font=fonts.plain(-h // 36))
    elif k in ("place", "again"):
        r = h // 9
        cv.create_oval(w / 2 - r, h / 2 - r, w / 2 + r, h / 2 + r, outline="#707070", width=2)
        cv.create_text(w / 2, h / 2 + r * 1.6, fill="#909090", font=fonts.plain(-h // 40), justify="center",
                       text="Put the colorimeter on the circle, flat against the glass.\nThen press Enter." if k == "place" else
                       "It does not see the screen. Is the sensor flat on the glass, inside the circle?\nThen press Enter.")
    elif k == "nearblack":
        side = w // 14
        for i, v in enumerate(NEAR_BLACK):
            x, y = w / 2 + (i % 5 - 2.5) * side * 1.6 + side * 0.3, h / 2 + (i // 5 - 1) * side * 1.6 + side * 0.3
            cv.create_rectangle(x, y, x + side, y + side, fill=_hex((v, v, v)), width=0)
    elif k in ("gray", "bars"):
        c = COLORS[p.color % 10]
        cols = ([[round(255 * i / 15) * x for x in c] for i in range(16)] if k == "gray" else
                [[255 * (i >> 1 & 1), 255 * (i >> 2 & 1), 255 * (i & 1)] for i in range(7, -1, -1)])
        for i, col in enumerate(cols):
            cv.create_rectangle(w * i / len(cols), 0, w * (i + 1) / len(cols), h, fill=_hex(col), width=0)


def child(device: str, rect: list[int], flat: bool = True) -> None:
    import contextlib
    import queue
    import tkinter as tk

    from . import displays

    displays.dpi_aware()
    root = tk.Tk()
    root.withdraw()
    if sys.platform == "darwin":
        from . import mac

        mac.stay_in_background()
    else:
        root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.configure(background="black", cursor="none")
    cv = tk.Canvas(root, highlightthickness=0, borderwidth=0, background="black")
    cv.pack(fill="both", expand=True)
    size = [0, 0]

    def place(r):
        size[:] = r[2:]
        root.geometry(f"{r[2]}x{r[3]}+{r[0]}+{r[1]}")

    place(rect)
    where = [list(rect)]

    def follow():
        """Windows moves the CRT's place in the desktop when another screen is turned off or on."""
        try:
            now = list(displays.current_rect(device))
        except EasyDasError:
            now = where[0]
        if now != where[0]:
            place(now)
            where[0] = now
            flatten()
            if last[0]:
                draw(cv, *size, last[0])
        root.after(1000, follow)

    last: list = [None]
    fades = [0]
    lines: queue.Queue = queue.Queue()

    def reader():
        for line in sys.stdin:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=reader, daemon=True).start()
    from . import locks
    from .curve import PATTERNS

    held = locks.hold(PATTERNS) if flat else None  # the curve stays out while this exists  # noqa: F841
    with displays.keep_awake(), (displays.linear_gamma(device) if flat else contextlib.nullcontext(lambda: True)) as flatten:
        reply = "ok" if flatten() else "Windows refused to reset the video card's gamma table"
        root.update()
        if sys.platform == "win32":  # a click on the pattern must not take the keyboard away from the program
            u = ctypes.WinDLL("user32")
            u.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            u.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_ssize_t]
            hwnd = ctypes.c_void_p(u.GetAncestor(root.winfo_id(), 2))
            u.SetWindowLongPtrW(hwnd, -20, u.GetWindowLongPtrW(hwnd, -20) | 0x08000000)  # WS_EX_NOACTIVATE
        print(reply, flush=True)
        root.after(1000, follow)

        def poll():
            try:
                while True:
                    line = lines.get_nowait()
                    if line is None:
                        root.destroy()
                        return
                    msg = json.loads(line)
                    if "ask" in msg:
                        print("shown" if root.state() == "normal" else "hidden", flush=True)
                        continue
                    if "dismiss" in msg:
                        for event in ("<Button-1>", "<Escape>"):
                            root.bind(event, lambda e: root.withdraw())
                    elif "note" in msg:
                        cv.delete("note")
                        cv.create_text(size[0] / 2, size[1] * 0.97, text=msg["note"], fill="#4a4a4a", tags="note",
                                       font=fonts.plain(-max(14, size[1] // 60)))
                        fades[0] += 1
                        root.after(2500, lambda n=fades[0]: cv.delete("note") if n == fades[0] else None)
                    elif "hide" in msg:
                        root.withdraw()
                    elif "rect" in msg:
                        place(msg["rect"])
                        where[0] = list(msg["rect"])
                    else:
                        last[0] = Pattern(**msg)
                        draw(cv, *size, last[0])
                        root.deiconify()
                        root.lift()
                        if sys.platform == "darwin":
                            root.update()
                            mac.cover(where[0])
                    ok = flatten()  # calibration loaders like to put their curves back
                    root.update()
                    print("ok" if ok else "Windows refused to reset the video card's gamma table", flush=True)
            except queue.Empty:
                pass
            root.after(15, poll)

        poll()
        root.mainloop()

