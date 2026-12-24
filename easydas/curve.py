"""The curve in the video card: it gives the shadows back that a CRT with a true black loses.

A CRT whose black is really off is too dark just above black, and no register can change that. So the video
card sends higher levels there: measure what the tube makes of each gray, and turn that around. The three
colors get a curve each, which also takes the tint out of dark gray.

The active curve is kept in a file. A small background process puts it in the video card at login, and again
whenever a game, a new resolution or another program throws it out. It keeps away while patterns are shown.
"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import EasyDasError, clean_env, locks

FOLDER = Path.home() / "EasyDAS" / "curves"
RUN_KEY, RUN_NAME = r"Software\Microsoft\Windows\CurrentVersion\Run", "EasyDAS curve"
WATCHING, PATTERNS = "EasyDAS-curve-watch", "EasyDAS-patterns"  # see locks.py
FLAT = [[i / 255 for i in range(256)]] * 3


def _srgb(v: float) -> float:
    return v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4


# sRGB is what web pages, games and photos on a PC are made for. It is brighter than a power law next to black,
# and compared by eye on a real CRT that made the difference between crushed and good.
TONES = {"sRGB": _srgb, "Gamma 2.2": lambda v: v**2.2, "Gamma 2.4": lambda v: v**2.4}


# ---------------------------------------------------------------- from readings to curves
def _inverse3(m: list[list[float]]) -> list[list[float]] | None:
    a, b, c = m
    det = (a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0]))
    if abs(det) < 1e-9:
        return None
    return [[(m[(j + 1) % 3][(i + 1) % 3] * m[(j + 2) % 3][(i + 2) % 3]
              - m[(j + 1) % 3][(i + 2) % 3] * m[(j + 2) % 3][(i + 1) % 3]) / det for j in range(3)] for i in range(3)]


class Response:
    """What light (1 = white) comes out for each level sent (0..1), per color."""

    READABLE = 0.1  # cd/m2: below this a colorimeter's steps are too coarse to go by
    COLOR_FROM = 0.4  # cd/m2: from here on the color of a reading can be trusted fully

    def __init__(self, white, primaries):
        """white and primaries (red, green, blue at full level) are readings with X, Y and Z."""
        self.white = white
        self.points: list[dict[float, list[float]]] = [{1.0: [1.0]} for _ in range(3)]
        self.split = None
        inv = _inverse3([[getattr(p, c) for p in primaries] for c in "XYZ"])
        if inv:
            parts = [sum(inv[i][j] * getattr(white, c) for j, c in enumerate("XYZ")) for i in range(3)]
            if all(0.85 < p < 1.15 for p in parts):  # the three colors add up to white, as they should
                self.split = [[inv[i][j] / parts[i] for j in range(3)] for i in range(3)]

    def light(self, r) -> list[float]:
        """The share of each color in a reading, as a part of what it has in white."""
        y = max(0.0, r.Y / self.white.Y)
        if not self.split:
            return [y] * 3
        trust = min(1.0, max(0.0, (r.Y - self.READABLE) / (self.COLOR_FROM - self.READABLE)))
        own = [max(0.0, sum(k * getattr(r, c) for k, c in zip(row, "XYZ"))) for row in self.split]
        return [trust * o + (1 - trust) * y for o in own]

    def add(self, sent, r) -> None:
        if r.Y < self.READABLE:
            return
        for c, (s, v) in enumerate(zip(sent, self.light(r))):
            if 0 < s < 1 and v > 0:
                self.points[c].setdefault(round(s, 4), []).append(v)

    def _known(self, c: int) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for s, vs in sorted(self.points[c].items()):
            v = sum(vs) / len(vs)
            if not out or v > out[-1][1] * 1.0001:
                out.append((s, v))
        out[-1] = (1.0, 1.0) if out[-1][0] == 1.0 else out[-1]
        return [p for p in out if p[1] < 1 or p[0] == 1.0]

    @staticmethod
    def _fit(known) -> tuple[float, float]:
        """light = ((sent - cutoff) / (1 - cutoff)) ** gamma, by least squares on the darker half."""
        pts = [p for p in known if p[0] < 0.75]
        best = (math.inf, 0.0, 2.4)
        for n in range(-40, 201):
            b = n / 1000
            if not pts or b >= pts[0][0] - 1e-6:
                break
            xy = [(math.log((s - b) / (1 - b)), math.log(v)) for s, v in pts]
            g = sum(x * y for x, y in xy) / sum(x * x for x, _ in xy)
            best = min(best, (sum((y - g * x) ** 2 for x, y in xy), b, g))
        return best[1], best[2]

    def level_for(self, c: int, want: float, cache: dict) -> float:
        """The level to send for this much light. Below the darkest reading, along the fitted law."""
        if want <= 0:
            return 0.0
        if c not in cache:
            known = self._known(c)
            cache[c] = known, *self._fit(known)
        known, b, g = cache[c]
        s0, v0 = known[0]
        if want <= v0:
            law = lambda v: b + (1 - b) * v ** (1 / g)
            return max(0.0, law(want) + (s0 - law(v0)) * want / v0)
        for (s1, v1), (s2, v2) in zip(known, known[1:]):
            if want <= v2:
                return s1 * (s2 / s1) ** (math.log(want / v1) / math.log(v2 / v1))
        return 1.0

    def curves(self, tone: str) -> list[list[float]]:
        f, cache, out = TONES[tone], {}, []
        for c in range(3):
            line = [0.0]  # black stays black
            for i in range(1, 256):
                line.append(max(line[-1], min(1.0, self.level_for(c, f(i / 255), cache))))
            out.append(line)
        return out


@dataclass
class Curve:
    luts: list[list[float]]
    tone: str
    white: float  # cd/m2
    checks: list[tuple[int, float, float, float]] = field(default_factory=list)  # level, wanted, got (cd/m2), color error

    @property
    def faults(self) -> list[str]:
        bad = [c for c in self.checks if c[1] > 0.3 and (abs(math.log(max(c[2], 1e-3) / c[1])) > 0.18 or c[3] > 0.02)]
        return [f"gray level {lv} gives {got:.2f} cd/m2 instead of {want:.2f}" + (", with a tint" if tint > 0.02 else "")
                for lv, want, got, tint in bad]


def load(device: str, luts) -> bool:
    """Put curves in the video card, unless they are there already."""
    from . import displays

    return displays.set_gamma(device, luts)


# ---------------------------------------------------------------- the active curves, one per monitor
_who = None  # the monitor that active(), adopt() and switch() are about


def use(display) -> None:
    global _who
    _who = display


def chosen():
    return _who


def video_mode() -> list[int] | None:
    """[width, height, Hz] that the monitor in question shows now."""
    from . import displays

    try:
        d = next((d for d in displays.list_displays() if _who and d.device == _who.device), None)
    except (EasyDasError, OSError):
        return None
    return [d.rect[2], d.rect[3], d.refresh] if d else None


def _docs() -> dict[Path, dict]:
    out = {}
    for p in sorted(FOLDER.glob("active*.json")):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            if len(doc["luts"]) == 3 and all(len(x) == 256 for x in doc["luts"]) and "monitor" in doc:
                out[p] = doc
        except (OSError, ValueError, KeyError, TypeError):
            pass
    return out


def _fits(doc: dict, d) -> int:
    """How surely this curve was made for that monitor: 0 not at all, 1 on another connector, 2 or 3 yes."""
    m = doc["monitor"]
    if m is None:
        return 1
    id_, serial, port = [*m, ""][:3]
    if (d.edid.id if d.edid else "") != id_ or serial and d.edid and serial != d.edid.serial:
        return 0
    if not id_ and port != d.port:
        return 0
    return 2 if not port else 3 if port == d.port else 1


def _find(d) -> tuple[Path, dict] | None:
    hits = [(f, p, doc) for p, doc in _docs().items() if (f := _fits(doc, d))]
    if not hits:
        return None
    f, p, doc = max(hits, key=lambda h: h[0])
    if f == 1 and doc["monitor"]:  # moved to another connector, or is it another one of the same kind?
        from . import displays

        try:
            if any(x.port != d.port and _fits(doc, x) == 3 for x in displays.list_displays()):
                return None
        except EasyDasError:
            pass
    return p, doc


def _mine() -> tuple[Path, dict] | None:
    if _who:
        return _find(_who)
    docs = _docs()
    return next(iter(docs.items())) if len(docs) == 1 else None


def active() -> dict | None:
    """The curve that belongs to how the monitor is set now, also if it is switched off."""
    m = _mine()
    return m[1] if m else None


def _write(doc: dict, path: Path | None = None) -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    if path is None:
        name = re.sub(r"[^A-Za-z0-9]+", "-", "-".join(x for x in doc["monitor"] or [] if x)).strip("-")
        path = FOLDER / (f"active-{name}.json" if name else "active.json")
    part = path.with_suffix(".part")
    part.write_text(json.dumps(doc), encoding="utf-8")
    os.replace(part, path)


def describe(curve: Curve, display) -> dict:
    """display: a displays.Display, or None if it is not known."""
    e = display.edid if display else None
    return {"on": True, "monitor": [e.id if e else "", e.serial if e else "", display.port] if display else None,
            "tone": curve.tone, "white": curve.white, "made": time.strftime("%Y-%m-%d %H:%M"), "checks": curve.checks,
            "luts": [[round(v, 5) for v in lut] for lut in curve.luts]}


def adopt(doc: dict | None, at_login: bool = True) -> None:
    """Make this the active curve. None: the way the monitor is set now has no curve."""
    old = _mine()
    if doc is None:
        if old:
            switch(False)
            old[0].unlink(missing_ok=True)
        return
    if old:
        old[0].unlink(missing_ok=True)
    _write({**doc, "at_login": at_login})
    switch(doc.get("on", True))


def switch(on: bool) -> None:
    mine = _mine()
    if not mine:
        return
    _write({**mine[1], "on": on}, mine[0])
    refresh()
    if on:
        apply_now()
    else:
        _load_on(mine[1], FLAT)


def refresh() -> None:
    """Make what starts at login, and what runs now, agree with the curves there are."""
    docs = [d for d in _docs().values() if d["on"]]
    autostart(any(d.get("at_login", True) for d in docs))
    if docs:
        start_watching()


def _load_on(doc: dict, luts) -> None:
    from . import displays

    try:
        for d in displays.list_displays():
            if _fits(doc, d) and (doc["monitor"] or d == displays.find_crt([d])):
                load(d.device, luts)
    except (OSError, EasyDasError):
        pass


def apply_now() -> None:
    """Load each curve that is on, on the monitor that it was made for."""
    from . import displays

    try:
        for d in displays.list_displays():
            hit = _find(d)
            if hit and hit[1]["on"] and (hit[1]["monitor"] or d == displays.find_crt([d])):
                load(d.device, hit[1]["luts"])
    except (OSError, EasyDasError):
        pass


# ---------------------------------------------------------------- at login, and afterwards
def _loader() -> Path:
    """A copy of the packaged program for the background: the one that was downloaded can be moved or replaced."""
    me = Path(sys.executable)
    if me.parent.name == "loader" or sys.platform == "darwin":  # a Mac program is a folder, and can be replaced while it runs
        return me
    st = me.stat()
    own = FOLDER.parent / "loader" / f"easydas-{st.st_size:x}-{int(st.st_mtime):x}{'.exe' if sys.platform == 'win32' else ''}"
    if not own.exists():
        own.parent.mkdir(parents=True, exist_ok=True)
        part = own.with_suffix(".part")
        shutil.copy(me, part)
        os.replace(part, own)
    (own.parent / "current.txt").write_text(own.name, encoding="utf-8")
    for old in own.parent.glob("easydas-*"):
        if old != own:
            try:
                old.unlink()
            except OSError:
                pass  # still running: next time
    return own


def _outdated() -> bool:
    if not getattr(sys, "frozen", False) or sys.platform == "darwin":
        return False
    try:
        return (FOLDER.parent / "loader" / "current.txt").read_text(encoding="utf-8") != Path(sys.executable).name
    except OSError:
        return False


def _command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [str(_loader()), "curve", "watch"]
    exe = Path(sys.executable)
    quiet = exe.with_name("pythonw.exe")
    return [str(quiet if quiet.exists() else exe), "-m", "easydas", "curve", "watch"]


def _login_item() -> Path:
    """The file that makes the system start something at login. Not on Windows."""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "LaunchAgents" / "easydas.curve.plist"
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart" / "easydas-curve.desktop"


def _login_text(command: list[str]) -> str:
    if sys.platform == "darwin":
        import plistlib

        return plistlib.dumps({"Label": "easydas.curve", "ProgramArguments": command, "RunAtLoad": True,
                               "ProcessType": "Interactive"}).decode()
    quoted = " ".join('"' + re.sub(r'(["`$\\])', r"\\\1", c).replace("%", "%%") + '"' for c in command)
    return f"[Desktop Entry]\nType=Application\nName=EasyDAS curve\nExec={quoted}\nNoDisplay=true\nX-GNOME-Autostart-enabled=true\n"


def autostart(on: bool) -> None:
    if sys.platform != "win32":
        item = _login_item()
        if on:
            item.parent.mkdir(parents=True, exist_ok=True)
            item.write_text(_login_text(_command()), encoding="utf-8")
        else:
            item.unlink(missing_ok=True)
        return
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if on:
            winreg.SetValueEx(k, RUN_NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(_command()))
        else:
            try:
                winreg.DeleteValue(k, RUN_NAME)
            except OSError:
                pass


def start_watching() -> None:
    # The packaged program unpacks itself to a folder that goes away with it. This process has to outlive it.
    # If one is running already, the new one waits a moment for it to go, in case it is outdated, and gives up then.
    apart = {"creationflags": 0x08000000 | 0x200} if sys.platform == "win32" else {"start_new_session": True}
    subprocess.Popen(_command(), env={**clean_env(), "PYINSTALLER_RESET_ENVIRONMENT": "1"}, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **apart)


def watch(pause: float = 3.0, rounds: int | None = None) -> None:
    """Keep the active curves in the video card until all are switched off."""
    for _ in range(5):
        if mine := locks.hold(WATCHING):  # noqa: F841
            break
        time.sleep(pause)
    else:
        return
    while rounds is None or rounds > 0:
        if _outdated() or not any(d["on"] for d in _docs().values()):
            return
        if not locks.held(PATTERNS):  # measuring needs a flat video card
            apply_now()
        rounds = None if rounds is None else rounds - 1
        time.sleep(pause)
