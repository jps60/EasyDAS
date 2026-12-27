"""Runs WinDAS .prc adjustment procedures.

A procedure is a list of steps: set a pattern, write registers, do sums, jump, or show the operator
a screen. The original waits for a person at each screen; here an Operator answers it.
"""
from __future__ import annotations

import re
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from . import EasyDasError
from .autocal import Target
from .datafiles import ModelData, cstr
from .ecs import Monitor
from .patterns import KINDS, Pattern

BUTTONS = ["NON", "OK", "CANCEL", "READJUST", "FAIL_INFO", "TEST", "BYPASS", "CONTINUE", "VERIFY",
           "MAGENTA", "WHITE", "PIN", "KEY", "TILT", "OTHER", "LCC", "ADJUST", "PREVIOUS", "RED",
           "GREEN", "BLUE", "NEXT", "HIGH", "LOW"]
_WAITS = [*range(10, 101, 10), 150, 200, 250, 300, 350, 400, 450, 500, 600, 700, 800, 900, 1000,
          1500, 2000, 2500, 3000, 3500, 4000, 4500, 5000, 6000, 7000, 8000, 9000, 10000, 15000,
          20000, 25000, 30000]
WAIT_MS = {i + 1: ms for i, ms in enumerate(_WAITS)}

ADJUST, MESSAGE, SERVICE_SAVE, USER_SAVE, COLOR_SAVE, AUDIO_SAVE = 1, 2, 3, 4, 5, 6
READ, WRITE, REG_WRITE, FACTORY, FAIL_INFO, MATH, SKIP, ABL = 7, 8, 9, 10, 11, 12, 13, 14
RSV_SET, RSV_READ, RSV_WRITE, MIN_JMP, MAX_JMP, IRE_SET, MAX_MIN = 15, 16, 17, 18, 19, 20, 21
SG_SET, DCNV_COND, DCNV_RST, DCNV_ADJUST, DCNV_TABLE = 22, 23, 24, 25, 26
ADJUST_MONITOR, PRODUCT_INFO, ADJUST_RESULT, POL_SWEEP, POL_SHOW, END = 27, 28, 29, 30, 31, 40

SCREENS = {ADJUST, MESSAGE, ADJUST_MONITOR, ADJUST_RESULT, DCNV_ADJUST}
UNSUPPORTED = {FACTORY: "factory preset dialog", FAIL_INFO: "failure log dialog",
               PRODUCT_INFO: "serial number entry", POL_SWEEP: "polarity sweep", POL_SHOW: "polarity display"}
SAVES = {SERVICE_SAVE: "service_save", USER_SAVE: "user_save", COLOR_SAVE: "color_save", AUDIO_SAVE: "audio_save"}


class Cancelled(EasyDasError):
    """The operator stopped the procedure."""


class Step:
    def __init__(self, index: int, raw: bytes):
        self.index, self.raw = index, raw
        self.name = cstr(raw[:20])
        self.signal, self.pattern, self.color, self.wait, _, self.op = raw[0x14:0x1A]

    def u16s(self, off: int, n: int, end: int | None = 0xFFFF) -> list[int]:
        v = list(struct.unpack_from(f"<{n}H", self.raw, off))
        return v[: v.index(end)] if end in v else v

    def s16(self, off: int) -> int:
        return struct.unpack_from("<h", self.raw, off)[0]

    def pairs(self) -> list[tuple[int, int]]:
        """(register, V index) for READ and WRITE."""
        return [(r, self.raw[0x4C + i]) for i, r in enumerate(self.u16s(0x1A, 25))]

    @property
    def adjust_regs(self) -> list[int]:
        off = {ADJUST: 0x34, ADJUST_MONITOR: 0x34, ADJUST_RESULT: 0x34, DCNV_ADJUST: 0x1C}.get(self.op)
        out = []
        for v in self.u16s(off, 8, None) if off else []:
            if not 0 < v < 0x8000:
                break
            out.append(v)
        return out

    @property
    def messages(self) -> list[int]:
        return self.u16s(0x36, 5) if self.op == DCNV_ADJUST else self.u16s(0x1A, 8)

    @property
    def buttons(self) -> list[tuple[str, int]]:
        off = 0x2C if self.op == DCNV_ADJUST else 0x2A
        out = []
        for i in range(5):
            b = self.raw[off + i]
            if b == 0:
                break
            out.append((BUTTONS[b] if b < len(BUTTONS) else f"BUTTON{b}", self.raw[off + 5 + i]))
        return out


@dataclass
class Procedure:
    name: str
    title: str
    chassis_file: str
    steps: list[Step]

    @classmethod
    def parse(cls, data: bytes, name: str = "") -> "Procedure":
        if len(data) < 0x100 or len(data) % 0x80:
            raise EasyDasError(f"{name}: not a procedure file")
        (count,) = struct.unpack_from("<h", data, 0x2A)
        steps = [Step(i, data[i * 0x80 : (i + 1) * 0x80]) for i in range(1, len(data) // 0x80)]
        if count != len(steps):
            raise EasyDasError(f"{name}: header says {count} steps, the file has {len(steps)}")
        return cls(name, cstr(data[0x0C:0x2A]), cstr(data[:12]), steps)

    @classmethod
    def load(cls, path: Path) -> "Procedure":
        return cls.parse(path.read_bytes(), path.stem)

    def check(self, md: ModelData) -> list[str]:
        """Everything that would stop a run half way. Looked at before anything is written."""
        bad = []
        if self.chassis_file.lower() != md.model.chs_file.lower():
            bad.append(f"written for chassis {self.chassis_file}, but the monitor is {md.model.chs_file}")
        known = md.bus.registers
        for s in self.steps:
            at = f"step {s.index}"
            if s.op in UNSUPPORTED:
                bad.append(f"{at} needs the {UNSUPPORTED[s.op]}, which is not implemented")
            elif not (1 <= s.op <= 31 or s.op in (END, 0x63)):
                bad.append(f"{at} has unknown code 0x{s.op:02X}")
            if s.op not in (SKIP, END, 0x63) and s.pattern not in KINDS and s.pattern != 255:
                bad.append(f"{at} uses unknown pattern {s.pattern}")
            regs = []
            if s.op in (READ, WRITE, REG_WRITE, RSV_SET):
                regs = s.u16s(0x1A, 25)
            elif s.op in (MIN_JMP, MAX_JMP):
                regs = s.u16s(0x1A, 3)
            regs = regs + s.adjust_regs
            bad += [f"{at} uses register {r:04X}, which this chassis lacks" for r in regs if r not in known]
        return bad


@dataclass
class Screen:
    """What the operator is shown."""
    step: Step
    title: str
    lines: list[str]
    buttons: list[str]
    adjust: list[int]
    readbacks: list[int] = field(default_factory=list)
    visits: int = 1
    trouble: str = ""  # why the program could not do this step itself
    labels: list[str] = field(default_factory=list)  # what the text calls the adjustments, if not by the registers' names
    kind: str = ""
    target: Target | None = None
    power: int | None = None
    white: str = ""
    stage: str = ""


class Operator(Protocol):
    def screen(self, runner: "Runner", s: Screen) -> str:
        """Do what the screen asks and return the label of the button to press."""

    def change_signal(self, signal: int, timing) -> None:
        """Switch the video mode, or raise."""


# ---------------------------------------------------------------- V-variable sums
_TOKEN = re.compile(r"\s*(V\d+|\d+|[-+*/&()])")


def evaluate(expr: str, v: dict[int, int], log: Callable[[str], None] = lambda s: None) -> tuple[int, int]:
    """'V2=(V1*3+20)/7' -> (2, value). Float arithmetic, truncated to 16 bits at the end."""
    m = re.fullmatch(r"\s*V(\d+)\s*=(.+)", expr)
    if not m or not 1 <= int(m[1]) <= 99:
        raise EasyDasError(f"Cannot understand the sum {expr!r}")
    toks, pos, src = [], 0, m[2].rstrip()
    while pos < len(src):
        t = _TOKEN.match(src, pos)
        if not t:
            raise EasyDasError(f"Cannot understand the sum {expr!r}")
        toks.append(t[1])
        pos = t.end()

    def atom() -> float:
        if not toks:
            raise EasyDasError(f"Incomplete sum {expr!r}")
        t = toks.pop(0)
        if t == "(":
            r = total()
            if not toks or toks.pop(0) != ")":
                raise EasyDasError(f"Unbalanced brackets in {expr!r}")
            return r
        if t[0] == "V":
            if int(t[1:]) not in v:
                log(f"{t} was never set, using 0")
            return float(v.get(int(t[1:]), 0))
        if not t.isdigit():
            raise EasyDasError(f"Cannot understand the sum {expr!r}")
        return float(t)

    def product() -> float:
        r = atom()
        while toks and toks[0] in "*/":
            op, b = toks.pop(0), atom()
            if op == "/" and b == 0:
                raise EasyDasError(f"Division by zero in {expr!r}")
            r = r * b if op == "*" else r / b
        return r

    def total() -> float:
        r = product()
        while toks and toks[0] in "+-&":
            op, b = toks.pop(0), product()
            r = r + b if op == "+" else r - b if op == "-" else float(int(r) & int(b))
        return r

    value = total()
    if toks:
        raise EasyDasError(f"Unbalanced brackets in {expr!r}")
    return int(m[1]), (int(value) + 0x8000) % 0x10000 - 0x8000


# ---------------------------------------------------------------- the runner
class Runner:
    MAX_STEPS = 20000

    def __init__(self, md: ModelData, mon: Monitor, display, operator: Operator,
                 log: Callable[[str], None] = print, sleep=time.sleep):
        self.md, self.mon, self.display, self.op = md, mon, display, operator
        self.log, self.sleep = log, sleep
        self.pattern = Pattern()
        self.v: dict[int, int] = {}
        self.reserve_regs: list[int] = []
        self.reserve: list[tuple[int, int]] = []
        self.signal: int | None = None
        self.progress: Callable[[Step], None] = lambda s: None
        self.jump = 0  # an operator can set this to go on at another step, to do a part again
        self._early: dict[int, dict[int, int]] = {}

    def write_adjust(self, reg: int, value: int) -> None:
        """Write a value being adjusted, along with the register the chassis links to it."""
        lo, hi = self.mon.limits(reg)
        if not lo <= value <= hi:
            raise EasyDasError(f"{self.mon.name(reg)} = {value} is outside {lo}..{hi}")
        self.mon.write(reg, value)
        if link := self.md.chassis.slider_links.get(reg):
            self.mon.write(link, value)

    def show(self, p: Pattern) -> None:
        if p != self.pattern:
            self.pattern = p
            self.display.show(p)
            self.sleep(self.md.chassis.settle_ms / 1000)

    def run(self, prc: Procedure) -> None:
        if bad := prc.check(self.md):
            raise EasyDasError(f"{prc.name} cannot run:\n  " + "\n  ".join(bad))
        self.log(f"=== {prc.name}: {prc.title}")
        self.v.clear()
        self.reserve_regs, self.reserve = [], []
        self.display.show(self.pattern)
        self._early = self._corrections(prc)
        cur, visits = 1, {}
        for _ in range(self.MAX_STEPS):
            if cur >= len(prc.steps):  # the last record is the end marker
                self.log(f"=== {prc.name} finished")
                return
            visits[cur] = visits.get(cur, 0) + 1
            self.progress(prc.steps[cur - 1])
            cur = self._step(prc, prc.steps[cur - 1], visits[cur]) or cur + 1
            if self.jump:
                cur, self.jump = self.jump, 0
                visits.clear()
        raise EasyDasError(f"{prc.name} never ends")

    def _corrections(self, prc: Procedure) -> dict[int, dict[int, int]]:
        """{step: extra writes} that put right a flaw in Sony's white balance.

        A monitor corrects its three colors as the tube ages (registers BCF_x_CRCT). The procedure adjusts
        everything with those corrections in place and sets them to neutral at the very end, which undoes the
        adjustment on any monitor that is not new: on a real one, black came out glowing blue. So give them
        their final values before anything is measured, together with the first one that the procedure sets.
        """
        final, first = {}, 0
        for s in prc.steps:
            if s.op != REG_WRITE:
                continue
            for i, reg in enumerate(s.u16s(0x1A, 25)):
                if reg in self.md.bus.registers and re.fullmatch(r"BCF_\w+_CRCT", self.mon.name(reg).strip()):
                    final[reg] = s.s16(0x4C + 2 * i)
                    first = first or s.index
        return {first: final} if first else {}

    def _step(self, prc: Procedure, s: Step, visits: int) -> int:
        """Run one step. Returns the step to jump to, or 0 for the next one."""
        if s.op in (SKIP, 0x63):
            return 0
        if s.signal != 255:
            sig = self.md.model.default_preset if s.signal == 201 else s.signal
            if sig != self.signal:
                self.op.change_signal(sig, self.md.model.timing(sig))
                self.signal = sig
                self.display.show(self.pattern)
        self.show(self.pattern.with_step(s.pattern, s.color))
        if s.wait in WAIT_MS:
            self.sleep(WAIT_MS[s.wait] / 1000)
        if s.op in SCREENS:
            return self._screen(prc, s, visits)

        op, raw, write = s.op, s.raw, self.mon.write
        if op in SAVES:
            self.log(f"  save ({SAVES[op].replace('_', ' ')})")
            self.mon.command(self.md.chassis.item(SAVES[op]))
        elif op == READ:
            for reg, i in s.pairs():
                self._set(i, self.mon.read(reg))
        elif op == WRITE:
            pairs = s.pairs()
            for _, i in pairs:  # all or nothing
                if i not in self.v:
                    raise EasyDasError(f"Step {s.index} writes V{i}, which was never set")
            for reg, i in pairs:
                write(reg, self.v[i])
        elif op == REG_WRITE:
            for i, reg in enumerate(s.u16s(0x1A, 25)):
                write(reg, s.s16(0x4C + 2 * i))
            for reg, value in self._early.get(s.index, {}).items():
                write(reg, value)
        elif op == MATH:
            self._set(*evaluate(cstr(raw[0x1A:0x7E]), self.v, self.log))
        elif op == ABL:
            self._set(raw[0x1A], self.mon.read(self.md.chassis.item("abl")))
        elif op == RSV_SET:
            self.reserve_regs = s.u16s(0x1A, 25)
        elif op == RSV_READ:
            self.reserve = [(r, self.mon.read(r)) for r in self.reserve_regs]
        elif op == RSV_WRITE:
            for r, val in self.reserve:
                write(r, val)
        elif op in (MIN_JMP, MAX_JMP):
            vals = [self.mon.read(r) for r in s.u16s(0x1A, 3)]
            if len(vals) != 3:
                raise EasyDasError(f"Step {s.index} needs three registers to compare")
            if op == MAX_JMP:
                vals = [-x for x in vals]
            best = 0 if vals[0] < vals[1] else 1  # ties go to the second, as in the original
            best = 2 if vals[2] < vals[best] else best
            target = raw[0x20 + best]
            if not 1 <= target < len(prc.steps):
                raise EasyDasError(f"Step {s.index} jumps to step {target}, which does not exist")
            return target
        elif op == IRE_SET:
            ire, box = s.s16(0x1A), s.s16(0x1C)
            if not (0 <= ire <= 100 and 0 <= box <= 100):
                raise EasyDasError(f"Step {s.index} has an invalid pattern level ({ire} IRE, {box}%)")
            self.show(Pattern(13, self.pattern.color, ire, box))
        elif op == MAX_MIN:
            idx = list(raw[0x1C:0x35].split(b"\0", 1)[0])
            pick = {1: max, 2: min}.get(s.s16(0x1A))
            if not pick or not idx:
                raise EasyDasError(f"Step {s.index}: invalid max/min")
            self._set(raw[0x35], pick(self.v.get(i, 0) for i in idx))
        elif op == SG_SET:
            (reg,) = s.u16s(0x1A, 1, None)
            if reg != 0xFFFF:
                write(reg, 1)
        elif op == DCNV_RST:
            for i, base in enumerate(s.u16s(0x1A, 11, 0)):
                n = raw[0x46 + i]
                if (base & 0xFF) + n > 0x100:  # would run on into an unrelated block
                    raise EasyDasError(f"Step {s.index} resets past the end of its register block")
                for k in range(n):
                    write(base + k, s.s16(0x30 + 2 * i))
        return 0

    def _set(self, i: int, value: int) -> None:
        if not 1 <= i <= 100:
            raise EasyDasError(f"V{i} does not exist")
        self.v[i] = value

    def _screen(self, prc: Procedure, s: Step, visits: int) -> int:
        lines = [ln for m in s.messages for ln in self.md.messages.lines(m)]
        if s.op == DCNV_ADJUST:
            lines.insert(0, f"Convergence point: column {s.raw[0x1A]}, row {s.raw[0x1B]}")
        back = s.u16s(0x44, 4) if s.op == ADJUST_MONITOR else s.u16s(0x46, 2) if s.op == ADJUST_RESULT else []
        labels, targets = [b for b, _ in s.buttons], dict(s.buttons)
        if s.op == DCNV_ADJUST:
            if targets.get("PREVIOUS") == 0:
                targets["PREVIOUS"] = max(1, s.index - 1)
            if targets.get("BYPASS") == 0:
                cond = [c for c in prc.steps[: s.index] if c.op == DCNV_COND]
                row = s.raw[0x1B]
                if cond and 1 <= row <= 15:
                    targets["BYPASS"] = cond[-1].raw[0x1C + row - 1]
        scr = Screen(s, s.name, lines, labels, s.adjust_regs, back, visits)
        self.log(f"[{s.index}] {s.name}" + "".join(f"\n      {ln}" for ln in lines))
        pressed = self.op.screen(self, scr)
        if pressed == "CANCEL":
            raise Cancelled(f"{prc.name} was cancelled at step {s.index}")
        if not labels:  # a screen without buttons can only be closed
            raise Cancelled(f"{prc.name} ended at step {s.index}")
        if pressed not in labels:
            raise EasyDasError(f"Step {s.index} has no {pressed} button")
        return targets[pressed]
