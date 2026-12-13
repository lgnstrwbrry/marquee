"""TV drivers: Samsung (Tizen 2016+), Sony Bravia (REST + IRCC).

LG webOS is in webos.py; Roku TVs (TCL, Hisense...) use roku.py; Google TV /
Android TV sets (Sony, TCL, Hisense, Philips) can use androidtv in players.py.
"""

from __future__ import annotations

import asyncio
import base64
import json
import ssl
import time
from typing import Any

import httpx

from .base import Driver, DriverError

HOST = {"key": "host", "label": "Host / IP", "type": "host", "required": True}

# ---------------------------------------------------------------------------
# Samsung Tizen: WebSocket remote API (wss 8002) + REST status (8001)
# ---------------------------------------------------------------------------

SAMSUNG_KEYS = {
    "up": "KEY_UP", "down": "KEY_DOWN", "left": "KEY_LEFT", "right": "KEY_RIGHT", "select": "KEY_ENTER",
    "back": "KEY_RETURN", "home": "KEY_HOME", "menu": "KEY_MENU", "info": "KEY_INFO", "exit": "KEY_EXIT",
    "volume_up": "KEY_VOLUP", "volume_down": "KEY_VOLDOWN", "mute_toggle": "KEY_MUTE",
    "play": "KEY_PLAY", "pause": "KEY_PAUSE", "stop": "KEY_STOP", "rewind": "KEY_REWIND", "fast_forward": "KEY_FF",
    "channel_up": "KEY_CHUP", "channel_down": "KEY_CHDOWN", "source": "KEY_SOURCE", "guide": "KEY_GUIDE",
}


class SamsungTVDriver(Driver):
    type_name = "samsung"
    description = "Samsung Smart TVs (Tizen 2016+, incl. QN/S90/S95 OLED, The Frame)"
    capabilities = frozenset({"power", "input", "volume", "mute", "navigation", "transport", "apps"})
    supports_pairing = True
    options_schema = [HOST, {"key": "token", "label": "Token", "type": "secret", "help": "Normally filled in by Pair"},
                      {"key": "apps", "label": "Apps", "type": "map", "help": "name -> Tizen app id (Netflix 3201907018807)"}]
    input_presets = {"HDMI 1": "KEY_HDMI1", "HDMI 2": "KEY_HDMI2", "HDMI 3": "KEY_HDMI3", "HDMI 4": "KEY_HDMI4"}
    input_help = "Samsung input key codes"
    setup_help = ("Save, press Pair and allow 'Marquee' on the TV. Set the Wake-on-LAN MAC below "
                  "(Settings > General > Network > Expert Settings > Power On with Mobile = On).")

    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.apps_map = dict(self.opt("apps", {}) or {})
        self.client = httpx.AsyncClient(timeout=3)
        self._lock = asyncio.Lock()

    def _token(self) -> str | None:
        return self.opt("token", None) or self.load_credential("token")

    async def stop(self) -> None:
        await self.client.aclose()

    async def _ws(self, payloads: list[dict], wait_token: float = 0):
        try:
            import websockets
        except ImportError as e:  # installed with uvicorn[standard]
            raise DriverError("Samsung support needs the 'websockets' package") from e
        name = base64.b64encode(b"Marquee").decode()
        url = f"wss://{self.host}:8002/api/v2/channels/samsung.remote.control?name={name}"
        if tok := self._token():
            url += f"&token={tok}"
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # the TV uses a self-signed certificate
        async with self._lock:
            try:
                async with websockets.connect(url, ssl=ctx, open_timeout=6, close_timeout=2) as ws:
                    deadline = asyncio.get_running_loop().time() + (wait_token or 6)
                    while True:  # wait for ms.channel.connect (TV may show an allow prompt)
                        msg = json.loads(await asyncio.wait_for(ws.recv(), max(0.1, deadline - asyncio.get_running_loop().time())))
                        if msg.get("event") == "ms.channel.connect":
                            if tok := (msg.get("data") or {}).get("token"):
                                self.save_credential("token", tok)
                            break
                        if msg.get("event") == "ms.channel.unauthorized":
                            raise DriverError("Samsung TV refused the connection: press Pair and allow Marquee on the TV")
                    for p in payloads:
                        await ws.send(json.dumps(p))
                        await asyncio.sleep(0.15)
            except DriverError:
                raise
            except Exception as e:
                self.update(online=False)
                raise DriverError(f"Samsung TV not reachable: {e}") from e
        self.update(online=True)

    @staticmethod
    def _key(key: str) -> dict:
        return {"method": "ms.remote.control", "params": {"Cmd": "Click", "DataOfCmd": key, "Option": "false",
                                                          "TypeOfRemote": "SendRemoteKey"}}

    async def key(self, key: str) -> None:
        await self._ws([self._key(key)])

    async def refresh(self) -> None:
        try:
            r = await self.client.get(f"http://{self.host}:8001/api/v2/")
            dev = r.json().get("device", {})
            self.update(online=True, power="on" if dev.get("PowerState", "on") == "on" else "off")
        except (httpx.HTTPError, ValueError):
            self.update(online=False, power="off")

    async def pair_start(self) -> dict[str, Any]:
        await self._ws([], wait_token=30)
        return {"done": True, "message": "Paired with the Samsung TV."}

    async def cmd_power_on(self) -> None:
        # Wake-on-LAN is sent first by the DeviceManager; the TV needs a few seconds.
        for _ in range(10):
            await self.refresh()
            if self.state.get("power") == "on":
                return
            await asyncio.sleep(1.5)
        raise DriverError("Samsung TV didn't wake (check the Wake-on-LAN MAC and 'Power On with Mobile')")

    async def cmd_power_off(self) -> None:
        await self.refresh()
        if self.state.get("power") == "on":
            await self.key("KEY_POWER")
        self.update(power="off")

    async def cmd_set_input(self, input: str) -> None:
        await self.key(self.resolve_input(input))
        self.update(input=input)

    async def cmd_launch_app(self, app: str) -> None:
        app_id = self.apps_map.get(app, app)
        await self._ws([{"method": "ms.channel.emit", "params": {
            "event": "ed.apps.launch", "to": "host", "data": {"appId": app_id, "action_type": "DEEP_LINK"}}}])

    async def cmd_key(self, key: str) -> None:
        """Any Samsung key, e.g. KEY_AMBIENT"""
        await self.key(key)

    async def apps(self) -> list[dict[str, str]]:
        return [{"id": v, "name": k} for k, v in self.apps_map.items()]

    async def run_custom(self, command: str, **args):
        if command in SAMSUNG_KEYS:
            return await self.key(SAMSUNG_KEYS[command])
        return await super().run_custom(command, **args)

    def extra_commands(self) -> list[str]:
        return list(SAMSUNG_KEYS)


# ---------------------------------------------------------------------------
# Sony Bravia: REST API (JSON-RPC) + IRCC, Pre-Shared Key auth
# ---------------------------------------------------------------------------

IRCC_NAMES = {
    "up": "Up", "down": "Down", "left": "Left", "right": "Right", "select": "Confirm", "back": "Return",
    "home": "Home", "menu": "ActionMenu", "info": "Display", "play": "Play", "pause": "Pause", "stop": "Stop",
    "rewind": "Rewind", "fast_forward": "Forward", "next": "Next", "previous": "Prev", "guide": "GGuide",
}
IRCC_FALLBACK = {  # widely published codes, used until the TV reports its own list
    "Up": "AAAAAQAAAAEAAAB0Aw==", "Down": "AAAAAQAAAAEAAAB1Aw==", "Left": "AAAAAQAAAAEAAAA0Aw==",
    "Right": "AAAAAQAAAAEAAAAzAw==", "Confirm": "AAAAAQAAAAEAAABlAw==", "Return": "AAAAAgAAAJcAAAAjAw==",
    "Home": "AAAAAQAAAAEAAABgAw==", "Play": "AAAAAgAAAJcAAAAaAw==", "Pause": "AAAAAgAAAJcAAAAZAw==",
}


class BraviaDriver(Driver):
    type_name = "sony_bravia"
    description = "Sony Bravia TVs (REST API + IRCC, Pre-Shared Key)"
    capabilities = frozenset({"power", "input", "volume", "mute", "navigation", "transport", "apps"})
    options_schema = [HOST, {"key": "psk", "label": "Pre-Shared Key", "type": "secret", "required": True,
                             "help": "Settings > Network > Home network > IP control > Pre-Shared Key"}]
    input_presets = {f"HDMI {i}": f"extInput:hdmi?port={i}" for i in range(1, 5)}
    setup_help = ("TV: Network > Home network > IP control: Authentication = Normal and Pre-Shared Key, "
                  "set the key; enable Remote start.")

    def __init__(self, config) -> None:
        super().__init__(config)
        self.base = f"http://{self.opt('host')}/sony"
        self.client = httpx.AsyncClient(timeout=5, headers={"X-Auth-PSK": str(self.opt("psk", "") or "")})
        self._ircc: dict[str, str] = dict(IRCC_FALLBACK)
        self._ircc_loaded = False

    async def stop(self) -> None:
        await self.client.aclose()

    async def _rpc(self, service: str, method: str, params: list | None = None, version: str = "1.0") -> Any:
        body = {"method": method, "id": 1, "params": params or [], "version": version}
        try:
            r = await self.client.post(f"{self.base}/{service}", json=body)
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            self.update(online=False)
            raise DriverError(f"Bravia {method}: {e}") from e
        self.update(online=True)
        if "error" in data:
            code, msg = (data["error"] + [None, None])[:2]
            if code in (401, 403):
                raise DriverError("Bravia rejected the Pre-Shared Key")
            raise DriverError(f"Bravia {method}: {msg or code}")
        return (data.get("result") or [None])[0]

    async def _ircc_send(self, name: str) -> None:
        if not self._ircc_loaded:
            try:
                # result[1] holds the [{name, value}] code list
                r = await self.client.post(f"{self.base}/system", json={"method": "getRemoteControllerInfo", "id": 1,
                                                                         "params": [], "version": "1.0"})
                codes = r.json().get("result", [None, []])[1]
                self._ircc.update({c["name"]: c["value"] for c in codes})
                self._ircc_loaded = True
            except (DriverError, httpx.HTTPError, ValueError, IndexError, KeyError, TypeError):
                pass
        code = self._ircc.get(name)
        if not code:
            raise DriverError(f"Bravia has no IRCC code '{name}'")
        xml = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
               's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
               '<u:X_SendIRCC xmlns:u="urn:schemas-sony-com:service:IRCC:1">'
               f"<IRCCCode>{code}</IRCCCode></u:X_SendIRCC></s:Body></s:Envelope>")
        try:
            r = await self.client.post(f"{self.base}/IRCC", content=xml, headers={
                "SOAPACTION": '"urn:schemas-sony-com:service:IRCC:1#X_SendIRCC"', "Content-Type": "text/xml; charset=UTF-8"})
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise DriverError(f"Bravia IRCC {name}: {e}") from e

    async def refresh(self) -> None:
        st = await self._rpc("system", "getPowerStatus")
        on = (st or {}).get("status") == "active"
        self.update(power="on" if on else "off")
        if on:
            try:
                vols = await self._rpc("audio", "getVolumeInformation")
                spk = next((v for v in vols or [] if v.get("target") in ("speaker", "")), (vols or [{}])[0])
                self.update(volume=spk.get("volume"), muted=spk.get("mute"))
                playing = await self._rpc("avContent", "getPlayingContentInfo")
                self.update(input=self.input_alias((playing or {}).get("uri")))
            except DriverError:
                pass

    async def cmd_power_on(self) -> None:
        await self._rpc("system", "setPowerStatus", [{"status": True}])
        self.update(power="on")

    async def cmd_power_off(self) -> None:
        await self._rpc("system", "setPowerStatus", [{"status": False}])
        self.update(power="off")

    async def list_inputs(self) -> list[dict[str, str]]:
        """External inputs with the labels set on the TV."""
        res = await self._rpc("avContent", "getCurrentExternalInputsStatus", [], version="1.1") or []
        return [{"code": i["uri"], "name": (i.get("label") or i.get("title") or i["uri"]).strip()}
                for i in res if i.get("uri")]

    async def cmd_set_input(self, input: str) -> None:
        await self._rpc("avContent", "setPlayContent", [{"uri": self.resolve_input(input)}])
        self.update(input=input)

    async def cmd_volume_up(self) -> None:
        await self._rpc("audio", "setAudioVolume", [{"target": "speaker", "volume": "+1"}])

    async def cmd_volume_down(self) -> None:
        await self._rpc("audio", "setAudioVolume", [{"target": "speaker", "volume": "-1"}])

    def volume_range(self) -> dict[str, float] | None:
        return {"min": 0, "max": 100, "step": 1}

    async def cmd_set_volume(self, level: int) -> None:
        await self._rpc("audio", "setAudioVolume", [{"target": "speaker", "volume": str(int(level))}])
        self.update(volume=int(level))

    async def cmd_mute(self, on: bool = True) -> None:
        await self._rpc("audio", "setAudioMute", [{"status": bool(on)}])
        self.update(muted=bool(on))

    async def cmd_mute_toggle(self) -> None:
        await self.cmd_mute(not self.state.get("muted"))

    async def apps(self) -> list[dict[str, str]]:
        try:
            lst = await self._rpc("appControl", "getApplicationList")
        except DriverError:
            return []
        return sorted(({"id": a["uri"], "name": a["title"]} for a in lst or []), key=lambda a: a["name"].lower())

    async def cmd_launch_app(self, app: str) -> None:
        uri = app
        if "://" not in app:
            match = next((a for a in await self.apps() if a["name"].lower() == app.lower()), None)
            if not match:
                raise DriverError(f"Bravia: no app named '{app}'")
            uri = match["id"]
        await self._rpc("appControl", "setActiveApp", [{"uri": uri}])

    async def cmd_ircc(self, name: str) -> None:
        """Any IRCC button name the TV reports, e.g. Netflix, Input, PictureMode"""
        await self._ircc_send(name)

    async def run_custom(self, command: str, **args):
        if command in IRCC_NAMES:
            return await self._ircc_send(IRCC_NAMES[command])
        return await super().run_custom(command, **args)

    def extra_commands(self) -> list[str]:
        return list(IRCC_NAMES)
