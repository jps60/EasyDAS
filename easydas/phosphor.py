"""The program's one piece of decoration: a corner of a Trinitron's screen, seen from very close.

A Trinitron has unbroken vertical stripes of red, green and blue phosphor behind a grille of wires, and one or two
thin wires across that hold the grille still. The beam lights the stripes line by line.
"""
from __future__ import annotations

import base64
import math
import zlib

from . import wordmark

STRIPES = ((255, 62, 58), (62, 232, 104), (70, 116, 255))


def _noise(x: int, y: int) -> float:
    n = (x * 374761393 + y * 668265263) & 0xFFFFFFFF
    n = ((n ^ n >> 13) * 1274126177) & 0xFFFFFFFF
    return ((n ^ n >> 16) & 0xFFFF) / 0xFFFF


def _name(k: float) -> list[list[tuple[float, float]]]:
    """Per pixel how much of it is a letter, and how bright that is, both 0 to 1. Capitals are 19 pixels high, times k."""
    (sw, sh), data = wordmark.SIZE, zlib.decompress(base64.b85decode("".join(wordmark.DATA)))
    step, plane = 4 / k, sw * sh
    out = []
    for y in range(int(sh / step)):
        ys = range(int(y * step), max(int(y * step) + 1, int((y + 1) * step)))
        row = []
        for x in range(int(sw / step)):
            at = [j * sw + i for j in ys for i in range(int(x * step), max(int(x * step) + 1, int((x + 1) * step)))]
            there = sum(data[p] for p in at)
            row.append((there / (255 * len(at)), sum(data[p] * data[plane + p] for p in at) / (255 * there) if there else 0.0))
        out.append(row)
    return out


def _spread(line: list[float], r: int) -> list[float]:
    total, out = sum(line[:r]), []
    for i in range(len(line)):
        total += (line[i + r] if i + r < len(line) else 0) - (line[i - r - 1] if i > r else 0)
        out.append(total / (2 * r + 1))
    return out


def corner(w: int, h: int, k: float = 1.0, ground=(0, 0, 0), strength: float = 1.0, wire: float | None = 0.6,
           name_at: tuple[int, int] | None = None, metal=(236, 240, 248)) -> bytes:
    """A picture (PPM, which Tk reads as it is) of glowing stripes that die away from the top left, and the name on it."""
    dot = max(1, round(3 * k))  # width of a stripe
    gap = max(1, round(k))
    pitch, line = 3 * (dot + gap), max(3, round(8 * k))
    at = None if wire is None else int(wire * h) // line * line + line // 2 - gap  # through the middle of a line, to be seen
    text, shine = [[0.0] * w for _ in range(h)], [[0.0] * w for _ in range(h)]
    if name_at:
        for y, line_ in enumerate(_name(k)):
            for x, (v, bright) in enumerate(line_):
                if 0 <= x + name_at[0] < w and 0 <= y + name_at[1] < h:
                    text[y + name_at[1]][x + name_at[0]] = v
                    shine[y + name_at[1]][x + name_at[0]] = bright
    r = max(2, round(4 * k))  # the glow is darker around the name, so that it can be read
    shade = list(zip(*[_spread(list(c), r) for c in zip(*[_spread(row, r) for row in text])]))
    fall = max(1, round(1.5 * k))  # the raised letters throw a shadow down and to the right
    rows = []
    for y in range(h):
        row, beam = bytearray(), (y % line) < line - gap
        across = at is not None and at <= y < at + 2 * gap
        for x in range(w):
            n, inside = divmod(x % pitch, dot + gap)
            light = 0.0
            if beam and inside < dot and not across:
                cx, cy = x // pitch, y // line  # one cell of the picture lights as a whole
                px, py = (cx + 0.5) * pitch / w, (cy + 0.5) * line / h
                far = math.hypot(px * 1.0, py * 0.95)
                wave = 0.10 * math.sin(cx * 0.9 + cy * 0.35)
                light = max(0.0, 1.0 - far + wave) ** 1.25 * (0.45 + 0.55 * _noise(cx, cy))
                light = light if light > 0.05 else 0.0
            light *= strength * (1 - 0.85 * min(1.0, 4 * shade[y][x]))
            t = text[y][x]
            if y >= fall and x >= fall:
                light *= 1 - text[y - fall][x - fall]
            for c in range(3):
                v = ground[c] + ((STRIPES[n][c] - ground[c]) * light if inside < dot else 0)
                row.append(min(255, max(0, round(v + (metal[c] * shine[y][x] - v) * t))))
        rows.append(bytes(row))
    return b"P6 %d %d 255\n" % (w, h) + b"".join(rows)
