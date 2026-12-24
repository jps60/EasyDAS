"""Every instrument ArgyllCMS supports, through its spotread tool.

That covers the DTP94, i1Display 1/2/Pro, Spyder 1-X, ColorMunki, Huey, K-10 and more. One spotread
process stays open for the whole session.

Options: path (spotread.exe), instrument (list number), display (c = CRT, l = LCD...),
correction (.ccmx or .ccss file), timeout (seconds).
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

from . import Colorimeter, ColorimeterError, Reading, register

RESULT = re.compile(r"Result is XYZ:\s*(-?[\d.]+)[,\s]+(-?[\d.]+)[,\s]+(-?[\d.]+)")
READY = re.compile(r"any other key to take a reading\s*:?", re.I)
CONTINUE = re.compile(r"hit any key to (?:continue|retry)|any key to continue", re.I)
FAILED = re.compile(r"(?:Error|failed due to|misread|communication|not? (?:found|instrument))[^\n]*", re.I)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def find_spotread() -> str | None:
    bundled = Path(__file__).parent.parent / "argyll" / "spotread.exe"
    if bundled.exists():
        return str(bundled)
    if exe := shutil.which("spotread"):
        return exe
    roots = [Path(os.environ[v]) for v in ("APPDATA", "LOCALAPPDATA") if os.environ.get(v)]
    hits = [p for r in roots for p in (r / "DisplayCAL" / "dl").glob("Argyll_V*/bin/spotread.exe")]
    return str(max(hits, key=lambda p: [int(n) for n in re.findall(r"\d+", p.parts[-3])])) if hits else None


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
        return [d for _, d in cls._ports(path)] if path else []

    @staticmethod
    def _ports(path: str) -> list[tuple[int, str]]:
        r = subprocess.run([*command(path), "-?"], capture_output=True, text=True, errors="replace",
                           timeout=60, stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW)
        return parse_ports(r.stdout + r.stderr)

    def open(self) -> None:
        path = self.options.get("path") or find_spotread()
        if not path:
            raise ColorimeterError("ArgyllCMS was not found. Install it, or set the option path=...\\spotread.exe")
        number = self.options.get("instrument")
        if number is None:
            ports = self._ports(path)
            if not ports:
                raise ColorimeterError("No colorimeter found. Is it plugged in, with its ArgyllCMS driver installed?")
            number = ports[0][0]
        args = [*command(path), "-e", "-x", "-c", str(number), "-y", self.options.get("display", "c")]
        if self.options.get("correction"):
            args += ["-X", self.options["correction"]]
        self._p = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, bufsize=0, creationflags=_NO_WINDOW,
                                   env={**os.environ, "ARGYLL_NOT_INTERACTIVE": "1"})
        threading.Thread(target=self._reader, args=(self._p.stdout,), daemon=True).start()
        try:
            self._until_ready()
        except BaseException:
            self.close()
            raise

    def _reader(self, pipe) -> None:
        while chunk := pipe.read(256):
            with self._cv:
                self._buf += chunk.decode("latin-1")
                self._cv.notify_all()
        with self._cv:
            self._eof = True
            self._cv.notify_all()

    def _key(self, k: str) -> None:
        # Argyll wants the character and the line end in a single write.
        try:
            self._p.stdin.write(k.encode() + b"\n")
        except OSError:
            raise ColorimeterError("spotread has stopped") from None

    def _until_ready(self) -> str:
        """Wait for the 'take a reading' prompt, passing calibration requests to the user."""
        seen, deadline = "", time.monotonic() + self.timeout
        while True:
            with self._cv:
                while not (m := READY.search(self._buf)) and not (c := CONTINUE.search(self._buf)):
                    if self._eof:
                        raise ColorimeterError(self._why(seen + self._buf, "spotread stopped"))
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise ColorimeterError(self._why(seen + self._buf, "The colorimeter did not answer in time"))
                    self._cv.wait(left)
                # Handle whichever prompt came first.
                c = CONTINUE.search(self._buf)
                first = min((x for x in (m, c) if x), key=lambda x: x.start())
                text, self._buf = self._buf[: first.end()], self._buf[first.end() :]
            seen += text
            if first is m:
                return seen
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
        why = ""
        for _ in range(3):
            self._key(" ")
            text = self._until_ready()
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
