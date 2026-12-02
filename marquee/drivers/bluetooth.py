"""Bluetooth connect/disconnect via BlueZ ``bluetoothctl`` (Raspberry Pi or any Linux host).

Typical uses: connect a Bluetooth speaker or headphones as part of an activity
("Late night: headphones"), or wake a device that listens for a BT connection.
Pair and trust the device once by hand (``bluetoothctl``: scan on / pair / trust).

In Docker this needs the host's BlueZ: mount ``/run/dbus`` and use host networking.

Config::

    - id: headphones
      type: bluetooth
      mac: "AA:BB:CC:DD:EE:FF"
"""

from __future__ import annotations

import asyncio
import re
import shutil

from .base import Driver, DriverError

_MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")


class BluetoothDriver(Driver):
    type_name = "bluetooth"
    description = "Bluetooth device connect/disconnect via BlueZ (bluetoothctl)"
    capabilities = frozenset({"power"})
    options_schema = [{'key': 'mac', 'label': 'Bluetooth MAC', 'type': 'string', 'required': True, 'help': 'AA:BB:CC:DD:EE:FF; pair & trust once with bluetoothctl'}, {'key': 'timeout', 'label': 'Timeout (s)', 'type': 'float', 'default': 20}]
    input_presets = {}
    input_help = ''
    setup_help = ''


    def __init__(self, config) -> None:
        super().__init__(config)
        self.mac = str(self.opt("mac"))
        if not _MAC_RE.match(self.mac):
            raise DriverError(f"invalid Bluetooth MAC: {self.mac}")
        self.timeout = float(self.opt("timeout", 20))

    async def _ctl(self, *args: str) -> str:
        exe = shutil.which("bluetoothctl")
        if not exe:
            raise DriverError("bluetoothctl not found (install bluez; in Docker mount /run/dbus)")
        proc = await asyncio.create_subprocess_exec(
            exe, "--timeout", str(int(self.timeout)), *args,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), self.timeout + 5)
        except asyncio.TimeoutError as e:
            proc.kill()
            raise DriverError("bluetoothctl timed out") from e
        return out.decode(errors="replace")

    async def refresh(self) -> None:
        out = await self._ctl("info", self.mac)
        if "not available" in out:
            self.update(online=False, power="off")
            return
        connected = re.search(r"Connected:\s*yes", out) is not None
        self.update(online=True, power="on" if connected else "off")

    async def cmd_power_on(self) -> None:
        out = await self._ctl("connect", self.mac)
        if "Connection successful" not in out and "already connected" not in out.lower():
            raise DriverError(f"Bluetooth connect failed: {out.strip().splitlines()[-1] if out.strip() else 'no output'}")
        self.update(power="on")

    async def cmd_power_off(self) -> None:
        await self._ctl("disconnect", self.mac)
        self.update(power="off")
