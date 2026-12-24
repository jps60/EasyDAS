"""Two soft sounds of our own. The Windows alert sounds like something went wrong."""
from __future__ import annotations

import io
import math
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import wave

from . import clean_env

NOTES = {"your turn": (523.25, 659.25), "finished": (523.25, 659.25, 783.99)}
RATE = 22050


def sound(name: str) -> bytes:
    """A .wav file with the notes, one after another, each fading out."""
    notes, each, tail = NOTES[name], 0.16, 0.5
    n = int(RATE * (each * (len(notes) - 1) + tail))
    data = [0.0] * n
    for i, hz in enumerate(notes):
        start = int(RATE * each * i)
        for k in range(n - start):
            t = k / RATE
            data[start + k] += math.sin(2 * math.pi * hz * t) * min(1, t / 0.01) * math.exp(-t * 9) * 0.16
        # nothing here reaches a sixth of full loudness per note
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(RATE)
        f.writeframes(b"".join(struct.pack("<h", int(32767 * max(-1, min(1, v * min(1, (n - j) / 400))))) for j, v in enumerate(data)))
    return out.getvalue()


def _play_file(data: bytes) -> None:
    player = next((p for p in ("afplay", "pw-play", "paplay", "aplay") if shutil.which(p)), None)
    if not player:
        return
    fd, path = tempfile.mkstemp(".wav")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        subprocess.run([player, path], timeout=10, env=clean_env(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        os.unlink(path)


def play(name: str) -> None:
    def run():
        if sys.platform != "win32":
            return _play_file(sound(name))
        try:
            import winsound

            winsound.PlaySound(sound(name), winsound.SND_MEMORY | winsound.SND_NODEFAULT)
        except (ImportError, RuntimeError):
            pass
    threading.Thread(target=run, daemon=True).start()
