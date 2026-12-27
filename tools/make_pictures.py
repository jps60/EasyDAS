"""Makes the pictures of the README: python tools/make_pictures.py LOG

LOG is the log of a finished white balance (~/EasyDAS/logs). The real window is filled with what that run measured, off
screen: nothing is opened, no port, no colorimeter and no monitor. Needs Pillow and Windows.
"""
import base64
import ctypes
import math
import re
import sys
import tempfile
import time
import tkinter as tk
import zlib
from ctypes import wintypes
from pathlib import Path
from types import SimpleNamespace

from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageFont

sys.path.insert(0, str(Path(__file__).parents[1]))
from easydas import autocal, chime, colors, crash, curve, displays, gui, phosphor, session, wordmark  # noqa: E402
from easydas.colorimeters import Reading  # noqa: E402

OUT = Path(__file__).parents[1] / "assets"
SCALE = 1.5


# ---------------------------------------------------------------- the banner
def badge(height: int) -> tuple[Image.Image, Image.Image]:
    """Shape and brightness of the metal name."""
    (w, h), data = wordmark.SIZE, zlib.decompress(base64.b85decode("".join(wordmark.DATA)))
    size = (round(w * height / h), height)
    shape, light = (Image.frombytes("L", (w, h), data[i * w * h : (i + 1) * w * h]) for i in (0, 1))
    soft = Image.new("L", (w, h))  # the band of light ends in a sharp line, which shows at this size
    for y in range(h):
        t = (y - 8) / 76
        if t >= 0.46:
            soft.paste(max(0, round(25 * (1 - (t - 0.46) / 0.4))), (0, y, w, y + 1))
    return shape.resize(size, Image.LANCZOS), ImageChops.add(light, soft).resize(size, Image.LANCZOS)


def banner(w: int, h: int, name: int, lines: tuple[str, ...], size: int) -> Image.Image:
    """A Trinitron's screen from very close, glowing from the right, with the badge in the dark part."""
    dot, gap, line = 6, 2, 18
    pitch = 3 * (dot + gap)
    im = Image.new("RGB", (w, h))
    put = im.load()
    wires = {int(h * 0.80) // line * line + d for d in (-1, 0, 1)}
    for y in range(h):
        cy = y // line
        across = abs((y % line) - (line - 1) / 2) / (line / 2)  # the beam is brightest in the middle of its line
        if y in wires:
            continue
        for x in range(w):
            stripe, inside = divmod(x % pitch, dot + gap)
            if inside >= dot:
                continue
            cx = x // pitch
            px, py = (cx + 0.5) * pitch / w, (cy + 0.5) * line / h
            far = math.hypot((px - 1.02) * 1.35, (py - 0.42) * 0.62)
            light = max(0.0, 1.0 - far + 0.07 * math.sin(cx * 0.55 + cy * 0.4)) ** 1.7
            light *= (0.55 + 0.45 * phosphor._noise(cx, cy)) * (1 - 0.8 * across**2.4)
            put[x, y] = tuple(round(v * min(1.0, light * 1.35)) for v in phosphor.STRIPES[stripe])
    for r, k in ((5, 0.7), (28, 0.75)):  # the glow in the glass
        im = ImageChops.screen(im, ImageEnhance.Brightness(im.filter(ImageFilter.GaussianBlur(r))).enhance(k))
    shape, light = badge(name)
    left, top = round(w * 0.055), round((h - name - size * 1.5 * len(lines)) / 2)
    drop = Image.new("L", (w, h))
    drop.paste(shape, (left + 5, top + 6))
    drop = drop.filter(ImageFilter.GaussianBlur(4))
    im.paste((0, 0, 0), mask=drop)
    metal = Image.merge("RGB", [light.point(lambda v, m=m: round(v * m / 255)) for m in (236, 240, 248)])
    im.paste(metal, (left, top), shape)
    d = ImageDraw.Draw(im)
    for i, text in enumerate(lines):
        d.text((left + 10, top + name + size * (0.35 + 1.4 * i)), text, fill=(176, 178, 186) if not i else (122, 124, 132),
               font=ImageFont.truetype("segoeui.ttf", size))
    return im


# ---------------------------------------------------------------- the window
def picture(root: tk.Tk) -> Image.Image:
    """What Windows has drawn of this window, wherever it is."""
    for _ in range(12):
        root.update()
        time.sleep(0.03)
    u, g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    for f in (u.GetWindowDC, g.CreateCompatibleDC, g.CreateCompatibleBitmap, g.SelectObject):
        f.restype = ctypes.c_void_p
    hwnd, box, seen = wintypes.HWND(u.GetAncestor(root.winfo_id(), 2)), wintypes.RECT(), wintypes.RECT()
    u.GetWindowRect(hwnd, ctypes.byref(box))
    ctypes.WinDLL("dwmapi").DwmGetWindowAttribute(hwnd, 9, ctypes.byref(seen), 16)  # without the invisible frame
    w, h = box.right - box.left, box.bottom - box.top
    dc = ctypes.c_void_p(u.GetWindowDC(hwnd))
    mem = ctypes.c_void_p(g.CreateCompatibleDC(dc))
    bmp = ctypes.c_void_p(g.CreateCompatibleBitmap(dc, w, h))
    g.SelectObject(mem, bmp)
    if not u.PrintWindow(hwnd, mem, 2):
        raise SystemExit("Windows did not draw the window")
    head, data = (ctypes.c_uint32 * 10)(40, w, -h & 0xFFFFFFFF, 1 | 32 << 16), ctypes.create_string_buffer(w * h * 4)
    g.GetDIBits(mem, bmp, 0, h, data, head, 0)
    im = Image.frombuffer("RGB", (w, h), data, "raw", "BGRX", 0, 1)
    return im.crop((seen.left - box.left, seen.top - box.top, seen.right - box.left, seen.bottom - box.top))


def reading(text: str) -> Reading:
    return Reading.from_xyY(*(float(re.search(rf"\b{c}=(-?[\d.]+)", text)[1]) for c in "xyY"))


def result(log: list[str]):
    """The end of the run, from its log."""
    want = {"9300K": (0.283, 0.298, 112), "6500K": (0.313, 0.329, 97), "5000K": (0.346, 0.359, 87)}
    checks, made, done = [], {}, []
    for t in log:
        if m := re.search(r"(\d+K): white (.*), black ([\d.]+) cd/m2  good", t):
            x, y, Y = want[m[1]]
            checks.append(autocal.Check(m[1], reading(m[2]), Reading(0, float(m[3]), 0), autocal.Target((x, 0.005), (y, 0.005), (Y, 2))))
        if m := re.search(r"level (\d+) sent as .*: ([\d.]+) cd/m2, wanted ([\d.]+), tint ([\d.]+)", t):
            made[int(m[1])] = (int(m[1]), float(m[3]), float(m[2]), float(m[4]))
        if m := re.match(r"\S+   (\S.*): wanted (.*), got (x=.*)", t):
            t_ = {c: (float(v), float(tol)) for c, v, tol in re.findall(r"([xyY])=([\d.]+)\+/-([\d.]+)", m[2])}
            done.append((m[1], autocal.Target(**t_), reading(m[3])))
    white = [reading(t) for t in log if "white x=" in t][-1].Y
    return session.Result(Path(r"C:\Users\You\EasyDAS\backups\20261224-051612-CR1.json"), done, [], checks,
                          curve.Curve([], "sRGB", white, list(made.values())))


def screenshots(log: list[str], home: Path) -> None:
    crt = displays.Display(r"\\.\DISPLAY1", (0, 0, 1440, 1080), 85, False, displays.Edid("HWP12D3", "", "", 45, 2002, True, (40, 30)))
    lcd = displays.Display(r"\\.\DISPLAY2", (0, 0, 2560, 1440), 60, True, None)
    gui.SETTINGS, gui.backup.FOLDER = home / "settings.json", home / "backups"
    colors.NOTE, curve.FOLDER, crash._folder = home / "note.json", home / "curves", home
    curve.use = curve.refresh = chime.play = curve.start_watching = curve.autostart = curve.load = lambda *a: None
    curve.active = lambda: {"on": True, "at_login": True}
    session.unfinished = lambda *a: None
    session.list_ports = lambda: [("COM5", "Arduino Mega 2560")]
    displays.list_displays = lambda: [crt, lcd]
    colors.check = lambda d: [colors.Finding("good", "Night light", "Off")]
    gui.SerialTransport = gui.PatternWindow = None  # must not be needed

    displays.dpi_aware()
    root = tk.Tk()
    root.attributes("-alpha", 0.0)  # never seen
    root.tk.call("tk", "scaling", SCALE * 96 / 72)
    gui.App._place_window = lambda self: None
    app = gui.App(root, SimpleNamespace(data=None, model=None))
    stages = gui.stages_of(app.md.load_procedure(app.md.variant), app.md)

    def shot(name, height, details=()):
        root.geometry(f"{app.px(1060)}x{app.px(height)}+0+0")
        app.logbox.configure(state="normal")
        app.logbox.delete("1.0", "end")
        app.logbox.insert("end", "\n".join(details))
        app.logbox.configure(state="disabled")
        app.render()
        root.update()
        app.logbox.see("end")
        picture(root).save(OUT / f"{name}.png", optimize=True)

    answers = next(t for t in log if "The monitor answers on" in t)
    app.cable, app.meter = ("good", "The monitor answers on COM5"), ("good", "x=0.313 y=0.329, 96.8 cd/m²")
    app.warm_since, app.looked = time.time() - 2.2 * 3600, True
    app.page = "connect"
    shot("connect", 740, [answers])

    app.busy, app.page = "calibrate", "calibrate"
    app.run_state = dict(title="White balance", stage=1, phase="run", stages=stages, doing="Black level", since=time.time() - 65)
    app.asking = ("action", SimpleNamespace(title="Black level", stage="black level", kind="eye", labels=[], lines=[], trouble=""), [], {})
    app.g2_seen = app.asking[1]
    app.g2_help = True
    shot("black-level", 760)

    i = next(i for i, t in enumerate(log) if "[187, 173, 255] -> " in t)
    app.asking, tail = None, [t for t in log[:i + 1] if re.match(r"\d\d:\d\d:\d\d", t)]
    app.run_state.update(stage=3, doing="White, 6500K", since=time.time() - 640, reading=reading(log[i]),
                         goal=autocal.Target((0.313, 0.005), (0.329, 0.005), (97, 2)))
    shot("running", 560, tail)

    app.busy, app.page, app.ended, app.result = "", "finish", "done", result(log)
    shot("finished", 720, [t for t in log if re.match(r"\d\d:\d\d:\d\d", t) and " wanted " not in t][:-1]
         + ["Finished."])
    app.closing = True
    root.destroy()


if __name__ == "__main__":
    banner(1600, 400, 150, ("Service calibration for Sony CRTs,", "done by a colorimeter."), 34).save(OUT / "banner.png", optimize=True)
    banner(1280, 640, 170, ("Service calibration for Sony CRTs,", "done by a colorimeter."), 36).save(OUT / "social.png", optimize=True)
    if len(sys.argv) > 1:
        with tempfile.TemporaryDirectory() as folder:
            screenshots(Path(sys.argv[1]).read_text(encoding="utf-8").splitlines(), Path(folder))
