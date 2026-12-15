"""Roku players and Roku TVs via External Control Protocol (HTTP 8060).

On the Roku: Settings > System > Advanced system settings > Control by mobile apps
must be Enabled, with Network access = "Default" (or "Permissive"). Roku OS 14.1+
refuses key presses (403) when it's off or set to "Limited", and some updates switched
TVs to "Limited" on their own.

Config::

    - id: roku
      type: roku
      host: 192.168.1.70
      apps: {netflix: "12", youtube: "837", plex: "13535"}
      inputs: {hdmi1: InputHDMI1}   # Roku TVs only
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET

import httpx

from .base import Driver, DriverError

KEYS = {
    "play": "Play", "pause": "Play", "play_pause": "Play",
    "rewind": "Rev", "fast_forward": "Fwd", "replay": "InstantReplay",
    "up": "Up", "down": "Down", "left": "Left", "right": "Right",
    "select": "Select", "back": "Back", "home": "Home", "info": "Info",
    "volume_up": "VolumeUp", "volume_down": "VolumeDown", "mute_toggle": "VolumeMute",
    "search": "Search",
}


class RokuDriver(Driver):
    type_name = "roku"
    description = "Roku players and TVs (ECP over HTTP 8060)"
    capabilities = frozenset({"power", "transport", "navigation", "apps", "volume", "mute"})
    options_schema = [{'key': 'host', 'label': 'Host / IP', 'type': 'host', 'required': True}, {'key': 'apps', 'label': 'Apps', 'type': 'map', 'help': 'name -> Roku app id (Netflix 12, YouTube 837, Plex 13535)'}]
    input_presets = {'HDMI 1': 'InputHDMI1', 'HDMI 2': 'InputHDMI2', 'HDMI 3': 'InputHDMI3', 'HDMI 4': 'InputHDMI4', 'Antenna': 'InputTuner', 'AV': 'InputAV1'}
    input_help = 'Roku TV inputs only'
    setup_help = ('Settings > System > Advanced system settings > Control by mobile apps: Enabled, '
                  'Network access = Default (not Limited).')


    def __init__(self, config) -> None:
        super().__init__(config)
        self.base = f"http://{self.opt('host')}:{int(self.opt('port', 8060))}"
        self.apps: dict[str, str] = {k: str(v) for k, v in (self.opt("apps", {}) or {}).items()}
        self.client = httpx.AsyncClient(timeout=float(self.opt("timeout", 5)))

    async def stop(self) -> None:
        await self.client.aclose()

    async def _post(self, path: str) -> None:
        try:
            r = await self.client.post(self.base + path)
        except httpx.HTTPError as e:
            self.update(online=False)
            raise DriverError(f"Roku {path}: {e}") from e
        self.update(online=True)           # it answered, even if it said no
        if r.status_code in (401, 403):
            why = r.text.strip()[:120]
            raise DriverError(
                f"The Roku refused {path}{f' ({why})' if why else ''}. On the TV: Settings > System > "
                "Advanced system settings > Control by mobile apps: turn it on and set Network access "
                "to Default (not Limited).")
        if r.status_code >= 400:
            raise DriverError(f"Roku {path}: HTTP {r.status_code}")

    async def keypress(self, key: str) -> None:
        await self._post(f"/keypress/{key}")

    async def refresh(self) -> None:
        try:
            r = await self.client.get(self.base + "/query/device-info")
            r.raise_for_status()
            info = ET.fromstring(r.text)
            mode = (info.findtext("power-mode") or "").strip()
            self.update(online=True, power="on" if mode in ("PowerOn", "") else "off")
            r = await self.client.get(self.base + "/query/active-app")
            app = ET.fromstring(r.text).find("app")
            if app is not None:
                self.update(app=app.text, app_id=app.get("id"))
        except (httpx.HTTPError, ET.ParseError) as e:
            self.update(online=False)
            raise DriverError(f"Roku query failed: {e}") from e

    async def cmd_power_on(self) -> None:
        # Sticks/boxes have no real standby; PowerOn wakes Roku TVs and is
        # harmless elsewhere. Wake (home) as a fallback.
        try:
            await self.keypress("PowerOn")
        except DriverError:
            await self.keypress("Home")
        self.update(power="on")

    async def cmd_power_off(self) -> None:
        try:
            await self.keypress("PowerOff")
        except DriverError:
            await self.keypress("Home")
        self.update(power="off")

    async def cmd_launch_app(self, app: str) -> None:
        app_id = self.apps.get(app, app)
        if not re.fullmatch(r"[\w.\-]+", app_id):
            raise DriverError(f"invalid Roku app id: {app_id}")
        await self._post(f"/launch/{app_id}")

    async def cmd_set_input(self, input: str) -> None:
        await self.keypress(self.resolve_input(input))
        self.update(input=input)

    async def cmd_keypress(self, key: str) -> None:
        await self.keypress(key)

    async def run_custom(self, command: str, **args):
        if command in KEYS:
            return await self.keypress(KEYS[command])
        return await super().run_custom(command, **args)

    def extra_commands(self) -> list[str]:
        return list(KEYS)
