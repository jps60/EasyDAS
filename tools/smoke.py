"""Tries a packaged program on a machine without a CRT: python tools/smoke.py PROGRAM. Pictures go to dist/shots."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from easydas import displays  # noqa: E402

exe, shots = str(Path(sys.argv[1]).resolve()), Path("dist/shots")
shots.mkdir(parents=True, exist_ok=True)


def run(*args, **kw):
    r = subprocess.run([exe, *args], capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, **kw)
    print(f"$ {' '.join(args)}  -> {r.returncode}\n{r.stdout[:3000]}{r.stderr[:3000]}", flush=True)
    return r


def shoot(name):
    if sys.platform == "darwin":
        subprocess.run(["screencapture", "-x", str(shots / f"{name}.png")])
    else:
        subprocess.run(["import", "-window", "root", str(shots / f"{name}.png")])


assert run("--version").returncode == 0
assert run("info").returncode == 0
assert "GDM-FW900" in run("models").stdout  # its own data is inside
assert "9300K" in run("show", "G1W-1", "--model", "GDM-FW900").stdout
assert run("tool", "status").returncode == 0
talk = "\n".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": m}) for i, m in enumerate(("initialize", "tools/list"))) + "\n"
r = subprocess.run([exe, "mcp"], input=talk, capture_output=True, text=True, timeout=60)
assert len(r.stdout.splitlines()) == 2, r
inside = Path(exe).parent.parent
spot = next(iter(inside.rglob("spotread")), None)
print("spotread in the bundle:", spot)

from easydas.colorimeters import argyll  # noqa: E402

loose = Path("build/argyll/spotread").resolve()  # the same file, not unpacked by the program
for how in ([str(loose), "-D9", "-?"], ["strace", "-f", "-tt", "-e", "trace=openat,read,ioctl,select,poll,nanosleep,clock_nanosleep,close", str(loose), "-?"]):
    if how[0] == "strace" and sys.platform == "darwin":
        continue
    t = time.time()
    try:
        r = subprocess.run(how, capture_output=True, text=True, errors="replace", env=argyll.quiet_env(), stdin=subprocess.DEVNULL, timeout=30)
        text, end = r.stdout + r.stderr, r.returncode
    except subprocess.TimeoutExpired as e:
        text, end = "".join((x or b"").decode("utf8", "replace") for x in (e.stdout, e.stderr)), "STUCK"
    except OSError as e:
        text, end = str(e), "none"
    print(Path(how[0]).name, end, "after", round(time.time() - t, 1), "s", *text.splitlines()[-25:], sep=chr(10), flush=True)

d = displays.list_displays()[0]
print("display", d)
ramp = [[(i / 255) ** 0.8 for i in range(256)]] * 3
print("curve can be set:", displays.set_gamma(d.device, ramp))

# The pattern window, the way the program uses it
p = subprocess.Popen([exe, "--pattern-window", d.device, *map(str, d.rect)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
print("pattern window says:", first := p.stdout.readline().strip())
for number, name in ((103, "examples"), (0, "grid")):
    msg = {"number": number, "color": 3, "ire": 100, "box": 25, "exact": None}
    p.stdin.write(json.dumps(msg) + "\n")
    p.stdin.flush()
    print("  ", name, p.stdout.readline().strip())
    time.sleep(1.5)
    shoot(name)
p.stdin.close()
assert p.wait(15) == 0

w = subprocess.Popen([exe])
time.sleep(12)
shoot("window")
assert w.poll() is None, "the window closed by itself"
w.terminate()
time.sleep(2)
logs = Path.home() / "EasyDAS" / "logs"
for f in sorted(logs.glob("*.txt")) if logs.exists() else ():
    print(f"--- {f.name}\n{f.read_text(errors='replace')[:2500]}")
assert not list(logs.glob("crash-*")), "there is a crash report"
assert first == "ok" or sys.platform.startswith("linux"), first
print("ALL GOOD", flush=True)
os._exit(0)
