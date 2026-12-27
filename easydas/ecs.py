"""The ECS / ECS2 serial protocol and the register layer on top of it.

Differences from the original, all on purpose (see "S1" in the decompilation's review_safety.md):
  * nothing is cached or deferred: every write is on the wire when write() returns;
  * a block or masked write is abandoned if its read-back fails. The original sends whatever was
    left in its buffer and reports success;
  * writes are refused until allow_writes is set, and out-of-range values are refused.
"""
from __future__ import annotations

import sys
import time
from typing import Callable, Protocol

from . import EasyDasError
from .datafiles import TOK_A, TOK_B, TOK_DATA, BusFile, Command, Register


class CommError(EasyDasError):
    """No reply, or a short one."""


class FormatError(EasyDasError):
    """The reply did not match the template or its checksum."""


class Rejected(EasyDasError):
    def __init__(self, code: int):
        super().__init__(f"The monitor rejected the command (code 0x{code:02X})")
        self.code = code


class Transport(Protocol):
    timeout: float

    def send(self, data: bytes) -> None: ...
    def read(self, n: int) -> bytes: ...
    def close(self) -> None: ...


class SerialTransport:
    def __init__(self, port: str, timeout: float = 3.0):
        import serial

        try:
            self._s = serial.Serial(None, 9600, bytesize=8, parity="N", stopbits=1,
                                    timeout=timeout, write_timeout=3)
            self._s.dtr = self._s.rts = False  # raising these restarts ESP32 and Arduino boards
            self._s.port = port
            self._s.open()
        except (serial.SerialException, OSError) as e:
            hint = (". Your user may not use serial ports yet: run  sudo usermod -aG dialout $USER  (on Arch: uucp), then log out and in"
                    if sys.platform.startswith("linux") and "ermission" in str(e) else "")
            raise CommError(f"Cannot open {port}: {e}{hint}") from e
        self._errors = (serial.SerialException, OSError)

    @property
    def timeout(self) -> float:
        return self._s.timeout

    @timeout.setter
    def timeout(self, v: float) -> None:
        self._s.timeout = v

    def send(self, data: bytes) -> None:
        try:
            self._s.reset_input_buffer()
            self._s.write(data)
            self._s.flush()
        except self._errors as e:
            raise CommError(f"Serial write failed: {e}") from e

    def read(self, n: int) -> bytes:
        try:
            return self._s.read(n)
        except self._errors as e:
            raise CommError(f"Serial read failed: {e}") from e

    def close(self) -> None:
        self._s.close()


# ---------------------------------------------------------------- packets
def build_packet(cmd: Command, ecs_type: int, a: int = 0, b: int = 0, data: bytes = b"") -> bytes:
    out, k = bytearray(), 0
    for t in cmd.send:
        if t < 0x100:
            out.append(t)
        elif t == TOK_A:
            out.append(a)
        elif t == TOK_B:
            out.append(b)
        elif t & TOK_DATA:
            n = t & 0xFFF
            if ecs_type == 2:
                chunk = data[k : k + n]
                k += n
                if len(chunk) != n:
                    raise ValueError(f"{cmd.name}: not enough data")
                out += chunk
            else:  # each byte travels as two nibbles, an odd tail as a whole byte
                for i in range(0, n, 2):
                    out += bytes([data[k]]) if i + 1 == n else bytes([data[k] >> 4, data[k] & 15])
                    k += 1
        else:
            raise EasyDasError(f"{cmd.name}: unknown template token 0x{t:x}")
    if ecs_type == 1:
        if 0xFF in out:
            raise EasyDasError("ECS packet would contain its own terminator")
        out.append(0xFF)
    else:
        out.append(sum(out) & 0xFF)
        if out[1] != len(out):
            raise EasyDasError(f"{cmd.name}: length byte does not match the packet")
    return bytes(out)


def read_packet(t: Transport, ecs_type: int) -> bytes:
    if ecs_type == 2:
        head = t.read(2)
        if len(head) < 2:
            raise CommError("No reply from the monitor")
        if head[1] < 3:
            raise FormatError(f"Bad reply length: {head.hex(' ')}")
        body = t.read(head[1] - 2)
        if len(body) < head[1] - 2:
            raise CommError("The monitor's reply was cut short")
        return head + body
    out = bytearray()
    while not out or out[-1] != 0xFF:
        c = t.read(1)
        if not c:
            raise CommError("No reply from the monitor")
        out += c
        if len(out) > 256:
            raise FormatError("Endless reply")
    return bytes(out)


def parse_reply(cmd: Command, ecs_type: int, pkt: bytes) -> bytes:
    if ecs_type == 2:
        if sum(pkt[:-1]) & 0xFF != pkt[-1]:
            raise FormatError(f"Bad checksum in reply: {pkt.hex(' ')}")
        if pkt[0] == 0x60:
            raise Rejected(pkt[2])
    body, data, i = pkt[:-1], bytearray(), 0
    for t in cmd.reply:
        if t < 0x100:
            if i >= len(body) or body[i] != t:
                raise FormatError(f"Unexpected reply to {cmd.name}: {pkt.hex(' ')}")
            i += 1
        elif t & TOK_DATA:
            n = t & 0xFFF
            chunk = body[i : i + n]
            if len(chunk) != n:
                raise FormatError(f"Short data in reply to {cmd.name}: {pkt.hex(' ')}")
            i += n
            if ecs_type == 2:
                data += chunk
            else:
                for j in range(0, n, 2):
                    data.append(chunk[j] if j + 1 == n else (chunk[j] << 4 | chunk[j + 1] & 15) & 0xFF)
    if i != len(body):
        raise FormatError(f"Extra data in reply to {cmd.name}: {pkt.hex(' ')}")
    return bytes(data)


def transact(t: Transport, cmd: Command, ecs_type: int, a=0, b=0, data=b"",
             trace: Callable[[bytes, bytes], None] | None = None) -> bytes:
    pkt = build_packet(cmd, ecs_type, a, b, data)
    t.send(pkt)
    reply = read_packet(t, ecs_type)
    if trace:
        trace(pkt, reply)
    return parse_reply(cmd, ecs_type, reply)


# ---------------------------------------------------------------- registers
class Monitor:
    """Reads and writes registers by handle (block << 8 | index)."""

    SLOW_TIMEOUT = 20.0
    TRIES = 4

    def __init__(self, transport: Transport, bus: BusFile, allow_writes: bool = False,
                 log: Callable[[str], None] = lambda s: None):
        self.t, self.bus, self.allow_writes, self.log = transport, bus, allow_writes, log
        self.packets = self.glitches = 0  # how good the cable is

    def reg(self, handle: int) -> Register:
        try:
            return self.bus.registers[handle]
        except KeyError:
            raise EasyDasError(f"Register {handle:04X} does not exist on this chassis") from None

    def name(self, handle: int) -> str:
        return self.reg(handle).name

    def limits(self, handle: int) -> tuple[int, int]:
        g = self.bus.groups[self.reg(handle).group]
        return min(g.min, g.max), max(g.min, g.max)

    def ask(self, cmd: Command) -> bytes:
        """Send a question that is no register, and return the data of the reply."""
        for i in range(self.TRIES):
            self.packets += 1
            try:
                return transact(self.t, cmd, self.bus.ecs_type)
            except (CommError, FormatError):
                self.glitches += 1
                if i == self.TRIES - 1:
                    raise

    def _carries(self, cmd: Command) -> int:
        """How many bytes of data a command takes. Older chassis send each as two halves, and their files count those."""
        if self.bus.ecs_type == 2:
            return cmd.data_len
        return sum(((t & 0xFFF) + 1) // 2 for t in cmd.send if t & TOK_DATA)

    def _transact(self, r: Register, cmd_id: int, a: int, row: int | None, data=b"") -> bytes:
        g = self.bus.groups[r.group]
        if not 0 < cmd_id < len(self.bus.commands):
            raise EasyDasError(f"{r.name} has no usable command")
        b = row if row is not None and g.arg_b_source else g.arg_b
        old, last = self.t.timeout, None
        if g.timeout_class == 6:
            self.t.timeout = self.SLOW_TIMEOUT
        try:
            # Slow commands (saves, beam current measurement) get the original's two tries.
            for _ in range(2 if g.timeout_class == 6 else self.TRIES):
                self.packets += 1
                try:
                    return transact(self.t, self.bus.commands[cmd_id], self.bus.ecs_type, a, b, data)
                except (CommError, FormatError) as e:
                    self.glitches += 1
                    last = e
            raise last
        finally:
            self.t.timeout = old

    def _read_raw(self, r: Register, row) -> tuple[int, bytes]:
        """The undecoded value, plus the whole buffer it came from."""
        g, cmd = self.bus.groups[r.group], self.bus.commands[r.read_cmd]
        data = self._transact(r, r.read_cmd, r.read_a, row)
        if g.is_16bit and cmd.mode == 0:
            low = self._transact(r, r.read_cmd, r.read_a + 1, row)
            return data[0] << 8 | low[0], data
        width = 2 if g.is_16bit else 1
        chunk = data[r.read_off : r.read_off + width]
        if len(chunk) != width:
            raise EasyDasError(f"{r.name}: value lies outside the reply")
        return int.from_bytes(chunk, "big"), data

    def cell_key(self, handle: int, row: int | None) -> tuple:
        """Registers with the same key travel in the same message."""
        r = self.reg(handle)
        return r.read_cmd, r.read_a, r.write_cmd, r.write_a, row

    def read_cell(self, handle: int, row: int | None = None) -> bytes:
        """Every byte that travels with this register, including bits that no register has a name for."""
        r = self.reg(handle)
        raw, data = self._read_raw(r, row)
        split = self.bus.groups[r.group].is_16bit and self.bus.commands[r.read_cmd].mode == 0
        return raw.to_bytes(2, "big") if split else data

    def _by_byte(self, r: Register) -> bool:
        """Is it read as a whole row, but written one byte at a time?"""
        read, write = self.bus.commands[r.read_cmd], self.bus.commands[r.write_cmd]
        return read.mode == 1 and write.mode == 0 and self._carries(write) == 1

    def part(self, handle: int, data: bytes) -> bytes:
        """What write_cell would really write of these bytes."""
        r = self.reg(handle)
        return data[r.read_off : r.read_off + (2 if self.bus.groups[r.group].is_16bit else 1)] if self._by_byte(r) else data

    def write_cell(self, handle: int, data: bytes, row: int | None = None) -> None:
        r = self.reg(handle)
        if not self.allow_writes:
            raise EasyDasError(f"Refusing to write {r.name}: this session is read-only")
        if not 0 < r.write_cmd < len(self.bus.commands):
            raise EasyDasError(f"{r.name} has no write command")
        cmd = self.bus.commands[r.write_cmd]
        if self.bus.groups[r.group].is_16bit and cmd.mode == 0 and len(data) == 2:
            self._transact(r, r.write_cmd, r.write_a, row, data[:1])
            self._transact(r, r.write_cmd, r.write_a + 1, row, data[1:])
        elif self._carries(cmd) == len(data):
            self._transact(r, r.write_cmd, r.write_a, row, data)
        elif self._by_byte(r):
            for i, v in enumerate(self.part(handle, data)):
                self._transact(r, r.write_cmd, r.write_a + i, row, bytes([v]))
        else:
            raise EasyDasError(f"{r.name}: read and write layouts differ")

    def decode_cell(self, handle: int, data: bytes) -> int:
        r = self.reg(handle)
        width = 2 if self.bus.groups[r.group].is_16bit else 1
        split = width == 2 and self.bus.commands[r.read_cmd].mode == 0
        chunk = data if split else data[r.read_off : r.read_off + width]
        if len(chunk) != width:
            raise EasyDasError(f"{r.name}: value lies outside the reply")
        return self._decode(r, int.from_bytes(chunk, "big"))

    def read(self, handle: int, row: int | None = None) -> int:
        r = self.reg(handle)
        if r.group == 0:
            return 0
        raw, _ = self._read_raw(r, row)
        return self._decode(r, raw)

    def _decode(self, r: Register, raw: int) -> int:
        v = (raw >> r.shift) & (r.mask or 0xFFFF)
        g = self.bus.groups[r.group]
        if g.min < 0:  # signed register
            bits = 16 if g.is_16bit else 8
            if not r.mask and v >= 1 << (bits - 1):
                v -= 1 << bits
        return v

    def write(self, handle: int, value: int, row: int | None = None) -> None:
        r = self.reg(handle)
        if r.group == 0:
            return
        if not self.allow_writes:
            raise EasyDasError(f"Refusing to write {r.name}: this session is read-only")
        g = self.bus.groups[r.group]
        if not 0 < r.write_cmd < len(self.bus.commands):
            raise EasyDasError(f"{r.name} has no write command")
        cmd = self.bus.commands[r.write_cmd]
        bits = 16 if g.is_16bit else 8
        if not -(1 << (bits - 1)) <= value < 1 << bits:
            raise EasyDasError(f"{value} does not fit in {r.name}")
        raw = value & ((1 << bits) - 1)

        # Anything that shares its byte or block with other settings is read first. If that read
        # fails the exception leaves here and nothing is written.
        full = (1 << bits) - 1
        masked = r.mask != 0 and r.mask & full != full
        buf = b""
        if masked or cmd.mode == 1:
            old, buf = self._read_raw(r, row)
            if masked:
                if raw & ~r.mask:
                    raise EasyDasError(f"{value} does not fit in {r.name} (mask 0x{r.mask:X})")
                field_mask = r.mask << r.shift
                raw = (old & ~field_mask) | (raw << r.shift & field_mask)

        self.log(f"write {handle:04X} {r.name} = {value}" + (f" [row {row}]" if row is not None else ""))
        width = bits // 8
        payload = raw.to_bytes(width, "big")
        if cmd.mode == 1:
            block = bytearray(buf)
            if len(block) != self._carries(cmd) or r.write_off + width > len(block):
                raise EasyDasError(f"{r.name}: block read and write layouts differ")
            block[r.write_off : r.write_off + width] = payload
            self._transact(r, r.write_cmd, r.write_a, row, bytes(block))
        elif width == 2 and cmd.mode == 0:
            self._transact(r, r.write_cmd, r.write_a, row, payload[:1])
            self._transact(r, r.write_cmd, r.write_a + 1, row, payload[1:])
        else:
            data = bytearray(max(self._carries(cmd), r.write_off + width))
            data[r.write_off : r.write_off + width] = payload
            self._transact(r, r.write_cmd, r.write_a, row, bytes(data))

    def command(self, handle: int, value: int = 0) -> None:
        """Run a command-type register (save, reset...). Handle 0 means the chassis has none."""
        if handle:
            self.write(handle, value)


# ---------------------------------------------------------------- service mode
def _run_list(mon: Monitor, entries: list[tuple[int, int]], sleep) -> None:
    def one(reg, val):
        if mon.name(reg) == "Timer":
            sleep(max(val, 0) / 10)
        else:
            mon.write(reg, val if val >= -900 else val & 0xFF)

    i = 0
    while i < len(entries):
        reg, val = entries[i]
        if val >= -900:
            one(reg, val)
            i += 1
            continue
        # -9NT: write; if the reply is malformed run the next N entries and retry; go on at entry T.
        count, target = divmod(-(val + 900), 10)
        try:
            one(reg, val)
        except FormatError:
            for e in entries[i + 1 : i + 1 + max(count, 1)]:
                one(*e)
            one(reg, val)
        if target <= i:
            break
        i = target


def _switch(mon: Monitor, handle: int, on: bool) -> None:
    if handle:
        inverted = mon.name(handle).startswith("!")
        mon.write(handle, int(on != inverted))


def connect(mon: Monitor, chassis, sleep=time.sleep) -> None:
    """The opening handshake. Many chassis, CR1 included, answer nothing at all before it.

    It only selects the service protocol, so it is allowed in read-only sessions too.
    """
    before, mon.allow_writes = mon.allow_writes, True
    try:
        _run_list(mon, chassis.enter_service, sleep)
    finally:
        mon.allow_writes = before


def enter_service(mon: Monitor, chassis, sleep=time.sleep) -> None:
    """Lock the monitor's front buttons so they cannot interfere."""
    _switch(mon, chassis.item("key"), False)
    _run_list(mon, chassis.lock, sleep)


def exit_service(mon: Monitor, chassis, sleep=time.sleep) -> None:
    _switch(mon, chassis.item("key"), True)
    _switch(mon, chassis.item("umt"), True)
    _run_list(mon, chassis.exit_service, sleep)
