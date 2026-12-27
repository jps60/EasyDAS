"""Closes the loop: reads a step's target, measures, and moves registers until it is met."""
from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, replace
from typing import Callable

from . import EasyDasError
from .colorimeters import Reading
from .curve import TONES, Curve, Response
from .patterns import Pattern


class CannotAdjust(EasyDasError):
    """The target was not met. The registers are back at their starting values."""


@dataclass(frozen=True)
class Target:
    """Any of x, y and Y, each as (value, tolerance)."""
    x: tuple[float, float] | None = None
    y: tuple[float, float] | None = None
    Y: tuple[float, float] | None = None

    def errors(self, r: Reading) -> list[float]:
        """Signed errors in units of tolerance."""
        out = []
        if self.x:
            out.append((r.x - self.x[0]) / self.x[1])
        if self.y:
            out.append((r.y - self.y[0]) / self.y[1])
        if self.Y:
            # Logs keep the guns' gamma curve close to a straight line.
            want, tol = self.Y
            out.append(math.log(max(r.Y, want * 1e-3) / want) / math.log1p(tol / want))
        return out

    def met(self, r: Reading) -> bool:
        checks = ((self.x, r.x), (self.y, r.y), (self.Y, r.Y))
        return all(abs(got - t[0]) <= t[1] + 1e-9 for t, got in checks if t)

    def __str__(self) -> str:
        return ", ".join(f"{n}={t[0]:g}+/-{t[1]:g}" for n, t in (("x", self.x), ("y", self.y), ("Y", self.Y)) if t)


_NUM = r"(\d+(?:\.\d+)?|\.\d+)"
_UNIT = r"(cd|nit|f[tT]?-?L)?"
_TARGET = re.compile(rf"(?<![A-Za-z])([xyY])\s*=\s*{_NUM}\s*{_UNIT}(?:/m\^?2)?(?:\s*(?:\+\s*/\s*-|\+-|±)\s*{_NUM})?\s*{_UNIT}")
# Limits, ranges and any other "=" form we do not fully understand.
_UNCLEAR = re.compile(r"(?<![A-Za-z])[xyY]\s*(?:[<>≤≥]|=\s*(?![\d.\s])|=\s*[\d.]+\s*(?:-|~|to\b)\s*[\d.])")


# "Y=130 +0/-3": the older program's way to say from 127 to 130. The unit can come first.
_LOPSIDED = re.compile(rf"(?<![A-Za-z])([xyY]\s*=\s*){_NUM}\s*((?:cd|nit)[^\s+]*)?\s*\+\s*{_NUM}\s*(?:(?:cd|nit)[^\s/]*(?:/m\^?2)?)?\s*/\s*-\s*{_NUM}")


def _centered(m) -> str:
    value, up, down = float(m[2]), float(m[4]), float(m[5])
    return f"{m[1]}{value + (up - down) / 2:g} +/-{(up + down) / 2:g} {m[3] or ''}"


def parse_target(lines: list[str]) -> Target | None:
    """The target in a procedure's own text, such as 'x=0.283 +/-0.005' and 'Y=112 +/-2 cd/m^2'.

    Returns None when there is no target or any doubt about it: then a person has to decide.
    """
    text = "\n".join(lines)
    if _UNCLEAR.search(text):
        return None
    text = _LOPSIDED.sub(_centered, text)
    found: dict[str, tuple[float, float]] = {}
    for key, value, early, tol, late in _TARGET.findall(text):
        v, unit = float(value), early or late
        t = float(tol) if tol else 0.003 if key != "Y" else v * 0.03
        if unit.lower().startswith("f"):  # foot-lamberts
            v, t = v * 3.4263, t * 3.4263
        if v <= 0 or t <= 0 or (key != "Y" and v >= 1):
            return None
        if found.setdefault(key, (v, t)) != (v, t):
            return None
    return Target(**found) if found else None


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Solve a x = b by elimination with pivoting."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[p] = m[p], m[c]
        for r in range(c + 1, n):
            f = m[r][c] / m[c][c]
            for k in range(c, n + 1):
                m[r][k] -= f * m[c][k]
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (m[i][n] - sum(m[i][k] * x[k] for k in range(i + 1, n))) / m[i][i]
    return x


def _cost(e: list[float]) -> float:
    return sum(v * v for v in e)


def adjust(target: Target, limits: list[tuple[int, int]], start: list[int],
           apply: Callable[[int, int], None], measure: Callable[[], Reading],
           log: Callable[[str], None] = lambda s: None, max_readings: int = 60, power: int | None = None) -> Reading:
    """Move the registers until the target is met (damped least squares with measured slopes).

    apply(i, value) writes register i. Values never leave their limits, and no single move exceeds
    15% of a register's range. If the target cannot be met the starting values are restored.

    power is the register that sets the beam current, if there is a brightness target. It gets special care: a tube
    whose current limiter is at work does not get brighter, and turning this up further only strains the monitor.
    It is tried out downwards, raised by a tenth at most, and never again above a value where raising it did nothing.
    """
    n, cur, readings, limits = len(start), list(start), 0, list(limits)
    span = [max(1, hi - lo) for lo, hi in limits]

    def goto(new):
        for i, v in enumerate(new):
            if v != cur[i]:
                apply(i, v)
                cur[i] = v

    def look() -> Reading:
        nonlocal readings
        if readings >= max_readings:
            raise CannotAdjust(f"Target {target} not met after {readings} readings")
        readings += 1
        return measure()

    def clamp(i, v):
        return max(limits[i][0], min(limits[i][1], v))

    def measure_slopes(e):
        """What each register does here. Colorimeter noise can look like an effect of the wrong direction, so take steps that
        are large enough to stand out from it. A gun that is still cut off shows nothing: it is left turned up."""
        base, slopes, i = list(cur), [], 0
        lifted = False
        while i < n:
            step = max(1, round(span[i] * 0.03))
            clear, widest = (0.25, 0.12) if i == power else (1.0, 0.25)
            while True:
                to = clamp(i, base[i] - step if i == power else base[i] + step)
                if (to - base[i]) * 2 < step:  # no room upwards
                    to = clamp(i, base[i] - step)
                goto([to if k == i else base[k] for k in range(n)])
                d = [a - b for a, b in zip(target.errors(look()), e)]
                if _cost(d) >= clear or step >= span[i] * widest:
                    break
                step *= 2
            if i != power and to > base[i] and _cost(d) < clear / 4 and not lifted:
                base[i], lifted = to, True
                e[:] = target.errors(look())
                slopes, i = [], 0
                continue
            slopes.append([v / (to - base[i]) if to != base[i] else 0.0 for v in d])
            i += 1
        goto(base)
        if not any(_cost(s) for s in slopes):
            raise CannotAdjust("The registers have no visible effect on the reading")
        return slopes

    def propose(e, slopes, damping):
        # Work in fractions of each register's range, so that damping treats them alike.
        J = [[v * span[i] for v in slopes[i]] for i in range(n)]
        A = [[sum(a * b for a, b in zip(J[i], J[k])) for k in range(n)] for i in range(n)]
        lift = damping * max(A[i][i] for i in range(n)) + 1e-12
        for i in range(n):
            A[i][i] += lift
        move = _solve(A, [-sum(a * b for a, b in zip(J[i], e)) for i in range(n)])
        biggest = max(abs(v) for v in move)
        shrink = min(1.0, 0.15 / biggest) if biggest else 1.0
        new = [clamp(i, cur[i] + round(move[i] * shrink * span[i])) for i in range(n)]
        if power is not None:
            new[power] = min(new[power], cur[power] + max(4, cur[power] // 10))
        return new

    def neighbour(e, slopes):
        """Rounding can hide the last count: the single-count move the slopes like best, if any."""
        options = [(_cost([a + d * s for a, s in zip(e, slopes[i])]), i, d)
                   for i in range(n) for d in (1, -1) if clamp(i, cur[i] + d) == cur[i] + d]
        c, i, d = min(options, default=(math.inf, 0, 0))
        return [v + d * (k == i) for k, v in enumerate(cur)] if c < _cost(e) else list(cur)

    try:
        r = look()
        # Next to black a gun that is cut off shows no effect at all, and the others drown in the colorimeter's steps. The
        # search would follow that noise. So first bring all up together, until there is something to see.
        enough = 0.35 * (target.Y[0] if target.Y else 2.0)
        while power is None and r.Y < enough:
            new = [clamp(i, cur[i] + max(1, round(span[i] * 0.04))) for i in range(n)]
            if new == cur:
                break
            log(f"      {cur} -> {r} (too dark to go by: all up)")
            goto(new)
            r = look()
        e = target.errors(r)
        slopes, damping, fresh = None, 0.01, False
        while True:
            log(f"      {cur} -> {r}")
            if target.met(r):
                r = look()  # one lucky reading is not enough
                if target.met(r):
                    return r
                e = target.errors(r)
            if slopes is None:
                slopes, fresh = measure_slopes(e), True
            new = propose(e, slopes, damping)
            if new == cur:
                if not fresh:
                    slopes = None
                    continue
                new = neighbour(e, slopes)
                if new == cur:
                    edge = any(cur[k] in limits[k] for k in range(n))
                    raise CannotAdjust(f"Closest result for {target} is {r}"
                                       + (", with a register at the end of its range" if edge else ""))
            old = list(cur)
            goto(new)
            r_new = look()
            e_new = target.errors(r_new)
            if power is not None and (up := new[power] - old[power]) >= 3:
                # Light follows the beam current with a power above 1. What came of it, without the other registers' part?
                per_error = math.log1p(target.Y[1] / target.Y[0])
                others = sum(slopes[i][-1] * (new[i] - old[i]) for i in range(n) if i != power)
                if (e_new[-1] - e[-1] - others) * per_error < 0.3 * up / max(old[power], up):
                    log(f"      {new} -> {r_new} (the monitor limits itself: not going above {old[power]})")
                    limits[power] = limits[power][0], old[power]
                    goto(old)
                    if fresh and new[:power] + new[power + 1:] == old[:power] + old[power + 1:]:
                        raise CannotAdjust(f"Closest result for {target} is {r}, where the monitor limits its brightness")
                    slopes = None
                    continue
            if _cost(e_new) < _cost(e):
                # Correct the slopes with what this move really did (Broyden's update).
                dx = [b - a for a, b in zip(old, new)]
                size = sum(d * d for d in dx)
                for k in range(len(e)):
                    miss = e_new[k] - e[k] - sum(slopes[i][k] * dx[i] for i in range(n))
                    for i in range(n):
                        slopes[i][k] += miss * dx[i] / size
                r, e, damping, fresh = r_new, e_new, max(damping / 3, 1e-4), False
            else:
                log(f"      {new} -> {r_new} (worse, going back)")
                goto(old)
                if not fresh:
                    slopes = None
                elif damping > 10:
                    raise CannotAdjust(f"Closest result for {target} is {r}")
                damping *= 5
    except BaseException:
        goto(start)
        raise


@dataclass
class Check:
    """How a finished color preset really looks."""
    preset: str
    white: Reading
    black: Reading
    target: Target

    @property
    def faults(self) -> list[str]:
        out = []
        for c, want in (("x", self.target.x), ("y", self.target.y)):
            if want and abs(getattr(self.white, c) - want[0]) > 0.008:  # the tolerance of Sony's own final check
                out.append(f"white has {c}={getattr(self.white, c):.3f} instead of {want[0]:.3f}")
                break
        if self.target.Y and self.white.Y < 0.7 * self.target.Y[0]:  # not closer: some are adjusted with a smaller white
            out.append(f"white is dim ({self.white.Y:.0f} cd/m2 instead of {self.target.Y[0]:.0f})")
        if self.black.Y > 0.06:
            out.append(f"black glows ({self.black.Y:.2f} cd/m2)")
        return out

    def __str__(self):
        return f"{self.preset}: white {self.white}, black {self.black.Y:.3f} cd/m2"


# Where black goes. Black itself is of no use for this: a colorimeter reads 0.00 while the eye still sees a glow, and
# a person who looks at a bare black screen keeps going down until the shadows are gone. A dark gray that the
# colorimeter reads well tells it better: how much of white's light does level 38 give? This is what it gave on a real
# P1130 set to the black that its owner preferred in a side-by-side comparison.
DARK, DARK_SHARE = 38, 0.0037
MAIN = "6500K"  # the preset that the curve is made for, and that is left chosen


class AutoOperator:
    """Answers procedure screens with the colorimeter, and passes the rest to a person.

    Handled alone: adjustments and checks whose text states x, y or Y targets, waiting for the
    luminance to settle, and plain OK/CANCEL messages. Everything else (geometry, focus, convergence,
    warming up, menus) goes to `human`.
    """

    FORWARD = ("OK", "NEXT", "CONTINUE")
    MAX_ROUNDS = 5  # of a pair of steps that disturb each other
    DIMMEST = 0.8  # of the brightness asked for: less than that is a fault, not wear

    def __init__(self, colorimeter, human, change_signal=None, settle: float = 0.3,
                 log: Callable[[str], None] = print, sleep=time.sleep):
        self.col, self.human, self._signal = colorimeter, human, change_signal
        self.settle, self.log, self.sleep = settle, log, sleep
        self.results: list[tuple[str, Target, Reading]] = []
        self.goal: Target | None = None  # what is being aimed for, for showing progress
        self.notes: list[str] = []  # what the person should know at the end
        self.lowered: dict[tuple, Target] = {}  # brightness targets this tube cannot reach -> what is used instead
        # Called before the first reading, and again after each step a person did by eye, because
        # the colorimeter is probably not on the screen then.
        self.place: Callable[[], None] | None = None
        self._placed = False
        self.alone = False  # nobody is there to set the black level by eye
        self.start_g2: int | None = None  # a black level that somebody found earlier, to start from
        self._moved = False  # did an adjustment change anything since the last question whether to repeat?
        self._matched = False  # the cable and the picture belong to the same monitor
        self.tone = "sRGB"  # what the curve aims for; empty: no curve
        self._floor: float | None = None
        self.checks: list[Check] = []
        self._g2: tuple[int, int] | None = None  # (step after the one that sets it, register)
        self._rounds = 0  # of doing the colors again after a change of G2
        self._presets: dict[str, tuple[int, Target]] = {}  # "6500K" -> (its number in the monitor, target)
        self._tried = 0  # the most that the brightness register was set to in this step

    def change_signal(self, signal, timing):
        (self._signal or self.human.change_signal)(signal, timing)

    def measure(self) -> Reading:
        if not self._placed:
            if self.place:
                self.place()
            self._placed = True
        self.sleep(self.settle)
        r = self.col.measure()
        if r.Y < 1:  # dim readings are noisy: average three
            rs = [r, self.col.measure(), self.col.measure()]
            r = Reading(*(sum(getattr(q, c) for q in rs) / 3 for c in "XYZ"))
        return r

    def _under_the_limiter(self, target: Target, run, write, i: int, before: list[int], limits, asked,
                           failed: CannotAdjust) -> tuple[Target, Reading]:
        """Second attempt at a step with a brightness target.

        A monitor limits its tube current. Above that limit the drive has no effect, so a search that starts
        there finds nothing to go by. Come from below instead. If the target still cannot be reached, and it is
        the limiter that stops it, use the highest steady brightness below it: an aged tube needs more current for
        the same light. The limit itself is there to protect the monitor and is never changed.
        """
        full, tol = target.Y
        lo, hi = limits[i]
        step = max(1, round((hi - lo) * 0.04))

        def back_off(level: float) -> list[int]:
            start = list(before)
            while True:
                write(i, start[i])
                if start[i] == lo or self.measure().Y < 0.88 * level:  # well clear of the limiter
                    return start
                start[i] = max(lo, start[i] - step)

        self.log("      Trying again from a lower brightness")
        try:
            return target, run(target, back_off(full))
        except CannotAdjust:
            pass

        # Is it the limiter? Then a good deal less drive gives the same light.
        for k, v in enumerate(before):
            write(k, v)
        top = self._tried
        write(i, top)
        self.sleep(5)
        most = min(self.measure().Y for _ in range(4))  # it sags while it is on
        write(i, max(lo, top - step))
        if most >= full - tol:
            raise failed
        if abs(self.measure().Y - most) > 0.03 * most:
            # Or the search stopped right where the limiter sets in. Then a little more drive gives no more light.
            write(i, more := min(hi, round(top * 1.05) + 1))
            if more == top or self.measure().Y > 1.03 * most:
                raise failed
        level = most
        for _ in range(3):
            level *= 0.97
            if level < self.DIMMEST * full:
                raise failed
            goal = replace(target, Y=(round(level, 1), tol))
            self.log(f"      The monitor limits itself to about {most:.0f} cd/m2, short of {full:g}. Aiming for {level:.1f}")
            r = run(goal, back_off(level))
            self.sleep(5)
            later = self.measure()
            if goal.met(later) and abs(later.Y - r.Y) <= 0.01 * r.Y:  # it does not sag any more
                self.lowered[asked] = goal
                self.notes.append(
                    f"{asked[1]}: this tube reaches about {most:.0f} cd/m2 on a full white screen, where {full:g} is asked for. "
                    f"The monitor's own current limiter stops it there, which is normal for an aged tube. It was set to "
                    f"{later.Y:.0f} cd/m2 with the color on target.")
                self.log("      NOTE: " + self.notes[-1])
                return goal, later
            level = min(level, later.Y)
        raise failed

    def _ease(self, write, i: int, value: int, lo: int, target: Target, r: Reading) -> Reading:
        """If the target is met with the current limiter at work, turn the drive down to where it begins to matter."""
        first = value
        while value > lo:
            less = max(lo, value - max(2, value // 20))
            write(i, less)
            dimmer = self.measure()
            if dimmer.Y < 0.985 * r.Y or not target.met(dimmer):
                write(i, value)
                break
            value, r = less, dimmer
        if value != first:
            self.log(f"      the monitor limits itself here: {value} is as bright as {first}, so {value} it is")
            r = self.measure()
        return r

    @staticmethod
    def _brightness_register(s, mon) -> int | None:
        """Which of the registers sets Y? In an imported procedure, only its text says so."""
        m = re.search(r"Adjust Y with (\w+)", " ".join(s.lines))
        want = m[1].lower() if m else ""
        if s.labels:
            m = m or re.search(r"Adjust (\w+) for (?:Y\b|: Y ?=)", " ".join(s.lines))
            return next((i for i, t in enumerate(s.labels) if m and t.lower() == m[1].lower()), None)
        return next((i for i, h in enumerate(s.adjust) if mon.name(h).strip().replace("_", "").lower() == want), None)

    def wait_until_stable(self, limit: int = 60, pause: float = 5.0) -> None:
        """Until three readings in a row, a few seconds apart, agree within half a percent."""
        last: list[float] = []
        for _ in range(limit):
            last = [*last[-2:], self.measure().Y]
            if len(last) == 3 and max(last) - min(last) <= 0.005 * max(last):
                self.log(f"      luminance is stable at {last[-1]:.1f} cd/m2")
                return
            self.sleep(pause)
        raise EasyDasError("The luminance never became stable")

    # -------------------------------------------------------- our own recipes say what they want in so many fields
    def _stage(self, runner, s) -> str:
        again = "READJUST" in s.buttons
        if s.kind == "steady":
            self.wait_until_stable()
            return "OK"
        if s.kind == "look":
            return self._grays(runner, s, again)
        self.goal = s.target
        if s.kind == "eye" or s.target is None:
            self._placed = False
            if s.stage == "black level" and len(s.adjust) == 1 and not runner.md.needs_person:
                return self._black_by_eye(runner, s, "OK")
            if self._g2 and self._g2[0] == s.step.index:  # another one by eye right after it: not again when the colors are redone
                self._g2 = s.step.index + 1, self._g2[1]
            return self.human.screen(runner, s)
        if s.kind == "check":
            r = self.measure()
            ok = s.target.met(r)
            self.log(f"      check {s.target}: {r} {'passes' if ok else 'fails'}")
            return "OK" if ok else "READJUST" if again and s.visits <= 3 else self.human.screen(runner, s)
        return self._turn(runner, s, s.target, s.power, s.white or s.title)

    def _grays(self, runner, s, again: bool) -> str:
        """What a person would do by eye: do the grays have the color of white?"""
        shown, white, off = runner.pattern, self._look(runner, 3), 0.0
        for level in (90, 128, 180, 220):
            r = self._look(runner, exact=(level,) * 3)
            if r.Y > 0.5:
                off = max(off, math.hypot(r.x - white.x, r.y - white.y))
        runner.show(shown)
        self.log(f"      grays differ from white by {off:.3f} at most")
        if off <= 0.02:
            return "OK"
        if again and s.visits <= 2:
            return "READJUST"
        self.notes.append(f"{s.white or s.title}: some grays are tinted compared with white (by {off:.3f} in x and y).")
        return "OK"

    def screen(self, runner, s) -> str:
        if s.kind:
            return self._stage(runner, s)
        text = " ".join([s.title, *s.lines]).lower()
        if set(s.buttons) == {"TEST", "BYPASS", "CANCEL"}:
            self.log("      skipping the test of the old settings")
            return "BYPASS"
        forward = next((b for b in self.FORWARD if b in s.buttons), None)
        if forward is None or s.visits > self.MAX_ROUNDS + 2 or re.search(r"warm.?up", text):
            return self.human.screen(runner, s)
        if not s.adjust:
            if "stabili" in text and "luminance" in text:
                self.wait_until_stable()
                return forward
            if "READJUST" in s.buttons and re.search(r"repeat the last \w+ steps", text):
                again, self._moved = self._moved and s.visits < self.MAX_ROUNDS, False
                self.log("      once more" if again else "      no need to repeat")
                return "READJUST" if again else forward
            plain = not set(s.buttons) - {forward, "CANCEL"} and not s.readbacks
            return forward if plain else self.human.screen(runner, s)
        self.goal = target = parse_target(s.lines)
        if target is None:
            self._placed = False
            if s.title.strip() == "G2":  # in Sony's own files
                return self._black_by_eye(runner, s, forward)
            return self.human.screen(runner, s)
        mon = runner.mon
        if s.title.lower().startswith("confirm"):  # a check, not an adjustment: touch nothing
            r = self.measure()
            ok = target.met(r)
            self.log(f"      check {target}: {r} {'passes' if ok else 'fails'}")
            return forward if ok else "READJUST" if "READJUST" in s.buttons else self.human.screen(runner, s)
        return self._turn(runner, s, target, self._brightness_register(s, mon), re.sub(r".*\((.*)\).*", r"\1", s.title))

    def _black_by_eye(self, runner, s, forward: str) -> str:
        """Usual are sixteen gray bars. The bright ones dazzle just when nearly black ones have to be told apart, so show only dark
        squares. This is a rough setting: _black_level refines it."""
        self._g2, self._rounds = (s.step.index + 1, s.adjust[0]), 0
        if self.alone:
            self._placed = True  # that was checked before anything was changed
            if self.start_g2 is None:
                self._rough_g2(runner, s.adjust[0])
            else:
                lo, hi = runner.mon.limits(s.adjust[0])
                runner.write_adjust(s.adjust[0], max(lo, min(hi, self.start_g2)))
                self.log(f"      black level {self.start_g2}, as given")
            runner.show(replace(runner.pattern, number=10, exact=None))
            return forward
        runner.show(replace(runner.pattern, number=100))
        try:
            return self.human.screen(runner, s)
        finally:
            runner.show(replace(runner.pattern, number=10))

    def _turn(self, runner, s, target: Target, by: int | None, white: str) -> str:
        """Bring the light and the color to the target. by: which of the registers sets the light."""
        mon, forward = runner.mon, next(b for b in self.FORWARD if b in s.buttons)
        if not self._matched:
            self._match_cable(runner)
        before = [mon.read(h) for h in s.adjust]
        asked = str(target), white  # the same target at another color is another matter
        self.goal = target = self.lowered.get(asked, target)
        self.log(f"      target {target}, using " + ", ".join(mon.name(h) for h in s.adjust))
        limits = [mon.limits(h) for h in s.adjust]
        self._tried = before[by] if by is not None else 0

        def write(i, v):
            runner.write_adjust(s.adjust[i], v)
            if i == by:
                self._tried = max(self._tried, v)

        def run(goal: Target, start: list[int]) -> Reading:
            self.goal = goal
            power = by if goal.Y else None
            try:
                return adjust(goal, limits, start, write, self.measure, self.log, power=power)
            except CannotAdjust as e:
                if power is not None:
                    raise
                self.log(f"      {e}. Once more from the start")
                return adjust(goal, limits, start, write, self.measure, self.log)
        try:
            try:
                r = run(target, before)
            except CannotAdjust as e:
                if by is None or not target.Y:
                    raise
                try:
                    target, r = self._under_the_limiter(target, run, write, by, before, limits, asked, e)
                except BaseException:
                    for i, v in enumerate(before):
                        write(i, v)
                    raise
        except CannotAdjust as e:
            self.log(f"      {e}. Handing this step to you.")
            s.trouble = str(e)
            return self.human.screen(runner, s)
        if by is not None and target.Y:
            r = self._ease(write, by, mon.read(s.adjust[by]), limits[by][0], target, r)
        self.log(f"      done: {r}")
        self._moved |= [mon.read(h) for h in s.adjust] != before
        name = s.title or f"step {s.step.index}"
        if "READJUST" in s.buttons:
            # This step and an earlier one disturb each other: go round until neither needs changing.
            if s.visits < self.MAX_ROUNDS and [mon.read(h) for h in s.adjust] != before:
                return "READJUST"
        self.results.append((name, target, r))
        if (s.stage == "white" and s.white and target.x or s.title.startswith("Drive")) and (index := self._find(mon, "COLOR_INDEX")) is not None:
            self._presets[asked[1]] = mon.read(index), target
            if "READJUST" in s.buttons and len(self._presets) == 1:
                self._black_level(runner, r)
        return forward

    ROLES = {"G2": "screen", "COLOR_MODE": "mode", "COLOR_INDEX": "preset", "CONTRAST": "contrast", "BRIGHTNESS": "brightness"}

    @classmethod
    def _find(cls, mon, name: str) -> int | None:
        """The register of this name. In our own tables it is called by its role, and the entry with the real limits comes last."""
        want = (name, cls.ROLES.get(name))
        return max((h for h, r in mon.bus.registers.items() if r.name.strip() in want), default=None)

    def _knobs(self, runner, preset: int) -> dict[int, int] | None:
        """What to set to look at a finished preset. None if this chassis lacks one of them."""
        regs = {n: self._find(runner.mon, n) for n in ("COLOR_MODE", "COLOR_INDEX", "CONTRAST", "BRIGHTNESS")}
        rest = getattr(runner, "rest", None)
        if rest is None and (None in regs.values() or runner.md.chassis.name not in ("CR1", "CRV", "DEMO")) or None in [v for n, v in regs.items() if n != "COLOR_MODE"]:
            return None
        want = {"COLOR_MODE": 0, "COLOR_INDEX": preset, "CONTRAST": (rest or {}).get("contrast", 255), "BRIGHTNESS": (rest or {}).get("brightness", 128)}
        return {h: want[n] for n, h in regs.items() if h is not None}

    def _look(self, runner, number: int = 3, exact: tuple | None = None) -> Reading:
        """Measure a full-screen pattern: 3 white, 10 black, or exactly these 8-bit levels."""
        runner.show(Pattern(number, exact=exact))
        self.sleep(1)
        return self.measure()

    def _match_cable(self, runner) -> None:
        """With two monitors the cable can be in one and the picture on the other. Dim the one with the cable and look."""
        mon, shown = runner.mon, runner.pattern
        regs, old = [h for h in (self._find(mon, "CONTRAST"), self._find(mon, "G2")) if h is not None], runner.md.needs_person
        if old:
            knobs = [runner.md.chassis.item(n) for n in ("contrast", "brightness")]
            regs = [h for h in knobs if mon.read(h) > mon.limits(h)[0]]  # Sony's older scripts have one of them all the way down
            if not regs:
                return  # the next adjustment will tell
        if not regs:
            self._matched = True
            return
        gray = (150,) * 3  # on full white a current limiter could hide the change
        bright = self._look(runner, exact=gray).Y
        if old and bright < 2:  # as good as black: turning it down would prove nothing
            runner.show(shown)
            return
        for h in regs:
            was, (lo, hi) = mon.read(h), mon.limits(h)
            try:
                mon.write(h, max(lo, was - (hi - lo) // 3))
                self.sleep(1.5)
                dim = self._look(runner, exact=gray).Y
            finally:
                mon.write(h, was)
            self.log(f"      is this the monitor on the cable? {mon.name(h).strip()} turned down: {bright:.1f} -> {dim:.1f} cd/m2")
            if dim < 0.93 * bright:
                self._matched = True
                break
        else:
            raise EasyDasError("The monitor on the service cable does not seem to be the one that the colorimeter is on: turning "
                               "its brightness down changed nothing there. Check which monitor the cable goes to, and which one is "
                               "chosen on the Connect page")
        self.sleep(1.5)
        runner.show(shown)
        self.sleep(1)

    def _black_level(self, runner, white: Reading) -> None:
        """Set G2 with the colorimeter, once the first color is right.

        Sony's procedure adjusts the color of dark gray but never looks at how bright it is. That follows from G2,
        which a person has to set by eye before anything else is right. If it is off, change it here and do the
        colors again from there.
        """
        if not self._g2 or self._rounds >= 5:
            return
        mon, (after, reg) = runner.mon, self._g2
        lo = mon.limits(reg)[0]
        start = value = mon.read(reg)
        if self._floor is None:  # what this colorimeter says when there is no light at all
            runner.write_adjust(reg, max(lo, start - 45))
            self.sleep(2)
            self._floor = self._look(runner, 10).Y
            runner.write_adjust(reg, start)
            self.sleep(2)
        gray, black = self._look(runner, exact=(DARK,) * 3).Y, self._look(runner, 10).Y
        want = white.Y * DARK_SHARE
        off = math.log(max(gray, 1e-3) / want)
        self.log(f"      black level: dark gray {gray:.3f} cd/m2 (aiming for {want:.3f}), black {black:.3f}")
        if abs(off) <= 0.2 and black <= self._floor + 0.008 or self._rounds == 4:
            if abs(off) > 0.5:
                self.notes.append(f"The black level could not be set as intended: dark gray gives {gray:.2f} cd/m2 instead of "
                                  f"{want:.2f}.")
            runner.show(Pattern(3))
            return
        self._rounds += 1
        value = self._aim_g2(runner, reg, want, value, gray, 40)
        runner.show(Pattern(3))
        if value == start:
            return
        self.log(f"      black level {start} -> {value}. Doing the colors again with that")
        self.results.clear()
        self.notes.clear()
        self.lowered.clear()
        self._presets.clear()
        runner.jump = after

    def _rough_g2(self, runner, reg: int) -> None:
        """What a person does by eye with the dark squares. Sony's reset leaves G2 so low that all is black."""
        lo, hi = runner.mon.limits(reg)
        value, step, was = runner.mon.read(reg), 8, None
        first = value
        for _ in range(40):
            gray, white = self._look(runner, exact=(DARK,) * 3).Y, self._look(runner, 3).Y
            dark = gray < white * DARK_SHARE or white < 5
            self.log(f"      black level {value}: dark gray {gray:.3f}, white {white:.1f} cd/m2 -> {'up' if dark else 'down'}")
            if was is not None and dark != was:
                step //= 2
                if step < 2:
                    return
            was = dark
            new = max(lo, min(hi, value + (step if dark else -step)))
            if new == value or abs(new - first) > 110:
                break
            value = new
            runner.write_adjust(reg, value)
            self.sleep(1.5)
        raise EasyDasError("The black level could not be found: the picture stays too dark or too bright, whatever it is set to")

    def _aim_g2(self, runner, reg: int, want: float, start: int, gray: float, reach: int) -> int:
        """Move G2 until dark gray gives this much light, or as close as whole steps come. Black must stay black."""
        lo, hi = runner.mon.limits(reg)
        lo, hi = max(lo, start - reach), min(hi, start + reach)

        def off(v: int) -> float:
            return math.log(max(seen[v], 1e-3) / want)
        seen = {start: gray}
        for _ in range(12):
            # The light rises steeply with G2: work with its logarithm, along the line through the nearest two points.
            near = sorted(seen, key=lambda v: abs(off(v)))[:2]
            slope = (off(near[0]) - off(near[1])) / (near[0] - near[1]) if len(near) == 2 else 0.24
            step = -off(near[0]) / min(0.8, max(0.02, slope))
            new = max(lo, min(hi, near[0] + round(max(-8, min(8, step)))))
            if new in seen:
                break
            runner.write_adjust(reg, new)
            self.sleep(1)
            seen[new] = self._look(runner, exact=(DARK,) * 3).Y
            self.log(f"      black level {new} -> dark gray {seen[new]:.3f} cd/m2 (aiming for {want:.3f})")
        value = min(seen, key=lambda v: abs(off(v)))
        runner.write_adjust(reg, value)
        return self._no_glow(runner, reg, value)

    def _no_glow(self, runner, reg: int, value: int) -> int:
        """Down until black reads the same as no light at all."""
        self.sleep(1)
        lo = runner.mon.limits(reg)[0]
        for _ in range(8):
            if value <= lo or self._look(runner, 10).Y <= (self._floor or 0) + 0.008:
                break
            value -= 1
            runner.write_adjust(reg, value)
            self.sleep(1)
            self.log(f"      black can still be measured: G2 down to {value}")
        return value

    def make_curve(self, runner) -> Curve | None:
        """The last step: full contrast, and a curve for the video card that gives the shadows back."""
        mon = runner.mon
        if not self._presets or not self.tone or not self._knobs(runner, 0):
            return None
        self.goal = None
        main = MAIN if MAIN in self._presets else next(iter(self._presets))
        self.log(f"Making the curve for the video card ({main}, {self.tone})")
        for h, v in self._knobs(runner, self._presets[main][0]).items():
            mon.write(h, v)
        self.sleep(3)
        white = self._look(runner, 3)
        if self._g2:  # the last say on black: with the preset, contrast and brightness that stay
            reg, want = self._g2[1], white.Y * DARK_SHARE
            g2, gray = mon.read(reg), self._look(runner, exact=(DARK,) * 3).Y
            self.log(f"      black level {g2}: dark gray {gray:.3f} cd/m2 (aiming for {want:.3f})")
            self._aim_g2(runner, reg, want, g2, gray, 8)
            white = self._look(runner, 3)
        answer = Response(white, [self._look(runner, exact=c) for c in ((255, 0, 0), (0, 255, 0), (0, 0, 255))])
        if not answer.split:
            self.log("      the three colors do not add up to white, so all get the same curve")
        for level in (14, 20, 26, 32, 38, 45, 53, 64, 76, 90, 108, 128, 153, 179, 204, 230):
            r = self._look(runner, exact=(level,) * 3)
            self.log(f"      gray {level} -> {r}")
            answer.add([level / 255] * 3, r)
            if level == 230 and r.Y > 0.94 * white.Y:
                self.notes.append("Light gray is as bright as white. The video card probably sends the limited range that is "
                                  "meant for TVs. Set its output to full range (RGB 0-255), then run this again.")
        white = self._look(runner, 3)  # it settles while it is on
        answer.white = white
        want_at = TONES[self.tone]
        checks: list = []
        for last in (False, True):
            luts = answer.curves(self.tone)
            checks = []
            for level in (5, 10, 16, 24, 38, 64, 102, 153, 204):
                sent = tuple(round(lut[level] * 255) for lut in luts)
                r, want = self._look(runner, exact=sent), white.Y * want_at(level / 255)
                tint = math.hypot(r.x - white.x, r.y - white.y) if r.Y > 0.5 else 0.0
                checks.append((level, want, r.Y, tint))
                self.log(f"      level {level} sent as {sent}: {r.Y:.3f} cd/m2, wanted {want:.3f}, tint {tint:.3f}")
                if not last:
                    answer.add([v / 255 for v in sent], r)
        curve = Curve(luts, self.tone, white.Y, checks)
        for i, c in enumerate(self.checks):
            if c.preset == main:  # as it is now, with the final G2
                self.checks[i] = replace(c, white=white, black=self._look(runner, 10))
                self.log(f"      {self.checks[i]}")
        for f in curve.faults:
            self.log(f"      NOT RIGHT: {f}")
        mon.command(runner.md.chassis.item("user_save"))
        self.sleep(1)
        mon.command(runner.md.chassis.item("service_save"))
        return curve

    def verify(self, runner) -> list[Check]:
        """Measure every preset once more when all is done, the way it was saved."""
        mon = runner.mon
        regs = self._knobs(runner, 0) if self._presets else None
        if not regs:
            return []
        self.goal = None
        self.log("Checking the finished picture")
        before = [mon.read(h) for h in regs]
        try:
            for preset, (index, target) in self._presets.items():
                for h, v in self._knobs(runner, index).items():
                    mon.write(h, v)
                self.sleep(2)
                c = Check(preset, *(self._look(runner, n) for n in (3, 10)), target)
                self.checks.append(c)
                self.log(f"      {c}" + (f"  NOT RIGHT: {'; '.join(c.faults)}" if c.faults else "  good"))
        finally:
            for h, v in zip(regs, before):
                mon.write(h, v)
        return self.checks
