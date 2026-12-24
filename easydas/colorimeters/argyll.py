"""Every instrument ArgyllCMS supports, through its spotread tool.

That covers the DTP94, i1Display 1/2/Pro, Spyder 1-X, ColorMunki, Huey, K-10 and more. One spotread
process stays open for the whole session.

Options: path (spotread.exe), instrument (list number), display (c = CRT, l = LCD...),
correction (.ccmx or .ccss file), timeout (seconds), serial (the port of an instrument that is on a serial port, such
as a Klein K-10: see quiet_env).
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from .. import clean_env
from . import Colorimeter, ColorimeterError, Reading, register

RESULT = re.compile(r"Result is XYZ:\s*(-?[\d.]+)[,\s]+(-?[\d.]+)[,\s]+(-?[\d.]+)")
READY = re.compile(r"any other key to take a reading\s*:?", re.I)
CONTINUE = re.compile(r"hit any key to (?:continue|retry)|any key to continue", re.I)
RETRY = re.compile(r"any other key to retry\s*:?", re.I)  # after a misread
FAILED = re.compile(r"(?:Error|failed due to|misread|communication|not? (?:found|instrument))[^\n]*", re.I)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_spotread() -> str | None:
    bundled = Path(__file__).parent.parent / "argyll" / ("spotread.exe" if sys.platform == "win32" else "spotread")
    if bundled.exists():
        return str(bundled)
    if exe := shutil.which("spotread"):
        return exe
    roots = [Path(os.environ[v]) for v in ("APPDATA", "LOCALAPPDATA") if os.environ.get(v)]
    hits = [p for r in roots for p in (r / "DisplayCAL" / "dl").glob("Argyll_V*/bin/spotread.exe")]
    return str(max(hits, key=lambda p: [int(n) for n in re.findall(r"\d+", p.parts[-3])])) if hits else None


def quiet_env(serial: str = "") -> dict[str, str]:
    """Keeps ArgyllCMS off the serial ports. By itself it sends something to every USB serial device to see if that is an
    instrument: to the monitor's service cable, and to whatever else somebody has connected. serial: a port to allow."""
    names = []
    try:
        from serial.tools import list_ports

        names = [p.device for p in list_ports.comports()]
    except (ImportError, OSError):
        pass
    if sys.platform != "win32":
        names += [str(p) for kind in ("ttyUSB*", "ttyACM*", "ttyHS*", "rfcomm*", "ttyS*", "cu.*", "tty.*") for p in Path("/dev").glob(kind)]
    names += ["\\\\.\\" + n for n in names if n.startswith("COM")]
    return {**clean_env(), "ARGYLL_NOT_INTERACTIVE": "1",
            "ARGYLL_EXCLUDE_SERIAL_SCAN": ";".join(sorted({n for n in names if n != serial}))}


def parse_ports(usage: str) -> list[tuple[int, str]]:
    """The instrument list from spotread's usage text. Plain COM ports are not instruments."""
    found = re.findall(r"^\s*(\d+) = '([^\n]*)'\s*$", usage, re.M)
    return [(int(n), d) for n, d in found if not re.fullmatch(r"(COM\d+|/dev/\S+)", d)]


def command(path: str) -> list[str]:
    return [sys.executable, path] if path.endswith(".py") else [path]


@register
class Argyll(Colorimeter):
    id = "argyll"
    label = "ArgyllCMS (DTP94, i1Display, Spyder, ColorMunki, ...)"

    def __init__(self, prompt=input, **options):
        super().__init__(prompt, **options)
        self.timeout = float(options.get("timeout", 120))
        self._p = None
        self._buf = ""
        self._cv = threading.Condition()
        self._eof = False

    @classmethod
    def detect(cls) -> list[str]:
        path = find_spotread()
        try:
            return [d for _, d in cls._ports(path)] if path else []
        except ColorimeterError as e:
            return [f"unknown: {e}"]

    @staticmethod
    def _ports(path: str, serial: str = "") -> list[tuple[int, str]]:
        if sys.platform.startswith("linux") and not serial and not path.endswith(".py") and not any(Path("/dev/bus/usb").glob("*/*")):
            return []  # no USB at all: ArgyllCMS would try every device file there is, and hang on some
        try:
            r = subprocess.run([*command(path), "-?"], capture_output=True, text=True, errors="replace", env=quiet_env(serial),
                               timeout=90, stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as e:
            raise ColorimeterError(f"ArgyllCMS could not list the colorimeters: {e}") from None
        return parse_ports(r.stdout + r.stderr)

    def open(self) -> None:
        try:
            self._connect()
        except ColorimeterError as e:
            if "No colorimeter" in str(e) or "not found" in str(e):
                raise
            time.sleep(3)  # one that was cut off in the middle of a reading needs a moment
            with self._cv:
                self._buf, self._eof = "", False
            try:
                self._connect()
            except ColorimeterError as again:
                raise ColorimeterError(f"The colorimeter does not answer properly ({again}). Unplug it, plug it in again, and "
                                       "close other programs that use it") from None

    def _connect(self) -> None:
        path = self.options.get("path") or find_spotread()
        if not path:
            raise ColorimeterError("ArgyllCMS was not found. Install it, or set the option path=...\\spotread.exe")
        number = self.options.get("instrument")
        if number is None:
            ports = self._ports(path, self.options.get("serial", ""))
            if not ports:
                raise ColorimeterError("No colorimeter found. Is it plugged in" + (
                    ", with its ArgyllCMS driver installed?" if sys.platform == "win32" else
                    "? Linux needs a rule before programs may use it: see docs/linux-and-mac.md" if sys.platform != "darwin" else "?"))
            number = ports[0][0]
        args = [*command(path), "-e", "-x", "-c", str(number), "-y", self.options.get("display", "c")]
        if self.options.get("correction"):
            args += ["-X", self.options["correction"]]
        self._p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, bufsize=0, creationflags=_NO_WINDOW,
                                   env=quiet_env(self.options.get("serial", "")))
        threading.Thread(target=self._reader, args=(self._p,), daemon=True).start()
        try:
            self._until_ready()
        except BaseException:
            self.close()
            raise

    def _reader(self, p) -> None:
        while chunk := p.stdout.read(256):
            with self._cv:
                if p is not self._p:  # an earlier one, which was given up
                    return
                self._buf += chunk.decode("latin-1")
                self._cv.notify_all()
        with self._cv:
            if p is self._p:
                self._eof = True
                self._cv.notify_all()

    def _key(self, k: str) -> None:
        # Argyll wants the character and the line end in a single write.
        try:
            self._p.stdin.write(k.encode() + b"\n")
        except OSError:
            raise ColorimeterError("spotread has stopped") from None

    def _until_ready(self, limit: float | None = None) -> str:
        """Wait for the 'take a reading' prompt, passing calibration requests to the user."""
        seen, deadline, again = "", time.monotonic() + (limit or self.timeout), 0
        while True:
            with self._cv:
                while not (m := READY.search(self._buf)) and not (c := CONTINUE.search(self._buf)) and not RETRY.search(self._buf):
                    if self._eof:
                        raise ColorimeterError(self._why(seen + self._buf, "spotread stopped"))
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise ColorimeterError(self._why(seen + self._buf, "The colorimeter did not answer in time"))
                    self._cv.wait(left)
                # Handle whichever prompt came first.
                c = CONTINUE.search(self._buf)
                first = min((x for x in (m, c, RETRY.search(self._buf)) if x), key=lambda x: x.start())
                text, self._buf = self._buf[: first.end()], self._buf[first.end() :]
            seen += text
            if first is m:
                return seen
            if RETRY.search(text):
                again += 1
                if again > 3:
                    raise ColorimeterError(self._why(seen, "The colorimeter keeps misreading"))
            else:
                self.prompt(text.strip())
            deadline = time.monotonic() + self.timeout
            self._key(" ")

    @staticmethod
    def _why(text: str, default: str) -> str:
        m = FAILED.search(text)
        return m[0].strip() if m else default

    def measure(self) -> Reading:
        if self._p is None:
            raise ColorimeterError("The colorimeter is not open")
        try:
            return self._read()
        except ColorimeterError as e:
            # A run takes twenty minutes, and an instrument can fall silent once: connect to it anew before giving up.
            print(f"The colorimeter failed ({e}). Connecting to it again", file=sys.stderr)
            self.close()
            time.sleep(2)
            with self._cv:
                self._buf, self._eof = "", False
            self.open()
            return self._read()

    def _read(self) -> Reading:
        why = ""
        for _ in range(3):
            self._key(" ")
            text = self._until_ready(min(self.timeout, 60))
            if m := RESULT.search(text):
                # Dark readings can come out slightly negative.
                return Reading(*(max(0.0, float(v)) for v in m.groups()))
            why = self._why(text, "spotread returned no result")
        raise ColorimeterError(f"Measurement failed: {why}")

    def close(self) -> None:
        if self._p is None:
            return
        try:
            self._key("q")
            self._p.wait(5)
        except (ColorimeterError, subprocess.TimeoutExpired):
            self._p.kill()
            self._p.wait()
        self._p.stdin.close()
        self._p = None
