"""Adjusting by hand: the colorimeter looks, and says which color needs more or less. For monitors without a service cable.

Nothing is sent to the monitor. Any CRT will do that has separate controls for its colors, be they knobs, a menu or
trimmers inside.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .autocal import _solve
from .colorimeters import Reading
from .patterns import Pattern

RED, GREEN, BLUE = range(3)
NAMES = ("red", "green", "blue")
PHOSPHORS = ((0.630, 0.340), (0.300, 0.600), (0.155, 0.070))  # about right for nearly every color tube
WHITES = {"6500K, for video, games and PCs": (0.313, 0.329), "9300K, bluer, as many monitors left the factory": (0.283, 0.298),
          "5000K, for print": (0.345, 0.358)}
BRIGHT, DARK = "bright", "dark"
PICTURE = {BRIGHT: Pattern(13, 3, 100, 50), DARK: Pattern(13, 3, 25, 50)}
CLOSE = {BRIGHT: 0.003, DARK: 0.006}  # how far x and y may be off
FAINT = {BRIGHT: 5.0, DARK: 0.3}  # cd/m2: with less there is nothing to go by


@dataclass(frozen=True)
class Kind:
    """What a monitor lets you turn. The color that is missing from a list is the one that the others follow."""
    name: str
    bright: dict[int, str]  # color -> what its control is called
    dark: dict[int, str]
    prepare: tuple[str, ...] = ()
    own: dict[str, str] = field(default_factory=dict)  # how to get the two pictures out of the monitor itself
    danger: str = ""


KINDS = [
    Kind("Red, green and blue, for bright and for dark", {RED: "Red gain", GREEN: "Green gain", BLUE: "Blue gain"},
         {RED: "Red bias", GREEN: "Green bias", BLUE: "Blue bias"},
         ("The controls for bright are called gain, drive or contrast. Those for dark are called bias, cutoff, background or brightness.",)),
    Kind("Red, green and blue, only one set", {RED: "Red", GREEN: "Green", BLUE: "Blue"}, {}),
    Kind("Ikegami HTM-1550R, HTM-2050R", {GREEN: "G GAIN", BLUE: "B GAIN"}, {GREEN: "G BACKGROUND", BLUE: "B BACKGROUND"},
         ("Write down the present values of the file that you are going to change.",
          "Choose FILE 3, which is meant for your own settings.",
          "Red stays as it is. Green and blue are brought in line with it."),
         {BRIGHT: "Switch on the monitor's own test signal and choose the white window. Set CONTRAST to PRESET.",
          DARK: "Stay on the white window. Set CONTRAST to MANUAL and turn it down until the reading is about 5 cd/m\u00b2."}),
    Kind("Sony PVM-2030, PVM-2530", {GREEN: "RV3302 (G)", BLUE: "RV3301 (B)"}, {RED: "Cutoff R", BLUE: "Cutoff B"},
         ("Mark where each trimmer stands before you touch it.",),
         {BRIGHT: "Show an all-white picture. Turn PICTURE all the way up and put BRIGHT in the middle.",
          DARK: "Show the same white picture, or a dark gray one. Turn PICTURE down until the reading is about 5 cd/m\u00b2."},
         "These trimmers are inside, and they are turned while the set is on. There are lethal voltages next to them. Do this only if "
         "you have worked on running CRTs before, with one hand, a plastic screwdriver and nothing metal on you."),
]


@dataclass(frozen=True)
class Turn:
    """What to do with one control."""
    color: int
    control: str
    off: float  # how much too much of this color there is: 0.1 = a tenth too much

    @property
    def text(self) -> str:
        size = "a lot " if abs(self.off) > 0.3 else "" if abs(self.off) > 0.08 else "a little "
        return f"{size}{'less' if self.off > 0 else 'more'} {NAMES[self.color]}"


@dataclass(frozen=True)
class Advice:
    reading: Reading
    good: bool
    turns: list[Turn]  # the most urgent first
    trouble: str = ""

    @property
    def text(self) -> str:
        if self.trouble:
            return self.trouble
        if self.good:
            return "Good"
        t = self.turns[0].text
        return t[0].upper() + t[1:]


def amounts(r: Reading, phosphors=PHOSPHORS) -> list[float]:
    """How much light each color gives."""
    rows = [[x / y for x, y in phosphors], [1.0] * 3, [(1 - x - y) / y for x, y in phosphors]]
    return _solve(rows, [r.X, r.Y, r.Z])


def advise(r: Reading, white: tuple[float, float], controls: dict[int, str], stage: str = BRIGHT, phosphors=PHOSPHORS) -> Advice:
    if r.Y < FAINT[stage]:
        return Advice(r, False, [], "Too dark to judge. " + ("Is the white picture showing, and the colorimeter on it?" if stage == BRIGHT else
                                                             "Turn the contrast or brightness up a bit."))
    have, want = amounts(r, phosphors), amounts(Reading.from_xyY(*white, r.Y), phosphors)
    # One color stays where it is: the one without a control, or else green, which makes most of the light.
    fixed = next((c for c in (RED, GREEN, BLUE) if c not in controls), GREEN)
    base = max(have[fixed], 1e-6) / want[fixed]
    turns = [Turn(c, name, max(have[c], 0.0) / want[c] / base - 1) for c, name in controls.items() if c != fixed]
    turns.sort(key=lambda t: -abs(t.off))
    good = abs(r.x - white[0]) <= CLOSE[stage] and abs(r.y - white[1]) <= CLOSE[stage]
    return Advice(r, good, turns)


class Session:
    """Bright and dark disturb each other, so it goes back and forth until neither needs anything."""

    def __init__(self, kind: Kind, white: tuple[float, float], phosphors=PHOSPHORS):
        self.kind, self.white, self.phosphors = kind, white, phosphors
        self.stages = [BRIGHT, DARK] if kind.dark else [BRIGHT]
        self.stage = BRIGHT
        self.first: dict[str, Reading] = {}  # as it was found
        self.last: dict[str, Reading] = {}
        self.touched = False  # did this stage need anything since it was entered?
        self.quiet = 0  # stages in a row that were good from the start
        self.in_a_row = 0
        self.advice: Advice | None = None

    @property
    def controls(self) -> dict[int, str]:
        return self.kind.bright if self.stage == BRIGHT else self.kind.dark

    def add(self, r: Reading) -> Advice:
        a = self.advice = advise(r, self.white, self.controls, self.stage, self.phosphors)
        if not a.trouble:
            self.first.setdefault(self.stage, r)
            self.last[self.stage] = r
        self.in_a_row = self.in_a_row + 1 if a.good else 0
        self.touched |= not a.good
        return a

    @property
    def settled(self) -> bool:
        """Good, and not just for one lucky reading."""
        return self.in_a_row >= 2

    def go_on(self) -> bool:
        """To the other picture. Returns False when all is done."""
        self.quiet = 0 if self.touched or not self.settled else self.quiet + 1
        settled = self.settled
        if settled and (len(self.stages) == 1 or self.quiet >= 1 and len(self.last) == 2 or self.quiet >= 2):
            return False
        self.stage = self.stages[(self.stages.index(self.stage) + 1) % len(self.stages)]
        self.touched, self.in_a_row, self.advice = False, 0, None
        return True
