"""Monitors, video modes and gamma tables on Linux, over X11 (RandR). displays.py takes its functions from here.

Wayland does not let a program set gamma tables or place windows. colors.check() says so and stops there.
"""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
from contextlib import contextmanager
from ctypes import POINTER, Structure, byref, c_char_p, c_int, c_uint, c_ulong, c_ushort, c_void_p, cast

from . import EasyDasError, clean_env
from .displays import Display, Edid


class _Resources(Structure):
    _fields_ = [("time", c_ulong), ("ctime", c_ulong), ("ncrtc", c_int), ("crtcs", POINTER(c_ulong)), ("noutput", c_int),
                ("outputs", POINTER(c_ulong)), ("nmode", c_int), ("modes", c_void_p)]


class _Output(Structure):
    _fields_ = [("time", c_ulong), ("crtc", c_ulong), ("name", c_char_p), ("name_len", c_int), ("mm_w", c_ulong), ("mm_h", c_ulong),
                ("connection", c_ushort), ("subpixel", c_ushort), ("ncrtc", c_int), ("crtcs", c_void_p), ("nclone", c_int),
                ("clones", c_void_p), ("nmode", c_int), ("npreferred", c_int), ("modes", c_void_p)]


class _Crtc(Structure):
    _fields_ = [("time", c_ulong), ("x", c_int), ("y", c_int), ("w", c_uint), ("h", c_uint), ("mode", c_ulong), ("rotation", c_ushort),
                ("noutput", c_int), ("outputs", c_void_p), ("rotations", c_ushort), ("npossible", c_int), ("possible", c_void_p)]


class _Mode(Structure):
    _fields_ = [("id", c_ulong), ("w", c_uint), ("h", c_uint), ("clock", c_ulong), ("hss", c_uint), ("hse", c_uint), ("htotal", c_uint),
                ("hskew", c_uint), ("vss", c_uint), ("vse", c_uint), ("vtotal", c_uint), ("name", c_char_p), ("name_len", c_uint),
                ("flags", c_ulong)]


class _Gamma(Structure):
    _fields_ = [("size", c_int), ("red", POINTER(c_ushort)), ("green", POINTER(c_ushort)), ("blue", POINTER(c_ushort))]


_libs = None
_HANDLER = ctypes.CFUNCTYPE(c_int, c_void_p, c_void_p)
_quiet = _HANDLER(lambda dpy, event: 0)  # the standard handler ends the whole program


def _load():
    global _libs
    if _libs is None:
        try:
            x, r = ctypes.CDLL("libX11.so.6"), ctypes.CDLL("libXrandr.so.2")
        except OSError as e:
            raise EasyDasError(f"The X11 libraries are missing ({e}). Install libx11 and libxrandr") from None
        x.XOpenDisplay.restype, x.XOpenDisplay.argtypes = c_void_p, [c_char_p]
        x.XCloseDisplay.argtypes = [c_void_p]
        x.XSync.argtypes = [c_void_p, c_int]
        x.XDefaultRootWindow.restype, x.XDefaultRootWindow.argtypes = c_ulong, [c_void_p]
        x.XInternAtom.restype, x.XInternAtom.argtypes = c_ulong, [c_void_p, c_char_p, c_int]
        x.XFree.argtypes = [c_void_p]
        x.XSetErrorHandler.restype, x.XSetErrorHandler.argtypes = c_void_p, [c_void_p]
        r.XRRGetScreenResourcesCurrent.restype = POINTER(_Resources)
        r.XRRGetScreenResourcesCurrent.argtypes = [c_void_p, c_ulong]
        r.XRRFreeScreenResources.argtypes = [POINTER(_Resources)]
        r.XRRGetOutputInfo.restype, r.XRRGetOutputInfo.argtypes = POINTER(_Output), [c_void_p, POINTER(_Resources), c_ulong]
        r.XRRFreeOutputInfo.argtypes = [POINTER(_Output)]
        r.XRRGetCrtcInfo.restype, r.XRRGetCrtcInfo.argtypes = POINTER(_Crtc), [c_void_p, POINTER(_Resources), c_ulong]
        r.XRRFreeCrtcInfo.argtypes = [POINTER(_Crtc)]
        r.XRRGetOutputPrimary.restype, r.XRRGetOutputPrimary.argtypes = c_ulong, [c_void_p, c_ulong]
        r.XRRGetOutputProperty.argtypes = [c_void_p, c_ulong, c_ulong, ctypes.c_long, ctypes.c_long, c_int, c_int, c_ulong,
                                           POINTER(c_ulong), POINTER(c_int), POINTER(c_ulong), POINTER(c_ulong), POINTER(c_void_p)]
        r.XRRGetCrtcGammaSize.argtypes = [c_void_p, c_ulong]
        r.XRRGetCrtcGamma.restype, r.XRRGetCrtcGamma.argtypes = POINTER(_Gamma), [c_void_p, c_ulong]
        r.XRRAllocGamma.restype, r.XRRAllocGamma.argtypes = POINTER(_Gamma), [c_int]
        r.XRRSetCrtcGamma.argtypes = [c_void_p, c_ulong, POINTER(_Gamma)]
        r.XRRFreeGamma.argtypes = [POINTER(_Gamma)]
        _libs = x, r
    return _libs


@contextmanager
def _screen():
    """Yields (libX11, libXrandr, connection, root window, resources)."""
    x, r = _load()
    dpy = x.XOpenDisplay(None)
    if not dpy:
        raise EasyDasError("There is no X11 screen to connect to")
    before = x.XSetErrorHandler(cast(_quiet, c_void_p))
    try:
        root = x.XDefaultRootWindow(dpy)
        res = r.XRRGetScreenResourcesCurrent(dpy, root)
        if not res:
            raise EasyDasError("The X server does not offer RandR")
        try:
            yield x, r, dpy, root, res
            x.XSync(dpy, 0)  # errors arrive while they are still kept quiet
        finally:
            r.XRRFreeScreenResources(res)
    finally:
        x.XSetErrorHandler(before)
        x.XCloseDisplay(dpy)


def _edid(x, r, dpy, output) -> Edid | None:
    kind, fmt, n, left, data = c_ulong(), c_int(), c_ulong(), c_ulong(), c_void_p()
    r.XRRGetOutputProperty(dpy, output, x.XInternAtom(dpy, b"EDID", 0), 0, 128, 0, 0, 0, byref(kind), byref(fmt), byref(n), byref(left),
                           byref(data))
    if not data:
        return None
    try:
        return Edid.parse(ctypes.string_at(data, n.value)) if fmt.value == 8 else None
    except ValueError:
        return None
    finally:
        x.XFree(data)


def _outputs(at):
    """(output id, name, crtc id, (x, y, width, height), refresh) of each monitor that shows something."""
    x, r, dpy, root, res = at
    rates = {m.id: m.clock / (m.htotal * m.vtotal) for m in cast(res[0].modes, POINTER(_Mode))[: res[0].nmode] if m.htotal and m.vtotal}
    for o in res[0].outputs[: res[0].noutput]:
        info = r.XRRGetOutputInfo(dpy, res, o)
        if not info:
            continue
        try:
            if info[0].connection != 0 or not info[0].crtc:
                continue
            c = r.XRRGetCrtcInfo(dpy, res, info[0].crtc)
            if not c:
                continue
            try:
                yield (o, info[0].name.decode("utf-8", "replace"), info[0].crtc, (c[0].x, c[0].y, c[0].w, c[0].h),
                       round(rates.get(c[0].mode, 0)))
            finally:
                r.XRRFreeCrtcInfo(c)
        finally:
            r.XRRFreeOutputInfo(info)


def list_displays() -> list[Display]:
    with _screen() as at:
        x, r, dpy, root, _ = at
        first = r.XRRGetOutputPrimary(dpy, root)
        return [Display(name, rect, hz, o == first, _edid(x, r, dpy, o), name) for o, name, _, rect, hz in _outputs(at)]


def current_rect(device: str) -> tuple[int, int, int, int]:
    with _screen() as at:
        for _, name, _, rect, _ in _outputs(at):
            if name == device:
                return rect
    raise EasyDasError(f"{device} is no longer connected")


# ---------------------------------------------------------------- gamma tables
def _crtc(at, device: str) -> int | None:
    return next((c for _, name, c, _, _ in _outputs(at) if name == device), None)


def _get(at, crtc) -> list[list[int]] | None:
    g = at[1].XRRGetCrtcGamma(at[2], crtc)
    if not g:
        return None
    try:
        return [list(c[: g[0].size]) for c in (g[0].red, g[0].green, g[0].blue)]
    finally:
        at[1].XRRFreeGamma(g)


def _set(at, crtc, tables: list[list[int]]) -> bool:
    x, r, dpy, *_ = at
    g = r.XRRAllocGamma(len(tables[0]))
    if not g:
        return False
    try:
        for to, table in zip((g[0].red, g[0].green, g[0].blue), tables):
            for i, v in enumerate(table):
                to[i] = v
        r.XRRSetCrtcGamma(dpy, crtc, g)
        x.XSync(dpy, 0)
    finally:
        r.XRRFreeGamma(g)
    now = _get(at, crtc)
    return bool(now) and max(abs(a - b) for t, u in zip(now, tables) for a, b in zip(t, u)) < 300


def _resized(luts, size: int) -> list[list[int]]:
    """Curves of 256 steps for a table that can be longer, as on many cards."""
    out = []
    for lut in luts:
        line = []
        for i in range(size):
            at = i * 255 / (size - 1)
            k = min(254, int(at))
            line.append(round((lut[k] + (lut[k + 1] - lut[k]) * (at - k)) * 65535))
        out.append(line)
    return out


def set_gamma(device: str, luts) -> bool:
    """Put curves in the video card, unless they are there already."""
    if wayland():
        return False
    with _screen() as at:
        crtc = _crtc(at, device)
        size = at[1].XRRGetCrtcGammaSize(at[2], crtc) if crtc else 0
        if size < 2:
            return False
        want, have = _resized(luts, size), _get(at, crtc)
        if have and max(abs(a - b) for t, u in zip(want, have) for a, b in zip(t, u)) < 300:
            return True
        return _set(at, crtc, want)


@contextmanager
def linear_gamma(device: str):
    with _screen() as at:
        crtc = _crtc(at, device)
        old = _get(at, crtc) if crtc else None
    flat = [[i / 255 for i in range(256)]] * 3
    try:
        yield lambda: set_gamma(device, flat)
    finally:
        if old:
            with _screen() as at:
                if crtc := _crtc(at, device):
                    _set(at, crtc, old)


def wayland() -> bool:
    return os.environ.get("XDG_SESSION_TYPE") == "wayland" or bool(os.environ.get("WAYLAND_DISPLAY"))


# ---------------------------------------------------------------- video modes, and staying awake
_modes: dict[str, tuple[str, str]] = {}  # device -> (mode, rate) from before


def _xrandr(*args) -> str:
    try:
        r = subprocess.run(["xrandr", *args], capture_output=True, text=True, timeout=20, env=clean_env())
    except (OSError, subprocess.SubprocessError):
        return ""
    return r.stdout or "ok" if r.returncode == 0 else ""


def _listed(text: str, device: str) -> list[tuple[int, int, str, bool]]:
    """(width, height, rate, in use) from xrandr's list."""
    out, here = [], False
    for line in text.splitlines():
        if not line.startswith(" "):
            here = line.startswith(device + " ")
        elif here and (m := re.match(r"\s+(\d+)x(\d+)\s+(.*)", line)):
            out += [(int(m[1]), int(m[2]), rate, "*" in marks) for rate, marks in re.findall(r"(\d+\.\d+)([*+ ]*)", m[3])]
    return out


def set_mode(device: str, width: int, height: int, hz: float) -> bool:
    modes = _listed(_xrandr("--query"), device)
    fits = [(abs(float(rate) - hz), rate) for w, h, rate, _ in modes if (w, h) == (width, height) and abs(float(rate) - hz) <= 1.5]
    if not fits:
        return False
    if now := next(((f"{w}x{h}", rate) for w, h, rate, used in modes if used), None):
        _modes.setdefault(device, now)
    return bool(_xrandr("--output", device, "--mode", f"{width}x{height}", "--rate", min(fits)[1]))


def restore_mode(device: str) -> None:
    if old := _modes.pop(device, None):
        _xrandr("--output", device, "--mode", old[0], "--rate", old[1])


@contextmanager
def keep_awake():
    """No screensaver and no display sleep. Both helpers stop when this ends."""
    guard = saver = dpy = None
    try:
        guard = subprocess.Popen(["systemd-inhibit", "--what=idle:sleep", "--who=EasyDAS", "--why=Measuring the monitor", "sleep",
                                  "86400"], env=clean_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
    except OSError:
        pass
    try:
        x, _ = _load()
        saver = ctypes.CDLL("libXss.so.1")
        saver.XScreenSaverSuspend.argtypes = [c_void_p, c_int]
        dpy = x.XOpenDisplay(None)
        if dpy:
            saver.XScreenSaverSuspend(dpy, 1)
            x.XSync(dpy, 0)
    except (OSError, EasyDasError):
        pass
    try:
        yield
    finally:
        if guard:
            guard.terminate()
            guard.wait()
        if dpy:
            _load()[0].XCloseDisplay(dpy)  # the server lets go of the screensaver with it
