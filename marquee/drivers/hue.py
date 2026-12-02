"""Philips Hue driver (bridge local API v1) controlling one room/zone (group).

Get an app key once: press the bridge's link button, then run
``python -m marquee.tools hue-pair <bridge-ip>``.

Config::

    - id: lights
      type: hue
      host: 192.168.1.20
      username: ${HUE_APP_KEY}
      group: "3"               # room/zone id; "0" = all lights
      transition: 1.5          # default fade in seconds
      scenes: {movie: "AbCdEf123", intermission: "XyZ987"}
"""

from __future__ import annotations

import httpx

from .base import Driver, DriverError


class HueDriver(Driver):
    type_name = "hue"
    description = "Philips Hue room or zone via the bridge's local API"
    capabilities = frozenset({"power", "lighting"})
    options_schema = [{'key': 'host', 'label': 'Bridge IP', 'type': 'host', 'required': True}, {'key': 'username', 'label': 'App key', 'type': 'secret', 'required': True, 'help': 'python -m marquee.tools hue-pair <bridge-ip>'}, {'key': 'group', 'label': 'Room/zone id', 'type': 'string', 'default': '0'}, {'key': 'transition', 'label': 'Fade (s)', 'type': 'float', 'default': 1.0}, {'key': 'scenes', 'label': 'Scenes', 'type': 'map', 'help': 'name -> Hue scene id'}]
    input_presets = {}
    input_help = ''
    setup_help = 'Press the bridge link button, then run hue-pair.'


    def __init__(self, config) -> None:
        super().__init__(config)
        self.base = f"http://{self.opt('host')}/api/{self.opt('username')}"
        self.group = str(self.opt("group", "0"))
        self.transition = float(self.opt("transition", 1.0))
        self.scenes: dict[str, str] = dict(self.opt("scenes", {}) or {})
        self.client = httpx.AsyncClient(timeout=float(self.opt("timeout", 5)))

    async def stop(self) -> None:
        await self.client.aclose()

    async def _action(self, body: dict, transition: float | None = None) -> None:
        t = self.transition if transition is None else float(transition)
        body = {**body, "transitiontime": int(round(t * 10))}
        try:
            r = await self.client.put(f"{self.base}/groups/{self.group}/action", json=body)
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            self.update(online=False)
            raise DriverError(f"Hue bridge: {e}") from e
        errors = [d["error"]["description"] for d in data if isinstance(d, dict) and "error" in d]
        if errors:
            raise DriverError("Hue: " + "; ".join(errors))
        self.update(online=True)

    async def refresh(self) -> None:
        try:
            r = await self.client.get(f"{self.base}/groups/{self.group}")
            r.raise_for_status()
            g = r.json()
        except (httpx.HTTPError, ValueError) as e:
            self.update(online=False)
            raise DriverError(f"Hue bridge: {e}") from e
        if isinstance(g, list):  # error payload
            raise DriverError(f"Hue: {g}")
        bri = g.get("action", {}).get("bri")
        self.update(
            online=True,
            power="on" if g.get("state", {}).get("any_on") else "off",
            brightness=round(bri / 254 * 100) if bri is not None else None,
        )

    async def cmd_power_on(self, transition: float | None = None) -> None:
        await self._action({"on": True}, transition)
        self.update(power="on")

    async def cmd_power_off(self, transition: float | None = None) -> None:
        await self._action({"on": False}, transition)
        self.update(power="off")

    async def cmd_brightness(self, level: float, transition: float | None = None) -> None:
        level = max(0.0, min(100.0, float(level)))
        if level == 0:
            return await self.cmd_power_off(transition)
        await self._action({"on": True, "bri": max(1, round(level / 100 * 254))}, transition)
        self.update(power="on", brightness=round(level))

    async def cmd_scene(self, scene: str, transition: float | None = None) -> None:
        await self._action({"scene": self.scenes.get(scene, scene)}, transition)
        self.update(power="on", scene=scene)

    async def cmd_color_temp(self, kelvin: int, transition: float | None = None) -> None:
        mired = max(153, min(500, round(1_000_000 / int(kelvin))))
        await self._action({"on": True, "ct": mired}, transition)
