"""Backups of everything a monitor stores, and restoring them.

Two kinds:
  * save_registers: every stored register by name. Can be restored.
  * raw_dump: every readable address of a CR1 chassis. Needs no data files. For safe keeping only.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import EasyDasError, curve
from .datafiles import TOK_A, TOK_B, TOK_DATA, Command, ModelData
from .ecs import CommError, FormatError, Monitor, Rejected, Transport, transact

FOLDER = Path.home() / "EasyDAS" / "backups"


def new_path(kind: str, folder: Path | None = None) -> Path:
    stem, n = time.strftime("%Y%m%d-%H%M%S"), 1
    while (path := (folder or FOLDER) / f"{stem}{'' if n == 1 else f'.{n}'}-{kind}.json").exists():
        n += 1
    return path


def _write(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "x", encoding="utf-8") as f:  # never overwrite an older backup
        json.dump(doc, f, indent=1)


def _entries(md: ModelData):
    """(block, handle, row, flag) for each stored value."""
    for b in md.blocks:
        if b.name[:2].upper() == "SP":  # selector-driven blocks, not used by CR1 as far as known
            raise EasyDasError(f"Backup of special block {b.name} is not implemented for this chassis")
        for row in range(b.rows) if b.rows else [None]:
            for h, flag in zip(b.handles, b.flags):
                if h in md.bus.registers and md.bus.registers[h].group:
                    yield b, h, row, flag


def _cells(mon: Monitor, md: ModelData) -> list[tuple[int, int | None, list[tuple[int, int]], int]]:
    """What has to be transferred to get all of _entries: (first handle, row, [(handle, flag)], post register)."""
    out: dict[tuple, tuple] = {}
    for b, h, row, flag in _entries(md):
        out.setdefault(mon.cell_key(h, row), (h, row, [], b.post_reg))[2].append((h, flag))

    def widest(h, members):
        """Where a row is written byte by byte, a two-byte value can share its first byte with a small one: go by the wide one."""
        r = mon.reg(h)
        if md.bus.commands[r.write_cmd].mode or md.bus.commands[r.read_cmd].mode != 1:
            return h
        return next((m for m, _ in members if md.bus.groups[mon.reg(m).group].is_16bit), h)
    return [(widest(h, members), row, members, post) for h, row, members, post in out.values()]


def _label(mon: Monitor, h: int, row: int | None) -> str:
    return mon.name(h).strip() + ("" if row is None else f" (row {row})")


def save_registers(mon: Monitor, md: ModelData, path: Path, note: str = "",
                   progress: Callable[[int, int], None] = lambda i, n: None) -> list[str]:
    """Returns the registers that could not be read.

    The bytes are kept as they came. Some hold bits that Sony's files have no name for but that matter:
    in the table of picture modes they tell which entries are in use.
    """
    cells, saved, failed = _cells(mon, md), [], []
    if not cells:
        raise EasyDasError("The data files list nothing to back up")
    for i, (h, row, members, _) in enumerate(cells):
        progress(i, len(cells))
        try:
            data = mon.read_cell(h, row)
        except (Rejected, FormatError) as e:
            failed.append(f"{h:04X} {_label(mon, h, row)}: {e}")
            continue
        saved.append({"reg": f"{h:04X}", "row": row, "data": data.hex(),
                      "values": {f"{m:04X} {mon.name(m).strip()}": mon.decode_cell(m, data) for m, _ in members}})
    _write(path, {"format": "windas-registers-2", "model": md.mdl_name, "chassis": md.chassis.name,
                  "by": type(md).__name__, "note": note, "saved": time.strftime("%Y-%m-%d %H:%M:%S"), "curve": curve.active(), "mode": curve.video_mode(),
                  "cells": saved, "missing": failed})
    return failed


def curve_of(path: Path) -> dict | None:
    """The video card's curve that was in use when this backup was made."""
    return json.loads(Path(path).read_text(encoding="utf-8")).get("curve")


def _wanted(mon: Monitor, md: ModelData, path: Path) -> tuple[dict[tuple, bytes], bool]:
    """{cell key: bytes}, and whether the backup holds everything."""
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    if doc.get("format") not in ("windas-registers-1", "windas-registers-2"):
        raise EasyDasError(f"{path} is not a restorable register backup")
    if doc["chassis"] != md.chassis.name:
        raise EasyDasError(f"This backup is from a {doc['chassis']} chassis, not {md.chassis.name}")
    if doc["format"] == "windas-registers-2":
        turn = getattr(md, "from_beta", None) if doc.get("by") != "OwnModel" else None
        if doc.get("by") == "OwnModel" and not hasattr(md, "from_beta"):
            raise EasyDasError(f"{path} was made with EasyDAS's own data. Restore it without --data")
        out = {}
        for c in doc["cells"]:
            h = int(c["reg"], 16)
            h = turn(h) if turn else h
            if h is None or h not in md.bus.registers:
                raise EasyDasError(f"This backup is from an early version of EasyDAS, and this program cannot place its entry {c['reg']}. "
                                   "Import the WinDAS files under Advanced, then restore it")
            out[mon.cell_key(h, c["row"])] = bytes.fromhex(c["data"])
        return out, True
    return {(int(v["reg"], 16), v["row"]): v["value"] for v in doc["values"]}, False


@dataclass
class Restored:
    changed: int  # settings (or groups of settings) that had to be written
    left: list[str]  # what still differs from the backup
    saved: bool
    missing: int = 0  # settings that the backup does not have

    def __str__(self):
        text = f"{self.changed} settings were put back" if self.changed else "Nothing had changed"
        if self.left:
            text += f". {len(self.left)} still differ: {', '.join(self.left[:6])}" + ("..." if len(self.left) > 6 else "")
        if self.missing:
            text += f". {self.missing} could not be read when the backup was made, so nothing is known about them"
        return text


def restore_registers(mon: Monitor, md: ModelData, path: Path, save: bool = False,
                      log: Callable[[str], None] = print, sleep=time.sleep,
                      progress: Callable[[str, int, int], None] = lambda what, i, n: None) -> Restored:
    """Write back what differs, save it if asked to, then compare everything with the backup once more."""
    old, whole = _wanted(mon, md, path)
    if not whole:
        log("This backup is from an older version. It lacks the marks that tell which picture modes are in use")
    cells = [c for c in _cells(mon, md) if any(f not in (-1, -99) for _, f in c[2])
             and md.bus.groups[mon.reg(c[0]).group].writable]
    changed: set = set()
    commit: list[int] = []

    def go(what: str) -> list[str]:
        """One pass: write whatever differs. Returns the names of what did."""
        names = []
        for i, (h, row, members, post) in enumerate(cells):
            progress(what, i, len(cells))
            key = mon.cell_key(h, row)
            have = mon.read_cell(h, row)
            if whole:
                want = old.get(key)
                if want is None or mon.part(h, want) == mon.part(h, have):
                    continue
                differ = [m for m, _ in members if mon.decode_cell(m, want) != mon.decode_cell(m, have)] or [h]
                mon.write_cell(h, want, row)
            else:
                differ = [m for m, f in members if f not in (-1, -99) and old.get((m, row)) is not None
                          and old[m, row] != mon.decode_cell(m, have)]
                for m in differ:
                    mon.write(m, old[m, row], row)
                if not differ:
                    continue
            log(f"  {', '.join(_label(mon, m, row) for m in differ)}: put back")
            names += [_label(mon, m, row) for m in differ]
            changed.add(key)
            if post and post not in commit:
                commit.append(post)
        return names

    def keep():
        service = md.chassis.item("service_save")
        mon.command(service)
        sleep(1)
        for reg in commit:
            if reg != service:
                mon.command(reg)
                sleep(1)

    # A value can depend on another one that is written later, so go round until nothing changes any more.
    for _ in range(3):
        if not go("write"):
            break
    if save:
        # Also if nothing differed: the monitor's permanent memory can differ from what it is using.
        keep()
        if go("check"):
            keep()
    left = _differences(mon, md, cells, old, whole, progress)
    out = Restored(len(changed), left, save, len(json.loads(Path(path).read_text(encoding="utf-8")).get("missing", ())))
    log(str(out) + (". Saved permanently" if save else ". Not saved permanently"))
    return out


def restore_picture_modes(mon: Monitor, md: ModelData, path: Path, log=print, sleep=time.sleep) -> int:
    """Put back the person's saved sizes and positions, which Sony's "All Reset" erases, and nothing else."""
    old, whole = _wanted(mon, md, path)
    modes = [b for b in md.blocks if b.name.strip().upper() in ("UMT", "TDT", "PICTURE MODES", "TIMINGS")]
    ours = {h for b in modes for h in b.handles}
    extra = {"NEXT_U_MODE", "mode_count"}  # how many of them there are
    if not whole or not modes:
        return 0
    count = 0
    for h, row, members, _ in _cells(mon, md):
        if not (any(m in ours for m, _ in members) or any(mon.name(m).strip() in extra for m, _ in members)):
            continue
        want = old.get(mon.cell_key(h, row))
        if want is not None and mon.part(h, mon.read_cell(h, row)) != mon.part(h, want):
            mon.write_cell(h, want, row)
            count += 1
    if count:
        service = md.chassis.item("service_save")
        mon.command(service)
        sleep(1)
        for reg in {b.post_reg for b in modes} - {0, service}:
            mon.command(reg)
            sleep(1)
        log(f"Your saved picture sizes and positions are back ({count} entries)")
    return count


def _differences(mon, md, cells, old, whole, progress) -> list[str]:
    left = []
    for i, (h, row, members, _) in enumerate(cells):
        progress("check", i, len(cells))
        have, want = mon.read_cell(h, row), old.get(mon.cell_key(h, row)) if whole else None
        if whole and want is not None and mon.part(h, want) != mon.part(h, have):
            left += [_label(mon, m, row) for m, _ in members if mon.decode_cell(m, want) != mon.decode_cell(m, have)] or [
                _label(mon, h, row) + " (unnamed bits)"]
        elif not whole:
            left += [_label(mon, m, row) for m, f in members if f not in (-1, -99) and old.get((m, row)) is not None
                     and old[m, row] != mon.decode_cell(m, have)]
    return left


# ---------------------------------------------------------------- raw dump
def _read_cmd(name: str, size: int, page: int, arg: int, n: int) -> Command:
    return Command(0, name, (0xF0, 7, size, page, arg, 1), (0x50, n + 3, TOK_DATA | n), 0)


# From the CR1 command table published in the decompilation notes. Read commands only.
CR1_READS = [
    (_read_cmd("status", 0x02, 0xE1, TOK_A, 2), 16),
    (_read_cmd("monitor_id", 0x02, 0xB1, TOK_A, 2), 8),
    (_read_cmd("table1", 0x01, 0x51, TOK_A, 1), 256),
    (_read_cmd("table2", 0x01, 0x52, TOK_A, 1), 256),
    (_read_cmd("edid", 0x01, 0x53, TOK_A, 1), 128),
    *((_read_cmd(f"reg8_{p}", 0x01, p, TOK_A, 1), 256) for p in range(1, 6)),
    (_read_cmd("reg16_1", 0x02, 0x0A, TOK_A, 2), 128),
    (_read_cmd("factory", 0x13, 0x64, TOK_B, 4), 8),
    (_read_cmd("color", 0x12, 0x63, TOK_B, 13), 8),
    (_read_cmd("umt_free", 0x15, 0x61, TOK_B, 4), 40),
    (_read_cmd("umt", 0x11, 0x62, TOK_B, 12), 40),
    (_read_cmd("tdt_free", 0x15, 0x65, TOK_B, 4), 40),
    (_read_cmd("tdt", 0x14, 0x66, TOK_B, 15), 40),
]


# "Enter service protocol at 9600 baud". The monitor ignores everything else until it gets this.
CR1_HELLO = Command(0, "hello", (0xF1, 8, 1, 0xF0, 1, 1, 2), (0x50, 3), 0)


def probe(t: Transport) -> bytes:
    """Handshake and one status read. Returns its two bytes, or raises if no CR1 monitor answers."""
    transact(t, CR1_HELLO, 2)
    return transact(t, CR1_READS[0][0], 2, 0, 0)


def _dump_one(t: Transport, cmd: Command, i: int) -> str | None:
    for attempt in range(3):
        try:
            return transact(t, cmd, 2, i, i).hex()
        except Rejected:
            return None  # the monitor says there is nothing there
        except (CommError, FormatError):
            if attempt == 2:
                raise


def raw_dump(t: Transport, path: Path, progress: Callable[[str], None] = lambda s: None) -> dict:
    probe(t)
    pages = {}
    for cmd, count in CR1_READS:
        progress(cmd.name)
        pages[cmd.name] = [_dump_one(t, cmd, i) for i in range(count)]
    _write(path, {"format": "windas-raw-cr1-1", "saved": time.strftime("%Y-%m-%d %H:%M:%S"), "pages": pages})
    return pages
