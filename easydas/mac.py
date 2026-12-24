"""Monitors, video modes and gamma tables on macOS (Core Graphics). displays.py takes its functions from here.

macOS puts its own gamma tables and video mode back when the process that changed them ends. So the background process
keeps the curve by staying alive.
"""
from __future__ import annotations

import ctypes
import json
import subprocess
from contextlib import contextmanager
from ctypes import POINTER, Structure, byref, c_double, c_float, c_int, c_long, c_size_t, c_uint32, c_void_p

from . import EasyDasError
from .displays import KNOWN, Display, Edid


class _Rect(Structure):
    _fields_ = [("x", c_double), ("y", c_double), ("w", c_double), ("h", c_double)]


_libs = None


def _load():
    global _libs
    if _libs is None:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cg.CGGetActiveDisplayList.argtypes = [c_uint32, POINTER(c_uint32), POINTER(c_uint32)]
        cg.CGMainDisplayID.restype = c_uint32
        cg.CGDisplayBounds.restype, cg.CGDisplayBounds.argtypes = _Rect, [c_uint32]
        for n in ("Vendor", "Model", "Serial"):
            f = getattr(cg, f"CGDisplay{n}Number")
            f.restype, f.argtypes = c_uint32, [c_uint32]
        cg.CGDisplayIsActive.argtypes = [c_uint32]
        cg.CGDisplayCopyDisplayMode.restype, cg.CGDisplayCopyDisplayMode.argtypes = c_void_p, [c_uint32]
        cg.CGDisplayCopyAllDisplayModes.restype, cg.CGDisplayCopyAllDisplayModes.argtypes = c_void_p, [c_uint32, c_void_p]
        cg.CGDisplayModeGetRefreshRate.restype, cg.CGDisplayModeGetRefreshRate.argtypes = c_double, [c_void_p]
        for n in ("PixelWidth", "PixelHeight"):
            f = getattr(cg, f"CGDisplayModeGet{n}")
            f.restype, f.argtypes = c_size_t, [c_void_p]
        cg.CGDisplayModeRelease.argtypes = [c_void_p]
        cg.CGDisplaySetDisplayMode.argtypes = [c_uint32, c_void_p, c_void_p]
        table = POINTER(c_float)
        cg.CGSetDisplayTransferByTable.argtypes = [c_uint32, c_uint32, table, table, table]
        cg.CGGetDisplayTransferByTable.argtypes = [c_uint32, c_uint32, table, table, table, POINTER(c_uint32)]
        cf.CFArrayGetCount.restype, cf.CFArrayGetCount.argtypes = c_long, [c_void_p]
        cf.CFArrayGetValueAtIndex.restype, cf.CFArrayGetValueAtIndex.argtypes = c_void_p, [c_void_p, c_long]
        cf.CFRelease.argtypes = [c_void_p]
        _libs = cg, cf
    return _libs


_names: dict[tuple[int, int], str] = {}
_asked = False


def _name(vendor: int, model: int) -> str:
    """The monitor's own name. macOS only tells it through a slow program, so ask once per new monitor."""
    global _asked
    if (vendor, model) not in _names:
        try:
            text = subprocess.run(["/usr/sbin/system_profiler", "-json", "SPDisplaysDataType"], capture_output=True, text=True, timeout=30,
                                  stdin=subprocess.DEVNULL).stdout
            for card in json.loads(text)["SPDisplaysDataType"]:
                for d in card.get("spdisplays_ndrvs", []):
                    key = int(d.get("_spdisplays_display-vendor-id", "0"), 16), int(d.get("_spdisplays_display-product-id", "0"), 16)
                    _names[key] = d.get("_name", "")
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            pass
        _names.setdefault((vendor, model), "")
    return _names[vendor, model]


def _edid(cg, i: int) -> Edid | None:
    """What macOS passes on of it. Whether the input is analog is not among that, so go by the maker."""
    vendor, model, serial = cg.CGDisplayVendorNumber(i), cg.CGDisplayModelNumber(i), cg.CGDisplaySerialNumber(i)
    if vendor in (0, 0xFFFFFFFF, 0x610, 0x756E6B6E):  # unknown, or Apple's own
        return None
    maker = "".join(chr(64 + ((vendor >> s) & 31)) for s in (10, 5, 0))
    id_, name = f"{maker}{model & 0xFFFF:04X}", _name(vendor, model)
    return Edid(id_, name, str(serial) if serial not in (0, 0x01010101) else "", 0, 0, id_ in KNOWN or maker == "SNY", (0, 0))


def list_displays() -> list[Display]:
    cg, _ = _load()
    ids, n = (c_uint32 * 16)(), c_uint32()
    if cg.CGGetActiveDisplayList(16, ids, byref(n)):
        raise EasyDasError("macOS does not tell which monitors there are")
    out = []
    for i in ids[: n.value]:
        r, mode = cg.CGDisplayBounds(i), cg.CGDisplayCopyDisplayMode(i)
        hz = round(cg.CGDisplayModeGetRefreshRate(mode)) if mode else 0
        cg.CGDisplayModeRelease(mode)
        out.append(Display(f"Display {i}", (int(r.x), int(r.y), int(r.w), int(r.h)), hz, i == cg.CGMainDisplayID(), _edid(cg, i), str(i)))
    return out


def _id(device: str) -> int:
    return int(device.rsplit(" ", 1)[-1])


def current_rect(device: str) -> tuple[int, int, int, int]:
    cg, _ = _load()
    if not cg.CGDisplayIsActive(_id(device)):
        raise EasyDasError(f"{device} is no longer connected")
    r = cg.CGDisplayBounds(_id(device))
    return int(r.x), int(r.y), int(r.w), int(r.h)


# ---------------------------------------------------------------- gamma tables
def set_gamma(device: str, luts) -> bool:
    cg, _ = _load()
    return cg.CGSetDisplayTransferByTable(_id(device), 256, *((c_float * 256)(*lut) for lut in luts)) == 0


@contextmanager
def linear_gamma(device: str):
    cg, _ = _load()
    old, n = [(c_float * 256)() for _ in range(3)], c_uint32()
    saved = cg.CGGetDisplayTransferByTable(_id(device), 256, *old, byref(n)) == 0 and n.value == 256
    flat = [[i / 255 for i in range(256)]] * 3
    try:
        yield lambda: set_gamma(device, flat)
    finally:
        if saved:
            set_gamma(device, [list(t) for t in old])


# ---------------------------------------------------------------- video modes, and staying awake
_before: dict[str, int] = {}


def set_mode(device: str, width: int, height: int, hz: float) -> bool:
    cg, cf = _load()
    modes = cg.CGDisplayCopyAllDisplayModes(_id(device), None)
    if not modes:
        return False
    try:
        best = None
        for k in range(cf.CFArrayGetCount(modes)):
            m = cf.CFArrayGetValueAtIndex(modes, k)
            err = abs(cg.CGDisplayModeGetRefreshRate(m) - hz)
            if (cg.CGDisplayModeGetPixelWidth(m), cg.CGDisplayModeGetPixelHeight(m)) == (width, height) and err <= 1.5:
                best = min(best or (err, m), (err, m))
        if best is None:
            return False
        if device not in _before:
            _before[device] = cg.CGDisplayCopyDisplayMode(_id(device))
        return cg.CGDisplaySetDisplayMode(_id(device), best[1], None) == 0
    finally:
        cf.CFRelease(modes)


def restore_mode(device: str) -> None:
    if old := _before.pop(device, None):
        cg, _ = _load()
        cg.CGDisplaySetDisplayMode(_id(device), old, None)
        cg.CGDisplayModeRelease(old)


@contextmanager
def keep_awake():
    try:
        p = subprocess.Popen(["/usr/bin/caffeinate", "-dis"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    except OSError:
        p = None
    try:
        yield
    finally:
        if p:
            p.terminate()
            p.wait()


# ---------------------------------------------------------------- which program has the keyboard
def _send(to, what: bytes, *args, returns=c_void_p, kinds=()):
    """An Objective-C message."""
    objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
    objc.objc_getClass.restype, objc.objc_getClass.argtypes = c_void_p, [ctypes.c_char_p]
    objc.sel_registerName.restype, objc.sel_registerName.argtypes = c_void_p, [ctypes.c_char_p]
    call = ctypes.CFUNCTYPE(returns, c_void_p, c_void_p, *kinds)(ctypes.cast(objc.objc_msgSend, c_void_p).value)
    return call(objc.objc_getClass(to) if isinstance(to, bytes) else to, objc.sel_registerName(what), *args)


def _app():
    return _send(b"NSApplication", b"sharedApplication")


def stay_in_background() -> None:
    """For the pattern window: no icon in the Dock, and the keyboard stays with the program."""
    _send(_app(), b"setActivationPolicy:", 1, kinds=(c_long,))


def come_forward() -> None:
    _send(_app(), b"activateIgnoringOtherApps:", 1, kinds=(c_int,))


def cover(rect: tuple[int, int, int, int]) -> None:
    """Put this process' only window over all of a screen, without a frame, and above the menu bar and the Dock."""
    cg, _ = _load()
    x, y, w, h = rect
    main = cg.CGDisplayBounds(cg.CGMainDisplayID())  # windows are placed from the bottom of the main screen
    frame = _Rect(x, main.h - y - h, w, h)
    windows = _send(_app(), b"windows")
    for i in range(_send(windows, b"count", returns=c_long)):
        win = _send(windows, b"objectAtIndex:", i, kinds=(c_long,))
        if _send(win, b"isVisible", returns=ctypes.c_bool):
            _send(win, b"setStyleMask:", 0, kinds=(c_long,))
            _send(win, b"setHasShadow:", 0, kinds=(c_int,))
            _send(win, b"setLevel:", 1000, kinds=(c_long,))  # that of screen savers
            _send(win, b"setFrame:display:", frame, 1, kinds=(_Rect, c_int))
