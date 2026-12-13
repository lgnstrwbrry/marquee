"""Denon / Marantz AV receiver driver (telnet control protocol, TCP 23).

Keeps one persistent connection open, because the receiver pushes status changes
(volume knob turned, input changed from the front panel) and only allows one
control session.

Config::

    - id: avr
      type: denon
      host: 192.168.1.60
      max_volume: 70            # safety clamp for set_volume (0-98 scale)
      inputs:                   # friendly name -> Denon source code
        appletv: MPLAY
        shield: GAME
        roku: BD
        tv: TV
"""

from __future__ import annotations

import asyncio
import re

from .base import Driver, DriverError
from .transports import LineConnection

_VOL_RE = re.compile(r"^MV(\d{2,3})$")


class DenonDriver(Driver):
    type_name = "denon"
    description = "Denon / Marantz AV receivers (telnet, TCP 23)"
    capabilities = frozenset({"power", "input", "volume", "mute"})
    options_schema = [{'key': 'host', 'label': 'Host / IP', 'type': 'host', 'required': True}, {'key': 'max_volume', 'label': 'Max volume (safety)', 'type': 'float', 'default': 98}, {'key': 'zone', 'label': 'Zone', 'type': 'select', 'choices': ['main', '2', '3'], 'default': 'main'}, {'key': 'power_on_command', 'label': 'Custom power-on command', 'type': 'string', 'help': 'Default ZMON'}]
    input_presets = {'Media Player': 'MPLAY', 'Blu-ray': 'BD', 'DVD': 'DVD', 'Game': 'GAME', 'CBL/SAT': 'SAT/CBL', 'TV Audio': 'TV', 'AUX1': 'AUX1', 'AUX2': 'AUX2', 'CD': 'CD', 'Phono': 'PHONO', 'Tuner': 'TUNER', 'Network': 'NET', 'Bluetooth': 'BT'}
    input_help = 'Denon source codes (SI...)'
    setup_help = 'Set Network Control = Always On.'


    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.port = int(self.opt("port", 23))
        self.max_volume = float(self.opt("max_volume", 98))
        self.zone = str(self.opt("zone", "main")).lower()
        self._prefix = {"main": "ZM", "2": "Z2", "zone2": "Z2", "3": "Z3", "zone3": "Z3"}.get(self.zone, "ZM")
        self.conn = LineConnection(
            self.host,
            self.port,
            self._on_line,
            eol=b"\r",
            name=f"denon:{self.id}",
            on_state=lambda up: self.update(online=up),
            min_send_interval=0.06,  # Denon wants >= 50 ms between commands
        )

    async def start(self) -> None:
        await self.conn.start()

    async def stop(self) -> None:
        await self.conn.close()

    # -- incoming status -----------------------------------------------------

    def _on_line(self, line: str) -> None:
        if self._prefix == "ZM":
            if line in ("ZMON", "ZMOFF"):
                self.update(power="on" if line == "ZMON" else "off")
            elif line == "PWSTANDBY":
                self.update(power="off")
            elif line.startswith("SI"):
                self.update(input=self.input_alias(line[2:]))
            elif m := _VOL_RE.match(line):
                self.update(volume=self._parse_volume(m.group(1)))
            elif line in ("MUON", "MUOFF"):
                self.update(muted=line == "MUON")
            elif line.startswith("MS"):
                self.update(sound_mode=line[2:])
        else:
            p = self._prefix
            if line in (f"{p}ON", f"{p}OFF"):
                self.update(power="on" if line.endswith("ON") else "off")
            elif line == "PWSTANDBY":
                self.update(power="off")
            elif line.startswith(p + "MU"):
                self.update(muted=line.endswith("ON"))
            elif re.fullmatch(rf"{p}\d{{2,3}}", line):
                self.update(volume=self._parse_volume(line[2:]))
            elif line.startswith(p) and line[2:] not in ("ON", "OFF"):
                self.update(input=self.input_alias(line[2:]))

    @staticmethod
    def _parse_volume(raw: str) -> float:
        # "45" -> 45.0, "455" -> 45.5
        return int(raw[:2]) + (0.5 if len(raw) == 3 and raw[2] == "5" else 0.0)

    # -- helpers -------------------------------------------------------------

    async def send(self, *commands: str) -> None:
        for c in commands:
            await self.conn.send(c)

    async def refresh(self) -> None:
        if not self.conn.connected:
            await self.conn.start()
            await asyncio.sleep(0.5)
        if not self.conn.connected:
            self.update(online=False)
            raise DriverError(f"receiver {self.host} not reachable")
        if self._prefix == "ZM":
            await self.send("ZM?", "SI?", "MV?", "MU?", "MS?")
        else:
            await self.send(f"{self._prefix}?", f"{self._prefix}MU?")

    # -- commands ------------------------------------------------------------

    async def cmd_power_on(self) -> None:
        await self.send(str(self.opt("power_on_command", f"{self._prefix}ON")))
        self.update(power="on")

    async def cmd_power_off(self) -> None:
        await self.send(str(self.opt("power_off_command", f"{self._prefix}OFF")))
        self.update(power="off")

    async def cmd_set_input(self, input: str) -> None:
        code = self.resolve_input(input)
        await self.send(("SI" if self._prefix == "ZM" else self._prefix) + code)
        self.update(input=self.input_alias(code))

    async def cmd_volume_up(self, steps: int = 1) -> None:
        cmd = "MVUP" if self._prefix == "ZM" else f"{self._prefix}UP"
        for _ in range(max(1, int(steps))):
            await self.send(cmd)

    async def cmd_volume_down(self, steps: int = 1) -> None:
        cmd = "MVDOWN" if self._prefix == "ZM" else f"{self._prefix}DOWN"
        for _ in range(max(1, int(steps))):
            await self.send(cmd)

    def volume_range(self) -> dict[str, float] | None:
        return {"min": 0, "max": self.max_volume, "step": 0.5}

    async def cmd_set_volume(self, level: float) -> None:
        level = max(0.0, min(float(level), self.max_volume))
        level = round(level * 2) / 2
        whole = int(level)
        code = f"{whole:02d}" + ("5" if level - whole else "")
        await self.send(("MV" if self._prefix == "ZM" else self._prefix) + code)
        self.update(volume=level)

    async def cmd_mute(self, on: bool = True) -> None:
        base = "MU" if self._prefix == "ZM" else f"{self._prefix}MU"
        await self.send(base + ("ON" if on else "OFF"))
        self.update(muted=bool(on))

    async def cmd_mute_toggle(self) -> None:
        await self.cmd_mute(not self.state.get("muted", False))

    async def cmd_sound_mode(self, mode: str) -> None:
        """e.g. MOVIE, MUSIC, GAME, DIRECT, PURE DIRECT, STEREO, AURO3D, DOLBY DIGITAL"""
        await self.send("MS" + mode.upper())

    async def cmd_raw(self, command: str) -> None:
        """Send any Denon protocol command, e.g. ``PSDYNVOL MED``."""
        await self.send(command)
