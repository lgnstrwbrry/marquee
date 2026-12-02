"""Zidoo media players (Z9X, Z9X Pro/8K, Z10/Z20/Z30, UHD series) via the
Zidoo HTTP API on port 9529.

Power-on needs Wake-on-LAN (Ethernet only; RTD1619 models such as the Z9X
support it). Set ``wake_on_lan`` to the player's LAN MAC address. Power-off
uses standby by default, which keeps WOL working.

If commands are rejected, open the "Control Center" app on the Zidoo and turn
off validation for this controller (or accept the connection prompt once).

Config::

    - id: zidoo
      type: zidoo
      host: 192.168.1.85
      wake_on_lan: "80:0A:80:xx:xx:xx"
"""

from __future__ import annotations

import asyncio

import httpx

from .base import Driver, DriverError

KEYS = {
    "up": "Key.Up", "down": "Key.Down", "left": "Key.Left", "right": "Key.Right",
    "select": "Key.Ok", "back": "Key.Back", "home": "Key.Home", "menu": "Key.Menu", "info": "Key.Info",
    "play": "Key.MediaPlay", "pause": "Key.MediaPause", "play_pause": "Key.MediaPlay",
    "stop": "Key.MediaStop", "next": "Key.MediaNext", "previous": "Key.MediaPrev",
    "rewind": "Key.MediaBackward", "fast_forward": "Key.MediaForward",
    "subtitle": "Key.Subtitle", "audio": "Key.Audio", "pop_menu": "Key.PopMenu",
    "movies": "Key.movie", "music": "Key.music", "resolution": "Key.Resolution",
}


class ZidooDriver(Driver):
    type_name = "zidoo"
    description = "Zidoo media players (HTTP API, port 9529)"
    capabilities = frozenset({"power", "transport", "navigation"})
    options_schema = [{'key': 'host', 'label': 'Host / IP', 'type': 'host', 'required': True}, {'key': 'off_mode', 'label': 'Power off mode', 'type': 'select', 'choices': ['standby', 'poweroff'], 'default': 'standby', 'help': 'Standby keeps Wake-on-LAN working'}, {'key': 'wake_timeout', 'label': 'Wake timeout (s)', 'type': 'float', 'default': 45}]
    input_presets = {}
    input_help = ''
    setup_help = 'Use Ethernet and set the Wake-on-LAN MAC below.'


    def __init__(self, config) -> None:
        super().__init__(config)
        self.base = f"http://{self.opt('host')}:{int(self.opt('port', 9529))}"
        self.off_key = {"standby": "Key.PowerOn.Standby", "poweroff": "Key.PowerOn.Poweroff"}.get(
            str(self.opt("off_mode", "standby")).lower(), "Key.PowerOn.Standby")
        self.wake_timeout = float(self.opt("wake_timeout", 45))
        self.client = httpx.AsyncClient(timeout=float(self.opt("timeout", 3)))

    async def stop(self) -> None:
        await self.client.aclose()

    async def _get(self, path: str, **params) -> httpx.Response:
        try:
            r = await self.client.get(self.base + path, params=params or None)
            r.raise_for_status()
            return r
        except httpx.HTTPError as e:
            self.update(online=False)
            raise DriverError(f"Zidoo {path}: {e}") from e

    async def key(self, key: str) -> None:
        r = await self._get("/ZidooControlCenter/RemoteControl/sendkey", key=key)
        try:
            body = r.json()
            if isinstance(body, dict) and body.get("status") not in (None, 200, "200"):
                raise DriverError(f"Zidoo rejected {key}: {body}")
        except ValueError:
            pass
        self.update(online=True)

    async def _alive(self) -> bool:
        try:
            r = await self.client.get(self.base + "/ZidooControlCenter/getModel")
            r.raise_for_status()
            info = r.json()
            self.update(online=True, power="on", model=info.get("model"))
            return True
        except (httpx.HTTPError, ValueError):
            self.update(online=False, power="off")
            return False

    async def refresh(self) -> None:
        if not await self._alive():
            return
        try:  # best effort: playback state
            r = await self.client.get(self.base + "/ZidooVideoPlay/getPlayStatus")
            data = r.json()
            video = data.get("video") or {}
            if video:
                self.update(title=video.get("title"), playing=video.get("status") == 1)
            else:
                self.update(title=None, playing=False)
        except (httpx.HTTPError, ValueError, AttributeError):
            pass

    async def cmd_power_on(self) -> None:
        # Wake-on-LAN is sent by the DeviceManager; wait for the API to come up.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.wake_timeout
        while not await self._alive():
            if loop.time() >= deadline:
                raise DriverError("Zidoo did not wake (check wake_on_lan MAC, Ethernet connection)")
            await asyncio.sleep(2)

    async def cmd_power_off(self) -> None:
        await self.key(self.off_key)
        self.update(power="off")

    async def cmd_keypress(self, key: str) -> None:
        """Any Zidoo key, e.g. Key.Subtitle"""
        await self.key(key if key.startswith("Key.") else f"Key.{key}")

    async def run_custom(self, command: str, **args):
        if command in KEYS:
            return await self.key(KEYS[command])
        return await super().run_custom(command, **args)

    def extra_commands(self) -> list[str]:
        return list(KEYS)
