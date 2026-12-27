"""Recipe tests with two small banks of controls and a scripted operator."""
from collections import defaultdict

import pytest

from easydas import EasyDasError
from easydas.autocal import Target
from easydas.patterns import Pattern
from easydas.procedure import ADJUST, Cancelled
from easydas.recipe import Recipe, RecipeRunner


class Model:
    class chassis:
        slider_links = {}
        settle_ms = 0

        @staticmethod
        def item(name):
            return {"color_save": 101, "service_save": 102, "user_save": 103}[name]

    def __init__(self):
        self.handles = {}

    def role(self, name):
        if name in ("missing", "gain.g", "do.broken", "beam"):
            raise EasyDasError(f"No handle for {name}")
        return self.handles.setdefault(name, len(self.handles) + 1)

    def beam(self, mon):
        return 48


class Monitor:
    def __init__(self, md):
        self.preset = md.role("preset")
        self.bank = 1
        self.values = defaultdict(int)
        self.writes = []
        self.commands = []

    def read(self, h):
        return self.bank if h == self.preset else self.values[self.bank, h]

    def write(self, h, value):
        self.writes.append((h, value))
        if h == self.preset:
            self.bank = value
        else:
            self.values[self.bank, h] = value

    def command(self, handle):
        self.commands.append(handle)

    def limits(self, h):
        return 0, 100


class Operator:
    def __init__(self):
        self.screens, self.pictures, self.answers = [], [], []

    def show(self, p):
        self.picture = p

    def screen(self, runner, s):
        self.screens.append(s)
        self.pictures.append(runner.pattern)
        answer = self.answers.pop(0) if self.answers else "OK"
        if isinstance(answer, int):
            runner.jump = answer
            return "OK"
        return answer


@pytest.fixture
def run():
    md, op, log = Model(), Operator(), []
    runner = RecipeRunner(md, Monitor(md), op, op, log.append, lambda seconds: None)
    runner.messages = log
    return runner


def recipe(*steps, **options):
    return Recipe.build({"family": "test", "variants": {"one": {}}, "steps": list(steps), **options}, "one")


def test_math(run):
    r = recipe({"set": {"a": 7, "b": 3}},
               {"set": {"a": "{b}", "b": "{a}", "c": "10 + cut(-{a} / 2)", "d": "10 - {a}/2",
                        "e": "min(2 * max({beam}, 5), 99, 98)", "f": "-(-.5 + 2) + (4 + 2) * 3"}})
    assert r.roles() == set("abcdef") | {"beam"}
    run.run(r)
    assert [run._read(k) for k in "abcdef"] == [3, 7, 7, 6, 96, 16]
    assert run.mon.writes[-6:] == [(run.md.role(k), run._read(k)) for k in "abcdef"]


def test_first_is_per_run(run):
    r = recipe({"set": {"b": "first({a})", "a": "{a}+5"}}, {"set": {"c": "first({a}) + 1"}})
    run.run(r)
    assert (run._read("b"), run._read("c")) == (0, 1)
    run.run(r)
    assert (run._read("b"), run._read("c")) == (5, 6)


def test_all_sums_before_writes(run):
    with pytest.raises(EasyDasError, match="division by zero"):
        run.run(recipe({"set": {"a": 12, "b": "1 / {zero}"}}))
    assert not run.mon.writes


def test_clamp_both_ends(run):
    run.run(recipe({"set": {"a": "{beam} - 50", "b": "{beam} * 3"}}))
    assert (run._read("a"), run._read("b")) == (0, 100)
    log = "\n".join(run.messages)
    assert "-2" in log and "144" in log


def test_copy_and_commands(run):
    r = recipe({"set": {"a": 12, "b": 25}}, {"set": {"preset": 3}},
               {"copy": ["a", "b"], "from": 1, "to": 2}, {"save": ["colors", "user"]},
               {"do": ["one", "two"]}, {"save": "service"}, {"do": "three"})
    assert r.roles() == {"a", "b", "preset", "do.one", "do.two", "do.three"}
    run.run(r)
    assert [run._read(k) for k in ("preset", "a", "b")] == [2, 12, 25]
    assert run.mon.commands == [101, 103, run.md.role("do.one"), run.md.role("do.two"), 102, run.md.role("do.three")]


@pytest.mark.parametrize("pick,values,ref,others", [
    ("lowest", [2, 2, 8], "g", "rb"), ("highest", [7, 1, 7], "b", "rg"),
    ("lowest", [4, 4, 4], "b", "rg"), ("highest", [6, 5, 4], "r", "gb"),
])
def test_reference(run, pick, values, ref, others):
    r = recipe({"set": dict(zip("rgb", values))}, {"reference": {"of": "{}", "pick": pick}},
               {"set": {"out.$ref": "{$ref} + 1"}}, {"turn": ["$other1", "$other2"], "light": [8, 1]},
               {"set": {"r": 7, "g": 9, "b": 8}}, {"reference": {"of": "{}", "pick": "highest"}},
               {"turn": ["$ref"], "light": [6, 1]})
    assert r.roles() == set("rgb") | {"out.r", "out.g", "out.b"}
    run.run(r)
    assert run._read("out." + ref) == values["rgb".index(ref)] + 1
    assert [s.roles for s in r.steps] == [list(others), ["g"]]
    assert r.steps[0].adjust_regs == [run.md.role(c) for c in others]


def test_loop_and_variant(run):
    r = recipe({"each": [{"id": 1, "color": "r"}, {"id": 2, "color": "b"}], "steps": [
        {"only": {"value": "$id", "is": [2]}, "steps": [{"set": {"bias.$color.low": "$amount"}}]},
        {"turn": ["bias.${color}.low", "light.high"], "white": "cool", "light": "$light", "picture": "window:80/40+red",
         "name": "dark gray", "power": "light.high", "x": 0.01, "y": 0.02},
    ]}, values={"amount": 3, "color": "g", "light": [8.25, 0.75]}, whites={"cool": [0.21, 0.28]},
        variants={"one": {"values": {"amount": 7}, "whites": {"cool": [0.29, 0.30]}}})
    assert [s.index for s in r.steps] == [1, 2]
    assert all(s.name == "Dark gray, cool" and s.op == ADJUST and s.adjust_regs == [] for s in r.steps)
    progress = []
    run.progress = progress.append
    run.run(r)
    assert progress == r.steps
    assert run.mon.writes == [(run.md.role("bias.b.low"), 7)]
    a, b = run.op.screens
    assert a.step is r.steps[0] and a.buttons == ["OK", "CANCEL"]
    assert a.labels == ["Red, dark", "Light at full brightness"] and b.labels[0] == "Blue, dark"
    assert a.white == "cool" and a.stage == "dark gray" and a.power == 1
    assert a.target == Target((0.29, 0.01), (0.30, 0.02), (8.25, 0.75))
    assert run.op.pictures == [Pattern(13, 0, 80, 40)] * 2


def test_variant_steps(run):
    r = recipe({"bad": True}, variants={"one": {"steps": [{"set": {"a": 5}}]}})
    run.run(r)
    assert run._read("a") == 5


def test_only_after_gun_choice(run):
    r = recipe({"reference": {"of": "{}", "pick": "lowest"}},
               {"each": [{"gun": "r"}, {"gun": "g"}, {"gun": "b"}], "steps": [
                   {"only": {"value": "$ref", "is": ["$gun"]}, "steps": [{"set": {"${ref}out": "{$gun} + 7"}}]}
               ]})
    run.run(r)
    assert run.mon.writes == [(run.md.role("bout"), 7)]


def test_only_keeps_the_last_picture_and_turn_that_ran(run):
    r = recipe({"turn": ["a"], "picture": "white", "white": "A", "xy": 0.01},
               {"reference": {"of": "{}", "pick": "lowest"}},
               {"only": {"value": "$ref", "is": ["b"]}, "steps": [
                   {"turn": ["b"], "picture": "gray30", "white": "B", "xy": 0.01}]},
               {"only": {"value": "$ref", "is": ["g"]}, "steps": [
                   {"turn": ["g"], "picture": "black", "white": "A", "xy": 0.01}]},
               {"turn": ["c"], "again": True, "xy": 0.01}, whites={"A": [0.2, 0.3], "B": [0.3, 0.4]})
    run.op.answers = ["OK", "OK", "READJUST", "OK", "OK"]
    run.run(r)
    assert [s.step.index for s in run.op.screens] == [1, 2, 4, 2, 4]
    assert all(s.white == "B" for s in run.op.screens[1:])
    assert run.op.pictures == [Pattern(3)] + [Pattern(9)] * 4


def test_repeat_and_visits(run):
    run.op.answers = ["OK", "READJUST", "OK", "OK"]
    r = recipe({"turn": ["gain.r"], "picture": "white", "white": "cool", "xy": 0.01},
               {"set": {"n": "{n}+1"}}, {"turn": ["light.dim"], "picture": "gray:25", "again": True, "light": [5, 1]},
               whites={"cool": [0.29, 0.30]})
    run.run(r)
    assert run._read("n") == 2
    assert run.op.pictures == [Pattern(3), Pattern(13, 3, 25, 100)] * 2
    assert [s.visits for s in run.op.screens] == [1, 1, 2, 2]
    a, b = run.op.screens[:2]
    assert "READJUST" not in a.buttons and "READJUST" in b.buttons
    assert b.white == "cool" and b.target == Target(Y=(5, 1))


def test_checks_and_look_go_back(run):
    r = recipe({"eye": ["screen"], "picture": "steps+green", "white": "cool", "see": "light_at_most", "light": [2, 1]},
               {"label": "check"}, {"check": 0.01, "light": [5, 1]}, whites={"cool": [0.2, 0.3]})
    # A check with no back label has only the two ordinary buttons.
    run.run(r)
    assert run.op.screens[-1].buttons == ["OK", "CANCEL"]
    assert run.op.screens[0].target == Target(Y=(2, 1))
    assert run.op.pictures == [Pattern(2, 1)] * 2
    run.op.answers = ["OK", "READJUST", "OK", "READJUST", "OK", "OK"]
    run.run(recipe({"turn": ["gain.r"], "white": "cool", "xy": 0.01}, {"label": "again"},
                   {"check": 0.02, "back": "again"}, {"look": True, "back": "again"}, whites={"cool": [0.2, 0.3]}))
    assert [s.kind for s in run.op.screens[2:]] == ["turn", "check", "check", "look", "check", "look"]
    assert run.op.screens[3].target == Target((0.2, 0.02), (0.3, 0.02))
    assert run.op.screens[-1].adjust == [run.md.role("brightness")]


@pytest.mark.parametrize("bounds,count", [([None, 1], 1), ([1, None], 1), ([3, 5], 3), ([None, 0], 4), ([6, None], 4)])
def test_expect(run, bounds, count):
    r = recipe({"label": "retry"}, {"steady": True}, {"set": {"n": "{n}+1"}}, {"expect": {"n": bounds}, "back": "retry"},
               {"set": {"done": 1}})
    run.run(r)
    assert not r.steps and all(s.kind == "steady" and not s.adjust for s in run.op.screens)
    assert len(run.op.screens) == count and run._read("done") == 1
    assert any("retries" in line for line in run.messages) == (count == 4)


def test_jump_restores_picture_and_white(run):
    run.op.answers = ["OK", "OK", 2, "OK", "OK"]
    run.run(recipe({"turn": ["a"], "picture": "white", "white": "A", "xy": 0.01}, {"check": 0.02},
                   {"turn": ["b"], "white": "B", "picture": "black", "xy": 0.01},
                   whites={"A": [0.2, 0.3], "B": [0.31, 0.32]}))
    assert [s.step.index for s in run.op.screens] == [1, 2, 3, 2, 3]
    assert run.op.screens[3].white == "A" and run.op.screens[3].visits == 1
    assert run.op.pictures[3] == Pattern(3) and not run.jump


def test_cancel_and_bad_button(run):
    for answer, error in [("CANCEL", Cancelled), ("READJUST", EasyDasError)]:
        run.op.answers = [answer]
        with pytest.raises(error):
            run.run(recipe({"eye": ["screen"], "see": "darkest_just_visible"}, {"set": {"a": 1}}))
        assert not run.mon.writes


def test_loop_guard(run):
    run.MAX_STEPS = 5
    run.op.answers = ["READJUST"] * 5
    with pytest.raises(EasyDasError, match="never ends"):
        run.run(recipe({"label": "x"}, {"look": True, "back": "x"}))


def test_check_all_before_writes(run):
    r = recipe({"set": {"a": 7}}, {"bad": True}, {"look": True, "extra": 1, "back": "here"},
               {"turn": ["missing"], "again": True, "picture": "noise"}, {"set": {"b": "{unknown} +"}},
               {"set": {"c": "$absent"}}, {"do": "broken"}, {"set": {"d": 101}})
    assert not any("outside" in e for e in r.check(run.md))
    with pytest.raises(EasyDasError, match="outside"):
        run.run(r)
    run.md.limits = run.mon.limits
    errors = "\n".join(r.check(run.md))
    for key in ("bad", "extra", "missing", "again", "noise", "here", "formula", "$absent", "do.broken", "outside"):
        assert key in errors
    assert not run.mon.writes and not run.mon.commands


@pytest.mark.parametrize("step", [
    {"set": {"x": "{missing}"}}, {"set": {"missing": 1}}, {"do": "broken"}, {"save": "bad"},
    {"set": {"x": "1+"}}, {"set": {"x": "3**2"}}, {"set": {"x": "a()"}}, {"set": {"x": "cut(1, 2)"}},
    {"set": {"x": "1 / (3-3)"}}, {"set": {"x": "min()"}}, {"set": {"x": "(3"}}, {"set": {"x": "1 2"}},
    {"set": {"x": "{"}}, {"set": {"x": False}}, {"set": {"bias.$ref": 2}}, {"turn": ["gain.$foo"]},
    {"turn": ["a"], "again": True}, {"turn": ["a"], "power": "b"}, {"turn": ["a"], "xy": 0.01},
    {"turn": ["a"], "white": "unknown"}, {"turn": ["a"], "light": [10, -1]}, {"turn": ["a"], "picture": "white+pink"},
    {"look": True, "picture": "gray:101"}, {"look": True, "picture": "window:0/0"}, {"look": True, "picture": "window:10"},
    {"eye": ["screen"], "see": "bad"}, {"check": 0.02, "back": "missing"}, {"look": True, "back": "missing"},
    {"copy": ["a"], "from": 1}, {"copy": ["missing"], "from": 1, "to": 2}, {"reference": {"of": "a", "pick": "lowest"}},
    {"reference": {"of": "{}", "pick": "any"}}, {"set": {}, "do": "one"}, {"only": {"value": 1, "is": 1}, "steps": []},
    {"steady": False}, {"expect": {"a": [1, 2]}}, {"each": ["a"], "steps": []}, {"label": 1}, {"look": True, "turn": ["a"]},
    {"set": {"beam": 1}}, {"turn": ["beam"]}, {"copy": ["beam"], "from": 1, "to": 2},
])
def test_bad_recipe(run, step):
    r = recipe({"set": {"x": 3}}, step)
    assert r.check(run.md)
    with pytest.raises(EasyDasError):
        run.run(r)
    assert not run.mon.writes


def test_check_every_possible_gun(run):
    r = recipe({"reference": {"of": "{}", "pick": "lowest"}}, {"turn": ["gain.$ref"], "light": [1, 0.1]})
    assert any("gain.g" in e for e in r.check(run.md))
