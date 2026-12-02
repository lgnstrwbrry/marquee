"""Govee lights via the LAN API (UDP 4003).

Enable "LAN Control" for the device in the Govee Home app first.
Commands are fire-and-forget, so state is assumed.

Config::

    - id: bias_light
      type: govee
      host: 192.168.1.90
"""

from __future__ import annotations

import json

from .base import Driver, DriverError
from .transports import udp_send


class GoveeDriver(Driver):
    type_name = "govee"
    description = "Govee lights (LAN API, UDP 4003)"
    capabilities = frozenset({"power", "lighting"})
    can_read_state = False
    options_schema = [{'key': 'host', 'label': 'Host / IP', 'type': 'host', 'required': True}]
    input_presets = {}
    input_help = ''
    setup_help = 'Enable LAN Control in the Govee Home app.'


    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.port = int(self.opt("port", 4003))

    async def _send(self, cmd: str, data: dict) -> None:
        await udp_send(self.host, self.port, json.dumps({"msg": {"cmd": cmd, "data": data}}).encode())

    async def cmd_power_on(self) -> None:
        await self._send("turn", {"value": 1})
        self.update(power="on")

    async def cmd_power_off(self) -> None:
        await self._send("turn", {"value": 0})
        self.update(power="off")

    async def cmd_brightness(self, level: float) -> None:
        level = max(1, min(100, int(level)))
        await self._send("brightness", {"value": level})
        self.update(power="on", brightness=level)

    async def cmd_color(self, color: str | None = None, r: int = 0, g: int = 0, b: int = 0) -> None:
        if color:
            c = color.lstrip("#")
            if len(c) != 6:
                raise DriverError("color must be #RRGGBB")
            r, g, b = (int(c[i : i + 2], 16) for i in (0, 2, 4))
        await self._send("colorwc", {"color": {"r": int(r), "g": int(g), "b": int(b)}, "colorTemInKelvin": 0})
        self.update(power="on", color=f"#{int(r):02x}{int(g):02x}{int(b):02x}")

    async def cmd_color_temp(self, kelvin: int) -> None:
        kelvin = max(2000, min(9000, int(kelvin)))
        await self._send("colorwc", {"color": {"r": 0, "g": 0, "b": 0}, "colorTemInKelvin": kelvin})
        self.update(power="on")
