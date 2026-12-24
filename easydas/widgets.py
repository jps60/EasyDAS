"""A small set of widgets, as dark as can still be read: every bit of light in the room hides the CRT's blacks."""
from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk

from . import fonts

BG, SIDE, CARD, LINE = "#000000", "#000000", "#0a0a0b", "#1c1c1f"
TEXT, MUTED, ACCENT = "#a3a3a8", "#717176", "#3f68ad"
RAISED, LIT = "#151517", "#202024"  # buttons, and under the mouse
GOOD, WARN, BAD = "#2f8a61", "#a17a2b", "#b34d4d"
MARKS = {"good": ("✓", GOOD), "warn": ("!", WARN), "bad": ("✕", BAD), "busy": ("…", ACCENT), "todo": ("○", MUTED)}


def font(size=10, bold=False):
    return fonts.strong(size) if bold else fonts.plain(size)


def setup(root: tk.Tk) -> float:
    """Style the window. Returns the scale for sizes given in pixels."""
    k = max(1.0, root.winfo_fpixels("1i") / 96)
    root.configure(background=BG)
    st = ttk.Style(root)
    st.theme_use("clam")
    st.configure("TCombobox", fieldbackground=BG, background=CARD, foreground=TEXT, arrowcolor=TEXT, bordercolor=LINE,
                 lightcolor=LINE, darkcolor=LINE, padding=round(6 * k))
    st.map("TCombobox", fieldbackground=[("readonly", BG)], foreground=[("disabled", MUTED)],
           selectbackground=[("!disabled", BG)], selectforeground=[("!disabled", TEXT)])
    st.configure("Bar.Horizontal.TProgressbar", troughcolor=LINE, background=ACCENT, bordercolor=LINE,
                 lightcolor=ACCENT, darkcolor=ACCENT, thickness=round(6 * k))
    st.configure("Vertical.TScrollbar", background=LINE, troughcolor=CARD, bordercolor=CARD, arrowcolor=MUTED,
                 lightcolor=LINE, darkcolor=LINE)
    st.map("Vertical.TScrollbar", background=[("disabled", CARD), ("active", "#2c2c31")],
           arrowcolor=[("disabled", CARD)], bordercolor=[("disabled", CARD)], lightcolor=[("disabled", CARD)],
           darkcolor=[("disabled", CARD)])
    st.configure("Page.Vertical.TScrollbar", background=LINE, troughcolor=BG, bordercolor=BG, arrowcolor=MUTED,
                 lightcolor=LINE, darkcolor=LINE)
    st.map("Page.Vertical.TScrollbar", background=[("disabled", BG), ("active", "#2c2c31")], arrowcolor=[("disabled", BG)],
           bordercolor=[("disabled", BG)], lightcolor=[("disabled", BG)], darkcolor=[("disabled", BG)])
    for opt, v in (("background", CARD), ("foreground", TEXT), ("selectBackground", ACCENT), ("font", f"{{{fonts.FACE}}} 10")):
        root.option_add(f"*TCombobox*Listbox.{opt}", v)
    return k


def label(parent, text="", size=10, color=TEXT, bold=False, wrap=0, **kw):
    w = tk.Label(parent, text=text, font=font(size, bold), fg=color, bg=parent["background"], justify="left",
                 anchor="w", **kw)
    if wrap:  # follow the width that the layout gives
        w.bind("<Configure>", lambda e: w.configure(wraplength=max(200, e.width - 4)))
    return w


def card(parent, k=1.0, accent=None):
    return tk.Frame(parent, bg=CARD, padx=round(18 * k), pady=round(14 * k), highlightthickness=round(2 * k) if accent else 1,
                    highlightbackground=accent or LINE)


class Button(tk.Canvas):
    """A rounded button. kind: primary, plain, danger, or stop for ending something that is on."""
    COLORS = {"primary": ("#14294d", "#1b3766", "#a9bbdc"), "plain": (RAISED, LIT, TEXT),
              "danger": ("#2a1012", "#3d181b", "#bd8686"), "stop": ("#6b4a12", "#85601d", "#f0dcb4")}

    def __init__(self, parent, text, command, kind="plain", k=1.0, width=0):
        self.text, self.command, self.kind, self.enabled, self.k = text, command, kind, True, k
        self.font = font(10, True)
        probe = tk.Label(parent, text=text, font=self.font)
        w, h = max(probe.winfo_reqwidth() + round(28 * k), round(width * k)), probe.winfo_reqheight() + round(14 * k)
        probe.destroy()
        super().__init__(parent, width=w, height=h, bg=parent["background"], highlightthickness=0, takefocus=1,
                         cursor="hand2")
        self.hover = self.focused = False
        for ev, attr, v in (("<Enter>", "hover", True), ("<Leave>", "hover", False), ("<FocusIn>", "focused", True),
                            ("<FocusOut>", "focused", False)):
            self.bind(ev, lambda e, a=attr, v=v: (setattr(self, a, v), self.paint()))
        for ev in ("<ButtonRelease-1>", "<Return>", "<space>"):
            self.bind(ev, self._pressed)
        self.dims = (w, h)
        self.paint()

    def _pressed(self, e):
        self.invoke()
        return "break"  # the window has a meaning for Enter as well

    def invoke(self):
        if self.enabled:
            self.command()

    def enable(self, on: bool):
        self.enabled = on
        self.configure(cursor="hand2" if on else "arrow", takefocus=int(on))
        self.paint()

    def paint(self):
        self.delete("all")
        (w, h), r = self.dims, round(7 * self.k)
        base, over, fg = self.COLORS[self.kind]
        fill = (over if self.hover else base) if self.enabled else "#0c0c0d"
        x, y = w - 1, h - 1
        pts = [r, 0, x - r, 0, x, 0, x, r, x, y - r, x, y, x - r, y, r, y, 0, y, 0, y - r, 0, r, 0, 0]
        self.create_polygon(pts, smooth=True, fill=fill, outline=MUTED if self.focused and self.enabled else fill)
        self.create_text(w / 2, h / 2, text=self.text, font=self.font, fill=fg if self.enabled else "#45454a")


def check_row(parent, state, title, detail="", k=1.0):
    """One line of a checklist. Returns the frame, so that a button can be put on its right."""
    f = tk.Frame(parent, bg=parent["background"])
    f.pack(fill="x", pady=round(5 * k))
    mark, color = MARKS[state]
    tk.Label(f, text=mark, font=font(13, True), fg=color, bg=f["background"], width=2).pack(side="left", anchor="n")
    right = tk.Frame(f, bg=f["background"])
    right.pack(side="right", anchor="n")
    mid = tk.Frame(f, bg=f["background"])
    mid.pack(side="left", fill="x", expand=True, padx=(round(6 * k), round(10 * k)))
    label(mid, title, 11, bold=True).pack(fill="x")
    if detail:
        label(mid, detail, 10, WARN if state == "warn" else BAD if state == "bad" else MUTED, wrap=1).pack(fill="x")
    return right
