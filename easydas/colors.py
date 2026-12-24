"""Finds whatever else on this PC changes the colors that reach the CRT, and holds it off while measuring.

The video card's gamma table is handled by displays.linear_gamma. This is about the rest:
  * AMD driver settings      put to their defaults, and back again afterwards
  * Windows Night light and color filters, HDR, programs such as f.lux    reported: the person has to turn
    them off
  * Nvidia and Intel driver settings                      cannot be read here: the person has to look

What was changed is noted in a file first, so that it is put back even after a crash.
"""
from __future__ import annotations

import csv
import ctypes
import io
import json
import os
import subprocess
import sys
from contextlib import contextmanager
from ctypes import wintypes as w
from dataclasses import dataclass
from pathlib import Path

from . import alive, clean_env

NOTE = Path.home() / "EasyDAS" / "colors-to-put-back.json"

# The same on Linux and macOS, by the name of the process
OTHER_APPS = {"redshift": "Redshift", "redshift-gtk": "Redshift", "gammastep": "Gammastep", "wlsunset": "wlsunset", "xflux": "f.lux",
              "xfluxd": "f.lux", "flux": "f.lux", "displaycal-apply-profiles": "DisplayCAL's profile loader", "lunar": "Lunar",
              "sct": "sct", "f.lux": "f.lux"}

APPS = {"flux.exe": "f.lux", "lightbulb.exe": "LightBulb", "iris.exe": "Iris", "irismini.exe": "Iris mini",
        "sunsetscreen.exe": "SunsetScreen", "careueyes.exe": "CareUEyes", "gammy.exe": "Gammy",
        "redshift.exe": "Redshift", "redshift-gtk.exe": "Redshift", "pangobright.exe": "PangoBright",
        "novideo_srgb.exe": "novideo_srgb", "dwm_lut.exe": "DWM LUT", "dwmlutgui.exe": "DWM LUT",
        "vibrancegui.exe": "vibranceGUI", "displaycal-apply-profiles.exe": "DisplayCAL's profile loader",
        "i1profilertray.exe": "i1Profiler's tray program"}


@dataclass
class Finding:
    state: str  # good, auto (will be handled), block (the person must act), look (cannot be checked)
    name: str
    detail: str


# ---------------------------------------------------------------- Night light
_KEY = (r"Software\Microsoft\Windows\CurrentVersion\CloudStore\Store\DefaultAccount\Current\default$windows.data."
        r"bluelightreduction.bluelightreductionstate\windows.data.bluelightreduction.bluelightreductionstate")
_HEAD, _ON = b"CB\x01\x00", b"\x10\x00"


def _parse_night(data: bytes) -> bool | None:
    """Is it on? None if the data does not look the way it should (the format is not documented)."""
    if len(data) < 25 or data[:4] != _HEAD or data[15:18] != b"\x2a\x2b\x0e" or data[19:23] != _HEAD:
        return None
    return data[23:25] == _ON


def night_light() -> bool | None:
    """Is Windows Night light on? None: this Windows does not tell.

    Only read. Writing the same data back changes what Windows says, but not the picture: tried on Windows 10
    with a colorimeter on the screen. The tint stayed, and white came out at 5700 K where 8000 K was right.
    """
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _KEY) as k:
            return _parse_night(winreg.QueryValueEx(k, "Data")[0])
    except OSError:
        return False  # never used on this PC


# ---------------------------------------------------------------- things only the person can turn off
def color_filter() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\ColorFiltering") as k:
            return bool(winreg.QueryValueEx(k, "Active")[0])
    except OSError:
        return False


def _say(*command) -> str:
    """What a program of the system prints, or nothing."""
    try:
        return subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=10, env=clean_env(),
                              stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def running_apps() -> list[str]:
    if sys.platform != "win32":
        names = {line.strip().rsplit("/", 1)[-1].lower() for line in _say("ps", "-A", "-o", "comm=").splitlines()}
        return sorted({OTHER_APPS[n] for n in names if n in OTHER_APPS})
    try:
        text = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, errors="replace",
                              timeout=20, creationflags=0x08000000).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return sorted({APPS[r[0].lower()] for r in csv.reader(io.StringIO(text)) if r and r[0].lower() in APPS})


def hdr_on(device: str) -> bool:
    """Is Windows' HDR (advanced color) on for this display?"""
    class Header(ctypes.Structure):
        _fields_ = [("type", w.UINT), ("size", w.UINT), ("luid", ctypes.c_ulonglong), ("id", w.UINT)]
        _pack_ = 4

    class Name(ctypes.Structure):
        _fields_ = [("h", Header), ("name", w.WCHAR * 32)]
        _pack_ = 4

    class Color(ctypes.Structure):
        _fields_ = [("h", Header), ("value", w.UINT), ("encoding", w.UINT), ("bits", w.UINT)]
        _pack_ = 4

    u = ctypes.WinDLL("user32")
    paths, modes = w.UINT(), w.UINT()
    if u.GetDisplayConfigBufferSizes(2, ctypes.byref(paths), ctypes.byref(modes)):  # active paths only
        return False
    pbuf, mbuf = (ctypes.c_ubyte * (72 * paths.value))(), (ctypes.c_ubyte * (64 * modes.value))()
    if u.QueryDisplayConfig(2, ctypes.byref(paths), pbuf, ctypes.byref(modes), mbuf, None):
        return False
    for i in range(paths.value):
        p = bytes(pbuf[72 * i : 72 * (i + 1)])  # source: luid, id, mode, status; then target: luid, id, ...
        name = Name(Header(1, ctypes.sizeof(Name), int.from_bytes(p[:8], "little"), int.from_bytes(p[8:12], "little")))
        if u.DisplayConfigGetDeviceInfo(ctypes.byref(name)) or name.name != device:
            continue
        c = Color(Header(9, ctypes.sizeof(Color), int.from_bytes(p[20:28], "little"), int.from_bytes(p[28:32], "little")))
        if not u.DisplayConfigGetDeviceInfo(ctypes.byref(c)) and c.value & 2:
            return True
    return False


def video_card(device: str) -> str:
    from .displays import _DisplayDevice, _user32

    u, i = _user32(), 0
    dev = _DisplayDevice(cb=ctypes.sizeof(_DisplayDevice))
    while u.EnumDisplayDevicesW(None, i, ctypes.byref(dev), 0):
        if dev.DeviceName == device:
            return dev.DeviceString
        i += 1
    return ""


# ---------------------------------------------------------------- AMD's driver settings
AMD_SETTINGS = {1: "brightness", 2: "contrast", 4: "saturation", 8: "hue", 16: "color temperature"}


class _Adapter(ctypes.Structure):
    _fields_ = [("size", ctypes.c_int), ("index", ctypes.c_int), ("udid", ctypes.c_char * 256), ("bus", ctypes.c_int),
                ("dev", ctypes.c_int), ("fn", ctypes.c_int), ("vendor", ctypes.c_int), ("name", ctypes.c_char * 256),
                ("display", ctypes.c_char * 256), ("present", ctypes.c_int), ("exist", ctypes.c_int),
                ("driver", ctypes.c_char * 256), ("driver2", ctypes.c_char * 256), ("pnp", ctypes.c_char * 256),
                ("os_index", ctypes.c_int)]


class _AmdDisplay(ctypes.Structure):
    _fields_ = [("logical", ctypes.c_int), ("physical", ctypes.c_int), ("adapter", ctypes.c_int),
                ("padapter", ctypes.c_int), ("controller", ctypes.c_int), ("name", ctypes.c_char * 256),
                ("maker", ctypes.c_char * 256), ("type", ctypes.c_int), ("output", ctypes.c_int),
                ("connector", ctypes.c_int), ("mask", ctypes.c_int), ("value", ctypes.c_int)]


@contextmanager
def _amd(device: str):
    """Yields (library, adapter, display) for a Windows display, or None without an AMD driver."""
    try:
        lib = ctypes.WinDLL("atiadlxx.dll")
    except OSError:
        yield None
        return
    keep = []

    @ctypes.WINFUNCTYPE(ctypes.c_void_p, ctypes.c_int)
    def alloc(n):
        keep.append(ctypes.create_string_buffer(n))
        return ctypes.addressof(keep[-1])

    if lib.ADL_Main_Control_Create(alloc, 1):
        yield None
        return
    try:
        n, found = ctypes.c_int(), None
        lib.ADL_Adapter_NumberOfAdapters_Get(ctypes.byref(n))
        adapters = (_Adapter * max(n.value, 1))()
        if n.value and not lib.ADL_Adapter_AdapterInfo_Get(adapters, ctypes.sizeof(adapters)):
            for a in adapters:
                if a.present and a.display.decode("latin-1") == device:
                    k, p = ctypes.c_int(), ctypes.POINTER(_AmdDisplay)()
                    if not lib.ADL_Display_DisplayInfo_Get(a.index, ctypes.byref(k), ctypes.byref(p), 0):
                        for i in range(k.value):
                            if p[i].value & 3 == 3 and p[i].adapter == a.index:  # connected and in use
                                found = lib, a.index, p[i].logical
        yield found
    finally:
        lib.ADL_Main_Control_Destroy()


def amd_settings(device: str) -> dict[int, tuple[int, int]] | None:
    """{setting: (now, default)}, or None if the driver does not tell."""
    with _amd(device) as at:
        if not at:
            return None
        lib, a, d = at
        out = {}
        for kind in AMD_SETTINGS:
            now, default, lo, hi, step = (ctypes.c_int() for _ in range(5))
            if not lib.ADL_Display_Color_Get(a, d, kind, *map(ctypes.byref, (now, default, lo, hi, step))):
                out[kind] = now.value, default.value
        return out or None


def amd_set(device: str, values: dict[int, int]) -> bool:
    with _amd(device) as at:
        if not at:
            return False
        lib, a, d = at
        return not any([lib.ADL_Display_Color_Set(a, d, kind, v) for kind, v in values.items()])


# ---------------------------------------------------------------- all together
def _check_apps() -> list[Finding]:
    apps = running_apps()
    return [Finding("block", " and ".join(apps), "Running. It changes the colors, so quit it completely")] if apps else []


def _check_linux() -> list[Finding]:
    from . import x11

    out = []
    if x11.wayland():
        out.append(Finding("block", "Wayland", "This desktop runs on Wayland, which does not let programs set the video card's curves. Log "
                           "out, and choose an X11 (Xorg) session on the login screen"))
    if _say("gsettings", "get", "org.gnome.settings-daemon.plugins.color", "night-light-enabled") == "true":
        out.append(Finding("block", "Night Light", "On in the desktop's settings, Displays. Turn it off"))
    for tool in ("kreadconfig6", "kreadconfig5"):
        if _say(tool, "--file", "kwinrc", "--group", "NightColor", "--key", "Active") == "true":
            out.append(Finding("block", "Night Color", "On in the desktop's settings, Display. Turn it off"))
            break
    out += _check_apps()
    out.append(Finding("look", "Video driver", "This program cannot read its color settings. If you ever changed them, for example in "
                       "nvidia-settings, set them to default"))
    return out


def _check_mac() -> list[Finding]:
    return [Finding("look", "Night Shift and True Tone", "macOS does not tell if they are on. Turn both off in System Settings, Displays"),
            Finding("look", "HDR", "If the CRT has this switch in System Settings, Displays, turn it off"), *_check_apps()]


def check(device: str) -> list[Finding]:
    """What changes colors on this display right now."""
    if sys.platform != "win32":
        return _check_mac() if sys.platform == "darwin" else _check_linux()
    out = []
    on = night_light()
    if on is None:
        out.append(Finding("look", "Night light", "This version of Windows does not say if it is on. Turn it off in "
                           "Settings, System, Display."))
    else:
        out.append(Finding("block" if on else "good", "Night light", "On. Press Win+A and click Night light, so that the "
                           "orange tint goes away. Turn off its schedule too, or it can come back during a run" if on else "Off"))
    if color_filter():
        out.append(Finding("block", "Windows color filter", "On. Turn it off in Settings, Accessibility (Ease of Access), "
                           "Color filters"))
    if hdr_on(device):
        out.append(Finding("block", "HDR", "On for the CRT. Turn it off in Settings, System, Display"))
    if apps := running_apps():
        out.append(Finding("block", " and ".join(apps), "Running. It changes the colors, so quit it completely"))
    card = video_card(device)
    amd = amd_settings(device)
    if amd is not None:
        off = [AMD_SETTINGS[k] for k, (now, default) in amd.items() if now != default]
        out.append(Finding("auto" if off else "good", card or "AMD driver", (
            f"Changed: {', '.join(off)}. Set to default while measuring, and put back afterwards") if off else
            "Color settings are at their defaults"))
    else:
        where = ("Nvidia Control Panel, Adjust desktop color settings: press Restore Defaults" if "nvidia" in card.lower() else
                 "Intel Graphics Command Center, Display, Color: restore the defaults" if "intel" in card.lower() else
                 "the video card's own control panel: set all colors to default")
        out.append(Finding("look", card or "Video card", f"This program cannot read its color settings. Check in {where}"))
    return out


def put_back(log=print) -> None:
    """Undo what neutral() changed, also if that was in an earlier session that did not end well."""
    try:
        note = json.loads(NOTE.read_text())
    except (OSError, ValueError):
        return
    if note.get("pid", 0) != os.getpid() and alive(note.get("pid", 0)):
        return  # another copy is measuring right now, and needs it this way
    if note.get("amd"):
        if amd_set(note["device"], {int(k): v for k, v in note["amd"].items()}):
            log("The video driver's color settings are back")
        else:
            log("Could not put back the video driver's color settings: "
                + ", ".join(f"{AMD_SETTINGS[int(k)]} {v}" for k, v in note["amd"].items()))
    NOTE.unlink(missing_ok=True)


@contextmanager
def neutral(device: str, log=print):
    """Hold off what can be held off. Yields a function that does it again and returns what is in the way."""
    note = {"device": device, "amd": {}, "pid": os.getpid()}

    def hold() -> list[Finding]:
        if sys.platform != "win32":
            return []
        found = check(device)
        for f in found:
            if f.state != "auto":
                continue
            changed = {k: v for k, v in (amd_settings(device) or {}).items() if v[0] != v[1]}
            for k, (now, _) in changed.items():
                note["amd"].setdefault(str(k), now)
            _save(note)
            if amd_set(device, {k: default for k, (_, default) in changed.items()}):
                log("The video driver's color settings are at default for now")
            else:
                f.state, f.detail = "block", "Could not be reset. Set its colors to default in AMD Software, Display"
        return [f for f in found if f.state == "block"]

    try:
        yield hold
    finally:
        put_back(log)


def _save(note: dict) -> None:
    NOTE.parent.mkdir(parents=True, exist_ok=True)
    NOTE.write_text(json.dumps(note))
