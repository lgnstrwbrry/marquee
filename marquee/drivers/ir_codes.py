"""Generate IR codes from protocol + address + command, so common codes don't
have to be learned with a remote.

Supported code strings (usable anywhere an IR code goes in the config):

    jvc:73:05        JVC protocol, address 0x73, command 0x05 (JVC projector "Power On")
    nec:04:08        NEC protocol, address 0x04, command 0x08
    nec32:20DF10EF   NEC, the 32-bit value as IR loggers print it (IRremote, IRremoteESP8266,
                     Tasmota, LIRC code tables): bits in the order they are sent, first bit
                     = most significant. Also covers "extended" NEC remotes, whose second
                     address byte isn't the inverse of the first (SMSL, many amps and DACs).
    20DF10EF:NEC:32  the same, in the "value:protocol:bits" form those tables often use

The result is a list of mark/space durations in microseconds, converted to the
format each blaster expects (Broadlink packet or Global Caché sendir).
"""

from __future__ import annotations

import re

from .base import DriverError

CARRIER = 38000


def _bits_lsb(value: int, n: int = 8) -> list[int]:
    return [(value >> i) & 1 for i in range(n)]


def jvc_timings(address: int, command: int, repeats: int = 2) -> list[int]:
    """JVC protocol: 8400/4200 leader, 526 µs marks, 526/1574 µs spaces, LSB first.
    Repeat frames have no leader. JVC projectors expect at least one repeat."""
    def frame(leader: bool) -> list[int]:
        t = [8400, 4200] if leader else []
        for bit in _bits_lsb(address) + _bits_lsb(command):
            t += [526, 1574 if bit else 526]
        t += [526]
        used = sum(t)
        t += [max(46420 - used, 20000)]  # pad to the ~46 ms JVC frame period
        return t

    out = frame(True)
    for _ in range(repeats):
        out += frame(False)
    return out


def nec_timings(address: int, command: int) -> list[int]:
    t = [9000, 4500]
    for bit in _bits_lsb(address) + _bits_lsb(address ^ 0xFF) + _bits_lsb(command) + _bits_lsb(command ^ 0xFF):
        t += [562, 1687 if bit else 562]
    t += [562, 40000]
    return t


def nec32_timings(value: int) -> list[int]:
    """NEC frame for a raw 32-bit value, sent most significant bit first."""
    t = [9000, 4500]
    for i in range(31, -1, -1):
        t += [562, 1687 if (value >> i) & 1 else 562]
    t += [562, 40000]
    return t


_NEC32 = re.compile(r"^(?:nec32:\s*(?:0x)?([0-9a-f]{8})|(?:0x)?([0-9a-f]{8})\s*:\s*nec\s*:\s*32)$")


def parse_generated(code: str) -> list[int] | None:
    """Return timings for a generated code string, or None if it isn't one."""
    m = _NEC32.match(code.strip().lower())
    if m:
        return nec32_timings(int(m.group(1) or m.group(2), 16))
    parts = code.strip().lower().split(":")
    if len(parts) != 3 or parts[0] not in ("jvc", "nec"):
        return None
    try:
        addr, cmd = int(parts[1], 16), int(parts[2], 16)
    except ValueError as e:
        raise DriverError(f"bad IR code {code!r}: address/command must be hex") from e
    return jvc_timings(addr, cmd) if parts[0] == "jvc" else nec_timings(addr, cmd)


def to_broadlink(timings: list[int]) -> bytes:
    """Same encoding as python-broadlink's ``pulses_to_data`` (IR, no repeat)."""
    tick = 32.84
    out = bytearray([0x26, 0x00, 0x00, 0x00])
    for us in timings:
        div, mod = divmod(int(us // tick), 256)
        if div:
            out += bytes([0x00, div])
        out.append(mod)
    n = len(out) - 4
    out[2], out[3] = n & 0xFF, n >> 8
    return bytes(out)


def to_sendir_params(timings: list[int]) -> str:
    """``freq,repeat,offset,on,off,...`` for a Global Caché sendir command."""
    cycles = [max(1, round(us * CARRIER / 1_000_000)) for us in timings]
    if len(cycles) % 2:
        cycles.append(cycles[-1])
    return ",".join(str(x) for x in [CARRIER, 1, 1, *cycles])
