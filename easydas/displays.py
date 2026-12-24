"""Finds the attached monitors, their EDID and their position on the desktop.

What is here is for Windows. x11.py and mac.py replace those functions at the end of this file."""
from __future__ import annotations

import ctypes
import re
import sys
from contextlib import contextmanager
from ctypes import wintypes as w
from dataclasses import dataclass

from . import EasyDasError

# EDID ids of rebadged Sony monitors whose EDID may carry no name. The second item lists the
# .mdl files to use, best first.
KNOWN = {
    "HWP12D3": ("HP P1130", ("9358", "9328")),  # P4819 is HP's product number for the P1130
}


@dataclass(frozen=True)
class Edid:
    id: str
    name: str
    serial: str
    week: int
    year: int
    analog: bool
    size_cm: tuple[int, int]

    @classmethod
    def parse(cls, b: bytes) -> "Edid":
        if len(b) < 128 or b[:8] != b"\0\xff\xff\xff\xff\xff\xff\0":
            raise ValueError("not an EDID")
        m = int.from_bytes(b[8:10], "big")
        maker = "".join(chr(64 + ((m >> s) & 31)) for s in (10, 5, 0))
        text = {}
        for o in range(54, 126, 18):
            if b[o : o + 3] == b"\0\0\0":
                text[b[o + 3]] = b[o + 5 : o + 18].split(b"\n")[0].decode("latin-1").strip()
        number = int.from_bytes(b[12:16], "little")
        return cls(f"{maker}{int.from_bytes(b[10:12], 'little'):04X}", text.get(0xFC, ""),
                   text.get(0xFF, "") or (str(number) if number not in (0, 0x01010101) else ""), b[16], 1990 + b[17], not b[20] & 0x80, (b[21], b[22]))


@dataclass(frozen=True)
class Display:
    device: str  # \\.\DISPLAY1
    rect: tuple[int, int, int, int]  # x, y, width, height
    refresh: int
    primary: bool
    edid: Edid | None
    port: str = ""  # Windows' name for this monitor on this connector: tells two of the same kind apart

    @property
    def key(self) -> str:
        """To find the same monitor again."""
        return "|".join((self.edid.id, self.edid.serial, self.port) if self.edid else ("", "", self.port))

    @property
    def label(self) -> str:
        """For choosing from a list."""
        e = self.edid
        return (f"{self.model}  ({self.device.strip(chr(92) + '.')}, {self.rect[2]} x {self.rect[3]}"
                + (f", serial {e.serial}" if e and e.serial else "") + ("" if not e or e.analog else ", digital input") + ")")

    @property
    def model(self) -> str:
        if not self.edid:
            return "unknown monitor"
        return self.edid.name or KNOWN.get(self.edid.id, (self.edid.id,))[0]

    @property
    def mdl_candidates(self) -> tuple[str, ...]:
        return KNOWN.get(self.edid.id, ("", ()))[1] if self.edid else ()


class _DisplayDevice(ctypes.Structure):
    _fields_ = [("cb", w.DWORD), ("DeviceName", w.WCHAR * 32), ("DeviceString", w.WCHAR * 128),
                ("StateFlags", w.DWORD), ("DeviceID", w.WCHAR * 128), ("DeviceKey", w.WCHAR * 128)]


class DevMode(ctypes.Structure):
    _fields_ = [("dmDeviceName", w.WCHAR * 32), ("dmSpecVersion", w.WORD), ("dmDriverVersion", w.WORD),
                ("dmSize", w.WORD), ("dmDriverExtra", w.WORD), ("dmFields", w.DWORD),
                ("x", w.LONG), ("y", w.LONG), ("orientation", w.DWORD), ("fixedOutput", w.DWORD),
                ("dmColor", w.SHORT), ("dmDuplex", w.SHORT), ("dmYResolution", w.SHORT),
                ("dmTTOption", w.SHORT), ("dmCollate", w.SHORT), ("dmFormName", w.WCHAR * 32),
                ("dmLogPixels", w.WORD), ("dmBitsPerPel", w.DWORD), ("dmPelsWidth", w.DWORD),
                ("dmPelsHeight", w.DWORD), ("dmDisplayFlags", w.DWORD), ("dmDisplayFrequency", w.DWORD),
                ("rest", w.DWORD * 8)]


def _user32():
    if sys.platform != "win32":
        raise EasyDasError("This needs Windows")
    return ctypes.WinDLL("user32", use_last_error=True)


def _edid(device_id: str) -> Edid | None:
    import winreg

    m = re.match(r"\\\\\?\\DISPLAY#([^#]+)#([^#]+)#", device_id)
    if not m:
        return None
    key = rf"SYSTEM\CurrentControlSet\Enum\DISPLAY\{m[1]}\{m[2]}\Device Parameters"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key) as k:
            return Edid.parse(winreg.QueryValueEx(k, "EDID")[0])
    except (OSError, ValueError):
        return None


def list_displays() -> list[Display]:
    u, out = _user32(), []
    dpi_aware()
    i = 0
    while True:
        dev = _DisplayDevice(cb=ctypes.sizeof(_DisplayDevice))
        if not u.EnumDisplayDevicesW(None, i, ctypes.byref(dev), 0):
            return out
        i += 1
        if not dev.StateFlags & 1:  # not part of the desktop
            continue
        dm = _mode(u, dev.DeviceName, -1)
        if dm is None:
            continue
        j = 0
        while True:
            mon = _DisplayDevice(cb=ctypes.sizeof(_DisplayDevice))
            if not u.EnumDisplayDevicesW(dev.DeviceName, j, ctypes.byref(mon), 1):
                break
            j += 1
            if mon.StateFlags & 1:  # attached monitors that are switched off are listed too
                out.append(Display(dev.DeviceName, (dm.x, dm.y, dm.dmPelsWidth, dm.dmPelsHeight),
                                   dm.dmDisplayFrequency, bool(dev.StateFlags & 4), _edid(mon.DeviceID),
                                   (mon.DeviceID.split("#") + [""] * 3)[2]))


def current_rect(device: str) -> tuple[int, int, int, int]:
    dm = _mode(_user32(), device, -1)
    if dm is None:
        raise EasyDasError(f"{device} is no longer connected")
    return dm.x, dm.y, dm.dmPelsWidth, dm.dmPelsHeight


def dpi_aware() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
    except (OSError, AttributeError):
        pass


def likely(d: Display, names=()) -> bool:
    """Is this a CRT that the program can calibrate? names: the models that WinDAS knows, which adds rebadged ones."""
    e = d.edid
    if not e or not e.analog or re.match(r"SDM|MFM|KLV", e.name, re.I):  # Sony's own flat screens
        return False
    words = re.split(r"[\s/]+", e.name.lower())
    return e.id in KNOWN or e.id.startswith("SNY") or any(n.lower() in words for n in names if len(n) > 3)


def find_crt(displays: list[Display], wanted: str = "", names=()) -> Display | None:
    """The monitor chosen earlier (its key), or else the one that is likely a CRT, if there is exactly one."""
    if wanted:
        if same := [d for d in displays if d.key == wanted]:
            return same[0]
        same = [d for d in displays if d.edid and d.key.split("|")[:2] == wanted.split("|")[:2]]  # on another connector
        if len(same) == 1:
            return same[0]
    hits = [d for d in displays if likely(d, names)]
    return hits[0] if len(hits) == 1 else None


# ---------------------------------------------------------------- video modes
def _mode(u, device: str, index: int) -> DevMode | None:
    dm = DevMode()
    dm.dmSize = ctypes.sizeof(DevMode)
    return dm if u.EnumDisplaySettingsW(device, ctypes.c_uint32(index & 0xFFFFFFFF), ctypes.byref(dm)) else None


def set_mode(device: str, width: int, height: int, hz: float) -> bool:
    """Temporarily switch mode. Only modes Windows already offers for this monitor are used."""
    u = _user32()
    best, i = None, 0
    while (dm := _mode(u, device, i)) is not None:
        i += 1
        if (dm.dmPelsWidth, dm.dmPelsHeight, dm.dmBitsPerPel) == (width, height, 32):
            err = abs(dm.dmDisplayFrequency - hz)
            if err <= 1.5 and (best is None or err < best[0]):
                best = (err, dm)
    if best is None:
        return False
    return u.ChangeDisplaySettingsExW(device, ctypes.byref(best[1]), None, 4, None) == 0  # CDS_FULLSCREEN


def restore_mode(device: str) -> None:
    _user32().ChangeDisplaySettingsExW(device, None, None, 0, None)


@contextmanager
def keep_awake():
    """No screensaver and no display sleep while patterns are up. Neither change outlives the session."""
    k, u = ctypes.WinDLL("kernel32"), _user32()
    was = w.BOOL()
    u.SystemParametersInfoW(0x10, 0, ctypes.byref(was), 0)  # SPI_GETSCREENSAVEACTIVE
    k.SetThreadExecutionState.argtypes = [w.DWORD]
    k.SetThreadExecutionState(0x80000003)  # continuous, system and display required
    u.SystemParametersInfoW(0x11, 0, None, 0)  # SPI_SETSCREENSAVEACTIVE
    try:
        yield
    finally:
        k.SetThreadExecutionState(0x80000000)
        u.SystemParametersInfoW(0x11, was.value, None, 0)


# ---------------------------------------------------------------- video card gamma table
@contextmanager
def linear_gamma(device: str):
    """Bypass any calibration curves loaded in the video card. Yields a function that re-applies this."""
    gdi = ctypes.WinDLL("gdi32")
    gdi.CreateDCW.restype = w.HDC
    for f in (gdi.GetDeviceGammaRamp, gdi.SetDeviceGammaRamp):
        f.argtypes = [w.HDC, ctypes.c_void_p]
    gdi.DeleteDC.argtypes = [w.HDC]
    Ramp = w.WORD * 768
    old, flat = Ramp(), Ramp(*[i * 257 for _ in range(3) for i in range(256)])
    dc = gdi.CreateDCW(device, device, None, None)
    if not dc:
        raise EasyDasError(f"Cannot open a device context for {device}")
    saved = gdi.GetDeviceGammaRamp(dc, old)
    try:
        yield lambda: bool(gdi.SetDeviceGammaRamp(dc, flat))
    finally:
        if saved:
            gdi.SetDeviceGammaRamp(dc, old)
        gdi.DeleteDC(dc)


def set_gamma(device: str, luts) -> bool:
    """Put curves (three times 256 steps, 0 to 1) in the video card, unless they are there already."""
    g = ctypes.WinDLL("gdi32")
    g.CreateDCW.restype = w.HDC
    for f in (g.GetDeviceGammaRamp, g.SetDeviceGammaRamp):
        f.argtypes = [w.HDC, ctypes.c_void_p]
    g.DeleteDC.argtypes = [w.HDC]
    dc = g.CreateDCW(device, device, None, None)
    if not dc:
        return False
    try:
        want, have = (ctypes.c_ushort * 768)(*[round(v * 65535) for lut in luts for v in lut]), (ctypes.c_ushort * 768)()
        if g.GetDeviceGammaRamp(dc, have) and max(abs(a - b) for a, b in zip(want, have)) < 300:
            return True
        return bool(g.SetDeviceGammaRamp(dc, want))
    finally:
        g.DeleteDC(dc)


# ---------------------------------------------------------------- the other systems
if sys.platform == "darwin":
    from .mac import current_rect, keep_awake, linear_gamma, list_displays, restore_mode, set_gamma, set_mode  # noqa: F811
elif sys.platform != "win32":
    from .x11 import current_rect, keep_awake, linear_gamma, list_displays, restore_mode, set_gamma, set_mode  # noqa: F811
