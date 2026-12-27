"""White balance recipes. Expand the preset loops once, choose the reference gun on the monitor."""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from importlib.resources import files

from . import EasyDasError
from .autocal import Target
from .patterns import Pattern
from .procedure import ADJUST, Cancelled, Runner, Screen

_SAVES = {"service": "service_save", "colors": "color_save", "user": "user_save"}
_EYE = {"darkest_out_second_visible": "Turn it up until the second bar appears, and stop before the first one does.",
        "darkest_just_visible": "Turn it up until even the first bar can just be seen.",
        "light_at_most": "Keep the light at or below the upper limit."}
_OPTIONS = {
    "set": "", "note": "", "save": "", "do": "", "steady": "picture", "label": "", "reference": "",
    "turn": "picture set white xy x y light power again name", "eye": "picture set see light white",
    "check": "picture set back light", "look": "picture set move back", "expect": "back",
    "copy": "from to", "each": "steps", "only": "steps",
}
_GUNS = {"r": "Red", "g": "Green", "b": "Blue"}
_NAME = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
_TOKEN = re.compile(r"\s*(\{[\w.]+\}|\d+\.?\d*|\.\d+|[a-z]+|.)")


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _number(x):
    return type(x) in (float, int) and math.isfinite(x)


def _names(x):
    _require(isinstance(x, list) and x and all(isinstance(n, str) and n for n in x), f"expected a list of names, got {x!r}")
    return x


def _sub(x, values):
    def lookup(m):
        key = m[1] or m[2]
        _require(key in values, f"undefined ${key}")
        return values[key]

    if isinstance(x, str) and "$" in x:
        if m := _NAME.fullmatch(x):
            return lookup(m)
        return _NAME.sub(lambda m: str(lookup(m)), x)
    if isinstance(x, list):
        return [_sub(v, values) for v in x]
    if isinstance(x, dict):
        result = {}
        for key, value in x.items():
            name = _sub(key, values)
            _require(isinstance(name, str) and name and name not in result, f"invalid or duplicate key {name!r}")
            result[name] = _sub(value, values)
        return result
    return x


def _guns(ref):
    a, b = "rgb".replace(ref, "")
    return {"ref": ref, "other1": a, "other2": b}


def _formula(expr, read, first):
    """During checking, read records a role and returns None. Still parse both sides of every operation."""
    tokens = [m[1] for m in _TOKEN.finditer(expr.strip())] + [""]
    pos = 0

    def take():
        nonlocal pos
        pos += 1
        return tokens[pos - 1]

    def atom():
        start = pos
        t = take()
        if t in ("+", "-"):
            x = atom()
            return x if t == "+" or x is None else -x
        if t == "(":
            x = total()
            _require(take() == ")", "missing )")
            return x
        if t.startswith("{") and t.endswith("}"):
            return read(t[1:-1])
        if t in ("cut", "min", "max", "first"):
            _require(take() == "(", "missing (")
            args = [total()]
            while tokens[pos] == ",":
                take()
                args.append(total())
            _require(take() == ")", "missing )")
            _require(len(args) == 1 or t in ("min", "max"), f"{t} needs one argument")
            if None in args:
                return None
            if t == "first":
                return first.setdefault(tuple(tokens[start:pos]), args[0])
            if t == "cut":
                return int(args[0])
            return min(args) if t == "min" else max(args)
        _require(t and (t[0].isdigit() or t.startswith(".")), f"expected a number or role, got {t!r}")
        return float(t)

    def product():
        x = atom()
        while tokens[pos] in ("*", "/"):
            op, y = take(), atom()
            _require(op != "/" or y != 0, "division by zero")
            x = None if x is None or y is None else x * y if op == "*" else x / y
        return x

    def total():
        x = product()
        while tokens[pos] in ("+", "-"):
            op, y = take(), product()
            x = None if x is None or y is None else x + y if op == "+" else x - y
        return x

    try:
        x = total()
        _require(not tokens[pos], f"unexpected {tokens[pos]!r}")
        return None if x is None else int(x)
    except (ValueError, OverflowError, RecursionError) as e:
        raise EasyDasError(f"bad formula {expr!r}: {e}") from None


def _picture(text):
    base, _, tint = text.partition("+")
    colors = {"red": 0, "green": 1, "blue": 2, "": 3}
    _require(tint in colors and not text.endswith("+"), f"bad picture {text!r}")
    color = colors[tint]
    numbers = {"grid": 0, "steps": 2, "white": 3, "gray30": 9, "black": 10, "small": 11, "half": 14}
    if base in numbers:
        return Pattern(numbers[base], color, box=50 if base == "half" else 25)
    if m := re.fullmatch(r"gray:(\d+)", base):
        signal, size = int(m[1]), 100
    elif m := re.fullmatch(r"window:(\d+)/(\d+)", base):
        signal, size = int(m[1]), int(m[2])
    else:
        raise ValueError(f"bad picture {text!r}")
    _require(0 <= signal <= 100 and 0 < size <= 100, f"bad picture {text!r}")
    return Pattern(13, color, signal, size)


def _target(d, whites):
    xy = d.get("check", d.get("xy"))
    x, y = d.get("x", xy), d.get("y", xy)
    light = d.get("light")
    if "light" in d:
        _require(isinstance(light, list) and len(light) == 2 and all(_number(v) and v > 0 for v in light), "bad light target")
    if any(k in d for k in ("check", "xy", "x", "y")):
        _require("xy" not in d or not ("x" in d or "y" in d), "use xy or separate tolerances")
        _require(all(_number(t) and t > 0 for t in (x, y)), "bad color tolerance")
        _require(d.get("white") in whites, "color target needs a white")
        a, b = whites[d["white"]]
        return Target((a, x), (b, y), tuple(light) if light else None)
    return Target(Y=tuple(light)) if light else None


def _label(role):
    if m := re.fullmatch(r"bias\.([rgb])\.(low|high)", role):
        return _GUNS[m[1]] + (", dark" if m[2] == "low" else ", bright")
    if m := re.fullmatch(r"gain\.([rgb])", role):
        return _GUNS[m[1]] + " gain"
    names = {"screen": "Black level", "light.high": "Light at full brightness", "light.low": "Light at normal brightness",
             "light.dim": "Light at minimum contrast"}
    return names.get(role, role.replace(".", " ").replace("_", " ").capitalize())


def _adjust(d):
    if "look" in d:
        return _names(d.get("move", ["brightness"]))
    if "turn" in d or "eye" in d:
        return _names(d.get("turn", d.get("eye")))
    return []


def _title(kind, d):
    names = {"turn": "white", "eye": "black level", "check": "check white", "look": "gray steps", "steady": "steady light"}
    if kind == "eye" and "name" not in d and d[kind] != ["screen"]:  # "black level" is the one setting for all three guns
        return "darkest green" if d[kind][0].split(".")[1:2] == ["g"] else "darkest glow"
    return d.get("name", names[kind])


def _name(kind, d):
    title = _title(kind, d)
    _require(isinstance(title, str) and title, "bad stage name")
    name = title if title.startswith("sRGB") else title[0].upper() + title[1:]
    return name + (f", {d['white']}" if "white" in d else "")


@dataclass
class Stage:
    index: int
    name: str
    roles: list[str]
    op: int = ADJUST
    adjust_regs: list[int] = field(default_factory=list)


@dataclass
class _Step:
    kind: str
    data: dict
    reference: int | None
    previous: int | None
    stage: Stage | None = None
    skip_to: int | None = None
    settings: set[str] = field(default_factory=set)


class Recipe:
    title = "White balance"

    def __init__(self, variant):
        self.name = variant
        self.steps: list[Stage] = []
        self.code: list[_Step] = []
        self.labels = {}
        self.rest = {}
        self._errors = []
        self._roles = set()
        self._constants = defaultdict(set)
        self._saves = set()
        self._notes = set()
        self._reference = self._turn = None
        self._settings = {}

    @classmethod
    def load(cls, family: str, variant: str) -> Recipe:
        path = files("easydas").joinpath("data", "recipes", f"{family}.json")
        return cls.build(json.loads(path.read_text(encoding="utf8")), variant)

    @classmethod
    def build(cls, doc: dict, variant: str) -> Recipe:
        r = cls(variant)
        try:
            variants = doc.get("variants", {variant: {}})
            _require(variant in variants, f"unknown variant {variant}")
            v = variants[variant]
            for obj, allowed in [(doc, {"family", "variants", "steps", "values", "whites", "rest"}), (v, {"steps", "values", "whites", "rest"})]:
                r._errors.extend(f"unknown key {k}" for k in obj.keys() - allowed)
            values = {**doc.get("values", {}), **v.get("values", {})}
            r.whites = {**doc.get("whites", {}), **v.get("whites", {})}
            for name, pair in r.whites.items():
                if not isinstance(pair, list) or len(pair) != 2 or not all(_number(x) and 0 < x < 1 for x in pair):
                    r._errors.append(f"bad white {name}")
            r.rest = _sub({**doc.get("rest", {}), **v.get("rest", {})}, values)
            _require(not r.rest or r.rest.keys() == {"contrast", "brightness"} and all(type(x) is int for x in r.rest.values()), "bad rest")
            r._expand(v.get("steps", doc.get("steps")), values)
            for s in r.code:
                if "back" in s.data and isinstance(s.data["back"], str) and s.data["back"] not in r.labels:
                    r._errors.append(f"missing label {s.data['back']!r}")
        except (ValueError, TypeError, AttributeError, OverflowError) as e:
            r._errors.append(str(e))
        return r

    def _expand(self, steps, values):
        _require(isinstance(steps, list), "expected a list of steps")
        for raw in steps:
            at = len(self.code)
            try:
                _require(isinstance(raw, dict), "expected a step")
                keys = raw.keys() & _OPTIONS.keys()
                if keys & {"turn", "eye", "check", "look"}:
                    keys.discard("set")
                _require(len(keys) == 1, f"expected one operation in {list(raw)}")
                kind = keys.pop()
                extra = raw.keys() - {kind, *_OPTIONS[kind].split()}
                self._errors.extend(f"step {at + 1}: unknown key {k}" for k in extra)
                # Leave the gun names for the runner. Braces keep a following letter out of the name.
                env = values
                if self._reference is not None:
                    env = {**values, "ref": "${ref}", "other1": "${other1}", "other2": "${other2}"}
                if kind == "each":
                    items = _sub(raw[kind], env)
                    _require(isinstance(items, list) and all(isinstance(x, dict) for x in items), "bad each list")
                    for item in items:
                        self._expand(raw["steps"], {**values, **item})
                elif kind == "only":
                    test = _sub(raw[kind], env)
                    _require(test.keys() == {"value", "is"} and isinstance(test["is"], list), "bad only condition")
                    if self._reference is not None and _NAME.search(str(test)):
                        guard = _Step(kind, test, self._reference, self._turn)
                        self.code.append(guard)
                        saved = self._reference, self._turn, self._settings.copy()
                        self._expand(raw["steps"], values)
                        self._reference, self._turn, self._settings = saved
                        guard.skip_to = len(self.code)
                    elif test["value"] in test["is"]:
                        self._expand(raw["steps"], values)
                else:
                    self._add(kind, _sub(raw, env))
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError, EasyDasError) as e:
                self._errors.append(f"step {at + 1}: {e}")

    def _add(self, kind, d):
        at = len(self.code)
        step = _Step(kind, d, self._reference, self._turn)
        self.code.append(step)
        if kind == "label":
            label = d[kind]
            _require(isinstance(label, str) and label and label not in self.labels, f"bad or duplicate label {label!r}")
            self.labels[label] = at
        elif kind == "reference":
            self._reference = at
        elif kind in ("turn", "eye", "look", "check", "steady"):
            if kind == "turn":
                if d.get("again") and self._turn is None:
                    self._errors.append(f"step {at + 1}: again needs a previous turn")
                self._turn = at
            step.settings = d.keys() & {"white", "picture"}
            self._settings.update({k: d[k] for k in step.settings})
            d.update(self._settings)
            step.stage = Stage(len(self.steps) + 1, _name(kind, d), _adjust(d))
            if kind != "steady":
                self.steps.append(step.stage)
        if step.reference is None:
            self._validate(kind, d)
        else:
            for gun in _GUNS:
                self._validate(kind, _sub(d, _guns(gun)))

    def _validate(self, kind, d):
        arg = d[kind]
        if "back" in d or kind == "expect":
            _require(isinstance(d.get("back"), str) and d["back"], "expected a back label")
        if kind == "note":  # a number to remember, read like a setting: {name}
            _require(isinstance(arg, dict) and arg, "expected a note object")
            self._notes.update(arg)
            for name, value in arg.items():
                _require(re.fullmatch(r"[a-z]+", name), f"bad note name {name!r}")
                _formula(str(value), self._roles.add, {})
        if "set" in d:
            _require(isinstance(d["set"], dict), "expected a set object")
            for role, value in d["set"].items():
                _require(role != "beam", "beam is read only")
                self._roles.add(role)
                if isinstance(value, str):
                    try:
                        _formula(value, self._roles.add, {})
                    except EasyDasError as e:
                        self._errors.append(f"step {len(self.code)}, {role}: {e}")
                else:
                    _require(_number(value) and value == int(value), f"bad value for {role}")
                    self._constants[role].add(int(value))
        if kind == "reference":
            _require(arg.keys() == {"of", "pick"} and arg["pick"] in ("lowest", "highest") and arg["of"].count("{}") == 1,
                     "bad reference")
            self._roles.update(arg["of"].replace("{}", g) for g in _GUNS)
        elif kind == "expect":
            for role, bounds in arg.items():
                self._roles.add(role)
                _require(isinstance(bounds, list) and len(bounds) == 2 and all(x is None or _number(x) for x in bounds)
                         and (None in bounds or bounds[0] <= bounds[1]), f"bad limits for {role}")
        elif kind == "copy":
            self._roles.update(_names(arg))
            _require("beam" not in arg, "beam is read only")
            self._roles.add("preset")
            for k in ("from", "to"):
                _require(type(d.get(k)) is int, f"copy needs a preset number for {k}")
                self._constants["preset"].add(d[k])
        elif kind in ("do", "save"):
            for name in _names([arg] if isinstance(arg, str) else arg):
                if kind == "do":
                    self._roles.add("do." + name)
                else:
                    _require(name in _SAVES, f"unknown save {name}")
                    self._saves.add(name)
        elif kind in ("turn", "eye", "check", "look", "steady"):
            roles = _adjust(d)
            self._roles.update(roles)
            _require("beam" not in roles, "beam is read only")
            if "picture" in d:
                _picture(d["picture"])
            if "white" in d:
                _require(d["white"] in self.whites, f"unknown white {d['white']}")
            if kind in ("look", "steady"):
                _require(arg is True, f"{kind} needs true")
            if kind == "eye":
                _require(d.get("see") in _EYE, "unknown eye instruction")
                _require(d["see"] != "light_at_most" or "light" in d, "light_at_most needs light")
            if "power" in d:
                _require(d["power"] in roles, f"power {d['power']} is not an adjustment")
            _require(type(d.get("again", False)) is bool, "again must be true or false")
            target = _target(d, self.whites)
            if kind == "turn" and target and target.x and target.Y and len(roles) > 1 and any(r.startswith("light.") for r in roles):
                _require("power" in d, "specify which adjustment sets the light with power")

    def roles(self) -> set[str]:
        return self._roles - self._notes

    def adjusted(self) -> set[str]:
        """The settings that the operator turns, whichever gun becomes the reference."""
        return {_sub(role, _guns(g)) for s in self.steps for role in s.roles for g in _GUNS}

    def check(self, md) -> list[str]:
        return self._check(md, getattr(md, "limits", None))

    def _check(self, md, limits):
        bad = list(self._errors)
        for role in sorted(self.roles()):
            try:
                if role == "beam":
                    _require(callable(getattr(md, "beam", None)), "cannot read beam")
                    continue
                handle = md.role(role)
                if limits and role in self._constants:
                    lo, hi = limits(handle)
                    for value in sorted(self._constants[role]):
                        if not lo <= value <= hi:
                            bad.append(f"{role} = {value} is outside {lo}..{hi}")
            except (EasyDasError, KeyError, ValueError) as e:
                bad.append(f"{role}: {e}")
        for name in self._saves:
            try:
                _require(md.chassis.item(_SAVES[name]), "missing command")
            except (EasyDasError, KeyError, ValueError) as e:
                bad.append(f"save {name}: {e}")
        return list(dict.fromkeys(bad))


class RecipeRunner(Runner):
    def run(self, recipe: Recipe) -> None:
        if bad := recipe._check(self.md, getattr(self.md, "limits", None) or self.mon.limits):
            raise EasyDasError(f"{recipe.name} cannot run:\n  " + "\n  ".join(bad))
        self.log(f"=== {recipe.name}: {recipe.title}")
        self.display.show(self.pattern)
        self.recipe, self.first, self.notes, self.rest = recipe, {}, dict.fromkeys(recipe._notes, 0), recipe.rest or None
        stages = {s.stage.index: i for i, s in enumerate(recipe.code) if s.stage and s.kind != "steady"}
        visits, retries, history = Counter(), Counter(), {}
        settings, ref, previous = {}, None, None
        at = 0
        for _ in range(self.MAX_STEPS):
            if at >= len(recipe.code):
                self.log(f"=== {recipe.name} finished")
                return
            s = recipe.code[at]
            d = s.data
            if ref is None and s.reference is not None:  # an operator jumped past the choice
                ref = self._pick(recipe.code[s.reference].data["reference"])
            history[at] = settings, ref, previous, self.first.copy(), self.notes.copy()
            if ref is not None:
                d = _sub(d, ref)
            if "set" in d:
                self._set_roles(d["set"])
            dest = at + 1
            if s.kind == "only":
                if d["value"] not in d["is"]:
                    dest = s.skip_to
            elif s.kind == "note":
                self.notes.update({name: _formula(str(value), self._read, self.first) for name, value in d["note"].items()})
            elif s.kind == "reference":
                ref = self._pick(d["reference"])
            elif s.kind == "copy":
                preset = self.md.role("preset")
                self.mon.write(preset, d["from"])
                values = {role: self._read(role) for role in d["copy"]}
                self.mon.write(preset, d["to"])
                for role, value in values.items():
                    self.mon.write(self.md.role(role), value)
            elif s.kind in ("do", "save"):
                arg = d[s.kind]
                for name in [arg] if isinstance(arg, str) else arg:
                    self.log(f"  {s.kind} {name}")
                    handle = self.md.role("do." + name) if s.kind == "do" else self.md.chassis.item(_SAVES[name])
                    self.mon.command(handle)
            elif s.kind == "expect":
                for role, (lo, hi) in d["expect"].items():
                    value = self._read(role)
                    if (lo is not None and value < lo) or (hi is not None and value > hi):
                        if retries[at] < 3:
                            retries[at] += 1
                            dest = recipe.labels[d["back"]]
                        else:
                            self.log(f"  {role} = {value} is still outside the expected range after three retries. Continuing.")
                        break
            elif s.stage:
                settings = {k: d[k] if k in s.settings else settings.get(k, d.get(k))
                            for k in ("white", "picture") if k in d or k in settings}
                visits[at] += 1
                if self._screen(s, {**d, **settings}, visits[at]) == "READJUST":
                    dest = previous if d.get("again") else recipe.labels[d["back"]]
                if s.kind == "turn":
                    previous = at
                if self.jump:
                    if self.jump not in stages:
                        raise EasyDasError(f"No stage {self.jump}")
                    dest, self.jump = stages[self.jump], 0
                    visits.clear()
            if dest != at + 1 and s.kind != "only":
                # Restore the context at the destination, including choices made inside an only block.
                settings, ref, previous, self.first, self.notes = history.get(
                    dest, ({}, None, recipe.code[dest].previous, self.first, self.notes))
            at = dest
        raise EasyDasError(f"{recipe.name} never ends")

    def _read(self, role):
        if role in self.notes:
            return self.notes[role]
        return self.md.beam(self.mon) if role == "beam" else self.mon.read(self.md.role(role))

    def _pick(self, ref):
        pick = min if ref["pick"] == "lowest" else max
        # Both min and max keep the first tie.
        return _guns(pick("bgr", key=lambda g: self._read(ref["of"].replace("{}", g))))

    def _set_roles(self, changes):
        pending = []
        for role, expr in changes.items():
            h = self.md.role(role)
            if isinstance(expr, str):
                value = _formula(expr, self._read, self.first)
                lo, hi = self.mon.limits(h)
                if not lo <= value <= hi:
                    clipped = max(lo, min(hi, value))
                    self.log(f"  {role} = {value} is outside {lo}..{hi}. Using {clipped}.")
                    value = clipped
            else:
                value = int(expr)
            pending.append((h, value))
        for h, value in pending:
            self.mon.write(h, value)

    def _screen(self, step, d, visits):
        kind, stage = step.kind, step.stage
        if "picture" in d:
            self.show(_picture(d["picture"]))
        stage.name = _name(kind, d)
        roles = stage.roles = _adjust(d)
        stage.adjust_regs = [self.md.role(role) for role in roles]
        if kind != "steady":
            self.progress(stage)
        buttons = ["OK", "CANCEL"]
        if d.get("again") or "back" in d:
            buttons.append("READJUST")
        target = _target(d, self.recipe.whites)
        power = roles.index(d["power"]) if "power" in d else None
        if kind == "turn":
            what = "color" if target and target.x else ""
            if target and target.Y:
                what = "color and light" if what else "light"
            line = f"Adjust the {what} to match the target." if what else "Adjust the picture."
            if d.get("again"):
                line += " Choose Readjust if either step changed."
        elif kind == "eye":
            line = _EYE[d["see"]]
        elif kind == "look":
            line = "Move the control and check that the grays stay the same color."
        elif kind == "check":
            line = "Check that the reading is on target."
        else:
            line = "Wait for the light to settle."
        screen = Screen(stage, stage.name, [line], buttons, stage.adjust_regs, visits=visits, labels=[_label(r) for r in roles],
                        kind=kind, target=target, power=power, white=d.get("white", ""), stage=_title(kind, d))
        self.log(f"[{stage.index}] {stage.name}" + (f"  {target}" if target else ""))
        pressed = self.op.screen(self, screen)
        if pressed == "CANCEL":
            raise Cancelled(f"{self.recipe.name} was cancelled at {stage.name}")
        if pressed not in buttons:
            raise EasyDasError(f"{stage.name} has no {pressed} button")
        return pressed
