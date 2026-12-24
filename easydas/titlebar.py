"""Our own title bar on a normal Windows window, the way Chrome does it.

The window keeps its frame, so moving, resizing, snapping to edges, Alt+Tab and the taskbar all work as
usual. Only the strip with the title is given to the program, by answering one message (WM_NCCALCSIZE)
differently. If anything here fails, the standard title bar stays.
"""
from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from ctypes import wintypes as w
from typing import Callable

WM_DESTROY, WM_NCCALCSIZE, WM_NCHITTEST, WM_QUERYENDSESSION = 0x02, 0x83, 0x84, 0x11
WM_NCLBUTTONDOWN, WM_NCRBUTTONUP, HTCLIENT, HTCAPTION, HTTOP = 0xA1, 0xA5, 1, 2, 12
GLYPHS = {"min": "", "max": "", "restore": "", "close": ""}


def height(k: float) -> int:
    return round(34 * k)


class TitleBar(tk.Frame):
    """Pack at the top of the window. picture is drawn over the sidebar's end; left and right are the colors above the sidebar and above the page."""

    def __init__(self, root: tk.Tk, picture: tk.PhotoImage | None, left: tuple[str, int], right: str, fg: str, hover: str,
                 k: float, on_close: Callable[[], None]):
        super().__init__(root, bg=right, height=height(k))
        self.root, self.k, self.fg, self.hover = root, k, fg, hover
        self.pack_propagate(False)
        side = tk.Canvas(self, bg=left[0], width=left[1], height=height(k), highlightthickness=0)
        side.pack(side="left", fill="y")
        if picture:  # its lower part continues in the sidebar
            side.create_image(0, 0, image=picture, anchor="nw")
        self.buttons = {}
        for what, do in (("close", on_close), ("max", self.toggle), ("min", root.iconify)):
            b = tk.Label(self, text=GLYPHS[what], bg=right, fg=fg, font=("Segoe MDL2 Assets", 8), width=5)
            b.pack(side="right", fill="y")
            over = "#5c1a14" if what == "close" else hover
            b.bind("<Enter>", lambda e, b=b, c=over: b.configure(bg=c))
            b.bind("<Leave>", lambda e, b=b: b.configure(bg=right))
            b.bind("<ButtonRelease-1>", lambda e, b=b, do=do: do() if 0 <= e.x < b.winfo_width() and 0 <= e.y < b.winfo_height()
                   else None)
            self.buttons[what] = b
        for part in (self, side):
            part.bind("<Button-1>", self._drag)
            part.bind("<Double-Button-1>", lambda e: self.toggle())
            part.bind("<Button-3>", self._menu)

        self.busy_reason: Callable[[], str] = lambda: ""  # asked when Windows wants to shut down
        self._old = None
        root.update_idletasks()
        self.hwnd = ctypes.WinDLL("user32").GetAncestor(root.winfo_id(), 2)
        self._hook()
        root.bind("<Configure>", self._configured, add="+")

    # ------------------------------------------------------------ the window procedure
    def _hook(self):
        u = self.u = ctypes.WinDLL("user32")
        LRESULT = ctypes.c_ssize_t
        proc = ctypes.WINFUNCTYPE(LRESULT, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
        u.SetWindowLongPtrW.argtypes, u.SetWindowLongPtrW.restype = [w.HWND, ctypes.c_int, ctypes.c_void_p], ctypes.c_void_p
        u.CallWindowProcW.argtypes, u.CallWindowProcW.restype = [ctypes.c_void_p, w.HWND, w.UINT, w.WPARAM, w.LPARAM], LRESULT
        u.IsZoomed.argtypes = [w.HWND]
        u.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
        u.SetWindowPos.argtypes = [w.HWND, w.HWND] + [ctypes.c_int] * 4 + [w.UINT]
        u.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
        self._border = u.GetSystemMetrics(33) + u.GetSystemMetrics(92)  # resize frame plus its padding
        old = None

        def handle(hwnd, msg, wp, lp):
            if msg == WM_NCCALCSIZE and wp:
                rect = ctypes.cast(lp, ctypes.POINTER(w.RECT))
                top = rect[0].top
                r = u.CallWindowProcW(old, hwnd, msg, wp, lp)
                rect[0].top = top + (self._border if u.IsZoomed(hwnd) else 0)
                return r
            if msg == WM_NCHITTEST:
                r = u.CallWindowProcW(old, hwnd, msg, wp, lp)
                if r == HTCLIENT and not u.IsZoomed(hwnd):
                    rect = w.RECT()
                    u.GetWindowRect(hwnd, ctypes.byref(rect))
                    if ctypes.c_short(lp >> 16 & 0xFFFF).value < rect.top + 5:
                        return HTTOP
                return r
            if msg == WM_QUERYENDSESSION and self.busy_reason():
                return 0
            return u.CallWindowProcW(old, hwnd, msg, wp, lp)

        self._proc = proc(handle)  # must live as long as the window
        old = self._old = u.SetWindowLongPtrW(self.hwnd, -4, ctypes.cast(self._proc, ctypes.c_void_p))
        self.root.bind("<Destroy>", self._unhook, add="+")
        self._refresh()

    def _refresh(self):
        self.u.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, 0x37)  # frame changed; keep size, place and order

    def _unhook(self, e=None):
        if self._old and (e is None or e.widget is self.root):
            self.u.SetWindowLongPtrW(self.hwnd, -4, self._old)
            self._old = None

    # ------------------------------------------------------------ what the bar does
    def _drag(self, e):
        """Let Windows move the window, as if its own title had been grabbed."""
        self.u.ReleaseCapture()
        self.u.PostMessageW(self.hwnd, WM_NCLBUTTONDOWN, HTCAPTION, (e.y_root & 0xFFFF) << 16 | e.x_root & 0xFFFF)

    def _menu(self, e):
        self.u.PostMessageW(self.hwnd, 0x0313, 0, (e.y_root & 0xFFFF) << 16 | e.x_root & 0xFFFF)  # the system menu

    def toggle(self):
        self.root.state("normal" if self.root.state() == "zoomed" else "zoomed")

    def _configured(self, e):
        if e.widget is self.root:
            self.buttons["max"].configure(text=GLYPHS["restore" if self.root.state() == "zoomed" else "max"])

    def set_shutdown_reason(self, text: str):
        """Shown by Windows if somebody shuts the PC down now. Empty: no objection."""
        self.busy_reason = lambda: text
        if text:
            self.u.ShutdownBlockReasonCreate(w.HWND(self.hwnd), ctypes.c_wchar_p(text))
        else:
            self.u.ShutdownBlockReasonDestroy(w.HWND(self.hwnd))


def available() -> bool:
    return sys.platform == "win32"
