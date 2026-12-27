"""Adjusting by hand, with a pretend monitor that has knobs and somebody who does what the program says."""
import random

import pytest

from easydas import guide
from easydas.colorimeters import Reading
from easydas.guide import BLUE, BRIGHT, DARK, GREEN, RED


class Knobs:
    TUBE = ((0.628, 0.338), 27.0), ((0.302, 0.598), 82.0), ((0.153, 0.068), 11.0)

    def __init__(self, gain=(1.0, 0.86, 0.84), bias=(0.02, 0.0, -0.01), seed=1):
        self.gain, self.bias, self.rng, self.turns = list(gain), list(bias), random.Random(seed), 0

    def look(self, stage) -> Reading:
        level, out = {BRIGHT: 1.0, DARK: 0.25}[stage], [0.0] * 3
        for ((x, y), peak), g, b in zip(self.TUBE, self.gain, self.bias):
            q = Reading.from_xyY(x, y, peak * max(0.0, level * g + b) ** 2.3)
            for i, v in enumerate((q.X, q.Y, q.Z)):
                out[i] += v * self.rng.gauss(1, 0.002)
        return Reading(*out)

    def turn(self, stage, t: guide.Turn):
        self.turns += 1
        size = 0.03 if "a lot" in t.text else 0.004 if "a little" in t.text else 0.012  # nobody turns a knob exactly right
        knob = self.gain if stage == BRIGHT else self.bias
        knob[t.color] += (-1 if t.off > 0 else 1) * size * self.rng.uniform(0.6, 1.4) * (1 if stage == BRIGHT else 0.35)


@pytest.mark.parametrize("kind", guide.KINDS, ids=lambda k: k.name)
@pytest.mark.parametrize("white", guide.WHITES.values())
def test_following_the_advice_gets_there(kind, white):
    m, s = Knobs(), guide.Session(kind, white)
    for _ in range(900):
        a = s.add(m.look(s.stage))
        if s.settled:
            if not s.go_on():
                break
        elif not a.good:
            m.turn(s.stage, a.turns[0])
    else:
        pytest.fail(f"never done: {s.stage} {s.advice}")
    for stage in s.stages:
        r = m.look(stage)
        assert abs(r.x - white[0]) < 0.009 and abs(r.y - white[1]) < 0.009, (stage, str(r))
    fixed = {RED, GREEN, BLUE} - set(kind.bright)
    assert all(m.gain[c] == Knobs().gain[c] for c in fixed)


def test_a_red_tint_on_the_ikegami_means_more_green_and_blue():
    ikegami = next(k for k in guide.KINDS if "Ikegami" in k.name)
    a = guide.advise(Reading.from_xyY(0.330, 0.325, 100), (0.313, 0.329), ikegami.bright)
    assert not a.good and all(t.off < 0 for t in a.turns) and {t.color for t in a.turns} == {GREEN, BLUE}
    assert a.text in ("More blue", "More green", "A little more blue", "A lot more blue")


def test_nothing_to_go_by():
    k = guide.KINDS[0]
    assert "white picture" in guide.advise(Reading(0, 0, 0), (0.313, 0.329), k.bright).text
    assert "Turn the contrast" in guide.advise(Reading.from_xyY(0.3, 0.3, 0.1), (0.313, 0.329), k.dark, DARK).text
    r = Reading.from_xyY(0.64, 0.33, 40)  # a pure red picture: no light at all from the others
    assert all(t.off < -0.9 for t in guide.advise(r, (0.313, 0.329), {GREEN: "G", BLUE: "B"}).turns)


def test_one_good_reading_is_not_enough():
    s = guide.Session(guide.KINDS[1], (0.313, 0.329))
    s.add(Reading.from_xyY(0.313, 0.329, 100))
    assert not s.settled
    s.add(Reading.from_xyY(0.313, 0.329, 100))
    assert s.settled and s.go_on() is False
