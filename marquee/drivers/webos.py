"""LG webOS TVs (OLED C/G/B series etc.) via aiowebostv (``pip install 'marquee[lg]'``).

Setup on the TV:
  * Turn on "Turn on via Wi-Fi" / "Wake on LAN" (in General > Devices / External
    Devices; name varies by webOS version). Marquee wakes the TV with a magic
    packet, so set ``wake_on_lan`` to the TV's *wired* MAC if it's on Ethernet.
  * Pair once from Settings > device > Pair and accept the prompt on the TV
    (or ``python -m marquee.tools webos-pair <tv-ip>`` and set ``client_key``).

Config::

    - id: tv
      type: webos
      host: 192.168.1.30
      client_key: ${LG_CLIENT_KEY}
      wake_on_lan: "AA:BB:CC:DD:EE:FF"
      inputs: {avr: HDMI_2, zidoo: HDMI_3}
      apps: {netflix: netflix, youtube: youtube.leanback.v4, plex: cdp-30}
"""

from __future__ import annotations

import asyncio
import re

from .base import Driver, DriverError
from .transports import neighbor_mac, wake_device

BUTTONS = {
    "up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT", "select": "ENTER",
    "back": "BACK", "home": "HOME", "menu": "MENU", "info": "INFO",
    "play": "PLAY", "pause": "PAUSE", "stop": "STOP", "rewind": "REWIND", "fast_forward": "FASTFORWARD",
}


class WebOSDriver(Driver):
    type_name = "webos"
    description = "LG webOS TVs (aiowebostv)"
    capabilities = frozenset({"power", "input", "volume", "mute", "navigation", "transport", "apps"})
    options_schema = [{'key': 'host', 'label': 'Host / IP', 'type': 'host', 'required': True}, {'key': 'client_key', 'label': 'Client key', 'type': 'secret', 'help': 'python -m marquee.tools webos-pair <tv-ip>'}, {'key': 'apps', 'label': 'Apps', 'type': 'map', 'help': 'name -> webOS app id (netflix, youtube.leanback.v4, cdp-30 = Plex)'}, {'key': 'wake_timeout', 'label': 'Wake timeout (s)', 'type': 'float', 'default': 20}]
    input_presets = {'HDMI 1': 'HDMI_1', 'HDMI 2': 'HDMI_2', 'HDMI 3': 'HDMI_3', 'HDMI 4': 'HDMI_4'}
    input_help = 'webOS input ids'
    setup_help = ("Turn on Wake-on-LAN on the TV (2025 models: Settings > Support > IP Control Settings > Wake On LAN; "
                  "older: General > Devices > TV On With Mobile > Turn on via Wi-Fi) and set the Wake-on-LAN MAC below. "
                  "Save, then press Pair and accept the prompt on the TV. Leave Client key empty: Pair fills it in.")


    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.client_key = self.opt("client_key", None) or None
        if self.client_key and not re.fullmatch(r"[0-9a-fA-F]{32}", str(self.client_key).strip()):
            # e.g. the 8-character keycode from LG's IP Control menu, which is for a different protocol
            self.log.warning("ignoring Client key %r: webOS keys are 32 hex characters (use Pair to get one)",
                             self.client_key)
            self.client_key = None
        self.apps: dict[str, str] = dict(self.opt("apps", {}) or {})
        self.wake_timeout = float(self.opt("wake_timeout", 20))
        self._client = None
        self._lock = asyncio.Lock()

    supports_pairing = True

    def _make_client(self, key: str | None = None):
        try:
            from aiowebostv import WebOsClient
        except ImportError as e:
            raise DriverError("LG webOS support needs: pip install 'marquee[lg]' (Python 3.12+)") from e
        # The key the TV gave us last wins over one typed into the config: a TV that was reset or
        # updated issues a new key, and the old one would make it ask "Allow?" on every connect.
        return WebOsClient(self.host, key or self.load_credential("client_key") or self.client_key)

    def _remember_key(self, c) -> None:
        """Save the key the TV handed out (after its "Allow" prompt) so it never asks again."""
        key = getattr(c, "client_key", None)
        if not key or key == self.load_credential("client_key"):
            return
        try:
            self.save_credential("client_key", key)
            self.log.info("LG TV accepted Marquee; saved its key so it won't ask again")
        except DriverError as e:
            self.log.warning("couldn't save the LG TV's key, it will ask again next time: %s", e)

    async def pair_start(self):
        """Connect without a key; the TV shows an 'Allow' prompt. Stores the key it returns."""
        await self.stop()
        self._client = None
        c = self._make_client("")
        c.client_key = None
        try:
            await asyncio.wait_for(c.connect(), 60)
        except Exception as e:
            raise DriverError(f"pairing failed (accept the prompt on the TV within a minute): {e}") from e
        key = getattr(c, "client_key", None)
        try:
            await c.disconnect()
        except Exception:
            pass
        if not key:
            raise DriverError("the TV didn't return a key")
        self.save_credential("client_key", key)
        return {"done": True, "message": "LG TV paired."}

    async def _connect(self, quiet: bool = False):
        async with self._lock:
            c = self._client
            if c is not None and c.is_connected():
                return c
            if c is None:
                c = self._client = self._make_client()
                await c.register_state_update_callback(self._on_state)
            try:
                await asyncio.wait_for(c.connect(), 8)
            except Exception as e:
                self.update(online=False, power="off")
                if quiet:
                    return None
                raise DriverError(f"LG TV {self.host} not reachable (off, or Wake-on-LAN not enabled?)") from e
            self._remember_key(c)
            self.update(online=True)
            self._learn_mac()
            self._read_state(c)
            return c

    def _learn_mac(self) -> None:
        """Remember the TV's real MAC while it's on, so Wake-on-LAN doesn't depend on typing
        the right one (LG TVs have separate Ethernet and Wi-Fi MACs; only the active one wakes)."""
        mac = neighbor_mac(self.host)
        if not mac or mac == self.load_credential("mac"):
            return
        try:
            self.save_credential("mac", mac)
        except DriverError:
            return
        configured = (self.config.wake_on_lan or "").upper().replace("-", ":")
        if configured and configured != mac:
            self.log.warning("the TV's MAC is %s but Wake-on-LAN is set to %s; waking both", mac, configured)
        else:
            self.log.info("learned the TV's MAC for Wake-on-LAN: %s", mac)

    async def _on_state(self, *_args) -> None:
        if self._client is not None:
            self._read_state(self._client)

    def _read_state(self, c) -> None:
        st = getattr(c, "tv_state", c)  # aiowebostv >= 0.5 keeps state in tv_state
        is_on = bool(getattr(st, "is_on", False))
        app = getattr(st, "current_app_id", None)
        inp = None
        if app and app.startswith("com.webos.app.hdmi"):
            inp = "HDMI_" + app.rsplit("hdmi", 1)[-1]
        self.update(
            power="on" if is_on else "off",
            volume=getattr(st, "volume", None),
            muted=getattr(st, "muted", None),
            app=app,
            input=self.input_alias(inp) if inp else self.state.get("input"),
        )

    async def stop(self) -> None:
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:
                pass

    async def refresh(self) -> None:
        c = await self._connect(quiet=True)
        if c is not None:
            self._read_state(c)

    async def _call(self, fn):
        c = await self._connect()
        try:
            return await fn(c)
        except DriverError:
            raise
        except Exception as e:
            raise DriverError(f"LG TV: {e}") from e

    # -- commands ------------------------------------------------------------------

    async def cmd_power_on(self) -> None:
        # The DeviceManager sends the first Wake-on-LAN. The TV's network takes a few seconds
        # to come up and a TV in deep standby can miss a packet, so keep waking while we wait.
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.wake_timeout
        macs = self.wake_macs()
        while True:
            c = await self._connect(quiet=True)
            if c is not None:
                st = getattr(c, "tv_state", c)
                if not getattr(st, "is_on", False):
                    try:
                        await c.power_on()  # wakes from "screen off"/active standby
                    except Exception:
                        pass
                self.update(power="on")
                return
            if loop.time() >= deadline:
                raise DriverError(self._wake_failure(macs))
            if macs:
                try:
                    await wake_device(macs, self.host, self.opt("wol_broadcast", None))
                except DriverError as e:
                    self.log.warning("Wake-on-LAN: %s", e)
            await asyncio.sleep(1.5)

    def _wake_failure(self, macs: list[str]) -> str:
        if not macs:
            return ("LG TV is off and can only be turned on with Wake-on-LAN: add its MAC address under "
                    "Settings > this TV > Wake-on-LAN MAC (or turn the TV on once so Marquee can learn it)")
        return (f"LG TV didn't wake within {self.wake_timeout:g}s (Wake-on-LAN sent to {', '.join(macs)}). On the TV "
                "turn on Wake-on-LAN: 2025 models under Settings > Support > IP Control Settings > Wake On LAN, "
                "older ones under General > Devices > TV On With Mobile > Turn on via Wi-Fi. The MAC must be the "
                "one for the connection the TV uses (wired and Wi-Fi differ); Marquee learns the right one each "
                "time the TV is on")

    async def cmd_power_off(self) -> None:
        c = await self._connect(quiet=True)
        if c is None:
            self.update(power="off")
            return
        try:
            await c.power_off()
        except Exception as e:
            raise DriverError(f"LG TV: {e}") from e
        self.update(power="off")

    async def list_inputs(self) -> list[dict[str, str]]:
        """The TV's HDMI/AV inputs with the names given to them on the TV (only while it's on)."""
        c = await self._connect(quiet=True)
        if c is None:
            raise DriverError("the TV is off or not reachable")
        devs = await c.get_inputs() or []
        return [{"code": d["id"], "name": (d.get("label") or d["id"]).strip()} for d in devs if d.get("id")]

    async def cmd_set_input(self, input: str) -> None:
        code = self.resolve_input(input)
        await self._call(lambda c: c.set_input(code))
        self.update(input=input)

    async def cmd_volume_up(self) -> None:
        await self._call(lambda c: c.volume_up())

    async def cmd_volume_down(self) -> None:
        await self._call(lambda c: c.volume_down())

    def volume_range(self) -> dict[str, float] | None:
        return {"min": 0, "max": 100, "step": 1}

    async def cmd_set_volume(self, level: int) -> None:
        await self._call(lambda c: c.set_volume(int(level)))

    async def cmd_mute(self, on: bool = True) -> None:
        await self._call(lambda c: c.set_mute(bool(on)))

    async def cmd_mute_toggle(self) -> None:
        await self.cmd_mute(not self.state.get("muted"))

    async def cmd_launch_app(self, app: str) -> None:
        app_id = self.apps.get(app, app)
        await self._call(lambda c: c.launch_app(app_id))

    async def cmd_screen(self, on: bool = True) -> None:
        """Turn the panel off/on while audio keeps playing (music via eARC)."""
        await self._call(lambda c: c.set_screen_state(bool(on)))

    async def run_custom(self, command: str, **args):
        if command in BUTTONS:
            name = BUTTONS[command]
            return await self._call(lambda c: c.button(name))
        return await super().run_custom(command, **args)

    def extra_commands(self) -> list[str]:
        return list(BUTTONS)
