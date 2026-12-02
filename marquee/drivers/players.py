"""Disc and media player drivers: Oppo UDP-20x (and Oppo-protocol clones), Kodi,
Android TV / Google TV (Nvidia Shield, Chromecast with Google TV, Google TV sets),
and Amazon Fire TV (ADB).

Apple TV, Roku, Zidoo and Panasonic Blu-ray have their own modules.
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import httpx

from .base import Driver, DriverError
from .transports import tcp_query

HOST = {"key": "host", "label": "Host / IP", "type": "host", "required": True}

# ---------------------------------------------------------------------------
# Oppo UDP-203/205 (TCP 23); also Magnetar, Reavon and other Oppo-protocol players
# ---------------------------------------------------------------------------

OPPO_KEYS = {
    "up": "NUP", "down": "NDN", "left": "NLT", "right": "NRT", "select": "SEL", "back": "RET",
    "home": "HOM", "menu": "MNU", "top_menu": "TTL", "setup": "SET", "info": "OSD", "play": "PLA",
    "pause": "PAU", "stop": "STP", "next": "NXT", "previous": "PRE", "fast_forward": "FWD", "rewind": "REV",
    "eject": "EJT", "audio": "AUD", "subtitle": "SUB", "red": "RED", "green": "GRN", "blue": "BLU", "yellow": "YLW",
}


def _hms(s: str) -> int | None:
    m = re.search(r"(\d+):(\d\d):(\d\d)", s)
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) if m else None


class OppoDriver(Driver):
    type_name = "oppo"
    description = "Oppo UDP-203/205 and Oppo-protocol players (Magnetar, Reavon); TCP 23"
    capabilities = frozenset({"power", "transport", "navigation", "now_playing"})
    options_schema = [HOST]
    setup_help = "Setup > Device Setup > Network Standby = On (so it can be powered on over IP)."

    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.port = int(self.opt("port", 23))
        self._lock = asyncio.Lock()

    async def _cmd(self, code: str) -> str:
        async with self._lock:
            try:
                reply = await tcp_query(self.host, self.port, f"#{code}\r".encode(),
                                        accept=lambda l: l.startswith("@OK") or l.startswith("@ER"), timeout=4)
            except DriverError:
                self.update(online=False, power="off")
                raise
        self.update(online=True)
        if reply.startswith("@ER"):
            raise DriverError(f"Oppo #{code}: {reply[4:] or 'error'}")
        return reply[3:].strip()

    async def refresh(self) -> None:
        on = (await self._cmd("QPW")).upper() == "ON"
        self.update(power="on" if on else "off")
        if not on:
            self.update(media_title=None)
            return
        try:
            st = (await self._cmd("QPL")).upper()
            playing = "PLAY" in st
            self.update(player_status=st.lower(), media_state="playing" if playing else ("paused" if "PAUSE" in st else "idle"))
            if playing or "PAUSE" in st:
                self.update(media_title="Disc", media_position=_hms(await self._cmd("QEL")),
                            media_duration=None, media_updated_at=time.time())
            else:
                self.update(media_title=None)
        except DriverError:
            pass

    async def cmd_power_on(self) -> None:
        await self._cmd("PON")
        self.update(power="on")

    async def cmd_power_off(self) -> None:
        await self._cmd("POF")
        self.update(power="off")

    async def cmd_play_pause(self) -> None:
        await self._cmd("PAU" if self.state.get("media_state") == "playing" else "PLA")

    async def cmd_raw(self, code: str) -> str:
        """Any Oppo code without '#', e.g. HDR (HDR mode) or QVR (firmware)"""
        return await self._cmd(code)

    async def run_custom(self, command: str, **args):
        if command in OPPO_KEYS:
            return await self._cmd(OPPO_KEYS[command])
        return await super().run_custom(command, **args)

    def extra_commands(self) -> list[str]:
        return list(OPPO_KEYS)


# ---------------------------------------------------------------------------
# Kodi (JSON-RPC over HTTP)
# ---------------------------------------------------------------------------

KODI_INPUT = {"up": "Input.Up", "down": "Input.Down", "left": "Input.Left", "right": "Input.Right",
              "select": "Input.Select", "back": "Input.Back", "home": "Input.Home", "menu": "Input.ContextMenu",
              "info": "Input.Info"}


class KodiDriver(Driver):
    type_name = "kodi"
    description = "Kodi (CoreELEC, LibreELEC, OSMC, Kodi on Shield/PC) via JSON-RPC"
    capabilities = frozenset({"power", "transport", "navigation", "volume", "mute", "keyboard", "now_playing"})
    options_schema = [HOST, {"key": "port", "label": "Web server port", "type": "int", "default": 8080},
                      {"key": "username", "label": "Username", "type": "string", "default": "kodi"},
                      {"key": "password", "label": "Password", "type": "secret"}]
    setup_help = "Kodi: Settings > Services > Control: allow remote control via HTTP (set a password)."

    def __init__(self, config) -> None:
        super().__init__(config)
        self.url = f"http://{self.opt('host')}:{int(self.opt('port', 8080))}/jsonrpc"
        pw = self.opt("password", None)
        auth = (str(self.opt("username", "kodi")), str(pw)) if pw else None
        self.client = httpx.AsyncClient(timeout=5, auth=auth)
        self._id = 0

    async def stop(self) -> None:
        await self.client.aclose()

    async def rpc(self, method: str, params: dict | None = None) -> Any:
        self._id += 1
        try:
            r = await self.client.post(self.url, json={"jsonrpc": "2.0", "id": self._id, "method": method, "params": params or {}})
            if r.status_code == 401:
                raise DriverError("Kodi rejected the username/password")
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            self.update(online=False, power="off")
            raise DriverError(f"Kodi not reachable: {e}") from e
        self.update(online=True, power="on")
        if "error" in data:
            raise DriverError(f"Kodi {method}: {data['error'].get('message')}")
        return data.get("result")

    async def _player(self) -> int | None:
        players = await self.rpc("Player.GetActivePlayers")
        return players[0]["playerid"] if players else None

    async def refresh(self) -> None:
        app = await self.rpc("Application.GetProperties", {"properties": ["volume", "muted"]})
        self.update(volume=app.get("volume"), muted=app.get("muted"))
        pid = await self._player()
        if pid is None:
            self.update(media_title=None, media_state="idle")
            return
        props = await self.rpc("Player.GetProperties", {"playerid": pid, "properties": ["time", "totaltime", "speed"]})
        item = (await self.rpc("Player.GetItem", {"playerid": pid, "properties": ["title", "showtitle", "season", "episode", "artist"]}) or {}).get("item", {})
        secs = lambda t: t["hours"] * 3600 + t["minutes"] * 60 + t["seconds"]  # noqa: E731
        sub = item.get("showtitle") or ", ".join(item.get("artist") or [])
        if item.get("season", -1) > 0:
            sub += f" · S{item['season']} E{item['episode']}"
        self.update(media_title=item.get("title") or item.get("label"), media_subtitle=sub or None, media_app="Kodi",
                    media_state="playing" if props.get("speed") else "paused",
                    media_position=secs(props["time"]), media_duration=secs(props["totaltime"]), media_updated_at=time.time())

    async def cmd_power_on(self) -> None:
        # Wake-on-LAN (set the MAC) is sent first by the DeviceManager.
        for _ in range(15):
            try:
                await self.rpc("JSONRPC.Ping")
                return
            except DriverError:
                await asyncio.sleep(2)
        raise DriverError("Kodi didn't come online (set Wake-on-LAN MAC)")

    async def cmd_power_off(self) -> None:
        await self.rpc(str(self.opt("power_off_method", "System.Suspend")))
        self.update(power="off")

    async def _pp(self, method: str, **extra) -> None:
        pid = await self._player()
        if pid is not None:
            await self.rpc(method, {"playerid": pid, **extra})

    async def cmd_play_pause(self) -> None:
        await self._pp("Player.PlayPause")

    async def cmd_stop(self) -> None:
        await self._pp("Player.Stop")

    async def cmd_skip_forward(self) -> None:
        await self._pp("Player.Seek", value={"step": "smallforward"})

    async def cmd_skip_backward(self) -> None:
        await self._pp("Player.Seek", value={"step": "smallbackward"})

    async def cmd_set_position(self, position: float) -> None:
        p = int(position)
        await self._pp("Player.Seek", value={"time": {"hours": p // 3600, "minutes": p % 3600 // 60, "seconds": p % 60, "milliseconds": 0}})

    async def cmd_volume_up(self) -> None:
        await self.rpc("Application.SetVolume", {"volume": "increment"})

    async def cmd_volume_down(self) -> None:
        await self.rpc("Application.SetVolume", {"volume": "decrement"})

    async def cmd_mute_toggle(self) -> None:
        await self.rpc("Application.SetMute", {"mute": "toggle"})

    async def cmd_text_send(self, text: str) -> None:
        await self.rpc("Input.SendText", {"text": str(text), "done": True})

    async def run_custom(self, command: str, **args):
        if command in KODI_INPUT:
            return await self.rpc(KODI_INPUT[command])
        return await super().run_custom(command, **args)

    def extra_commands(self) -> list[str]:
        return list(KODI_INPUT)


# ---------------------------------------------------------------------------
# Android TV / Google TV: Android TV Remote protocol v2 (androidtvremote2)
# ---------------------------------------------------------------------------

ATV_KEYS = {
    "up": "DPAD_UP", "down": "DPAD_DOWN", "left": "DPAD_LEFT", "right": "DPAD_RIGHT", "select": "DPAD_CENTER",
    "back": "BACK", "home": "HOME", "menu": "MENU", "info": "INFO", "play_pause": "MEDIA_PLAY_PAUSE",
    "play": "MEDIA_PLAY", "pause": "MEDIA_PAUSE", "stop": "MEDIA_STOP", "next": "MEDIA_NEXT",
    "previous": "MEDIA_PREVIOUS", "rewind": "MEDIA_REWIND", "fast_forward": "MEDIA_FAST_FORWARD",
    "volume_up": "VOLUME_UP", "volume_down": "VOLUME_DOWN", "mute_toggle": "VOLUME_MUTE",
    "channel_up": "CHANNEL_UP", "channel_down": "CHANNEL_DOWN", "guide": "GUIDE", "settings": "SETTINGS",
}
ATV_APPS = {"Netflix": "https://www.netflix.com/title", "YouTube": "https://www.youtube.com",
            "Disney+": "https://www.disneyplus.com", "Prime Video": "https://app.primevideo.com",
            "Plex": "com.plexapp.android", "Kodi": "org.xbmc.kodi", "Max": "https://play.max.com",
            "Apple TV": "https://tv.apple.com", "Spotify": "spotify://"}


class AndroidTVDriver(Driver):
    type_name = "androidtv"
    description = "Android TV / Google TV (Nvidia Shield, Chromecast with Google TV, Google TV sets)"
    capabilities = frozenset({"power", "transport", "navigation", "volume", "mute", "apps", "keyboard"})
    supports_pairing = True
    options_schema = [HOST, {"key": "apps", "label": "Apps", "type": "map",
                             "help": "name -> package name or app link (com.plexapp.android, https://www.netflix.com/title)"}]
    setup_help = "Save, press Pair and enter the code shown on the TV. Needs 'marquee[androidtv]'."

    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.apps_map = {**ATV_APPS, **dict(self.opt("apps", {}) or {})}
        self._remote = None

    def _make(self):
        try:
            from androidtvremote2 import AndroidTVRemote
        except ImportError as e:
            raise DriverError("Android TV support needs: pip install 'marquee[androidtv]'") from e
        p = self._store_path().parent
        return AndroidTVRemote("Marquee", str(p / "atv-cert.pem"), str(p / "atv-key.pem"), self.host)

    async def _connect(self):
        if self._remote is not None:
            return self._remote
        r = self._make()
        await r.async_generate_cert_if_missing()
        try:
            await asyncio.wait_for(r.async_connect(), 8)
        except Exception as e:
            self.update(online=False)
            name = type(e).__name__
            if "InvalidAuth" in name:
                raise DriverError("Android TV isn't paired yet: press Pair") from e
            raise DriverError(f"Android TV not reachable: {e or name}") from e
        r.add_is_on_updated_callback(lambda on: self.update(power="on" if on else "off"))
        r.add_current_app_updated_callback(lambda app: self.update(app=app))
        r.add_is_available_updated_callback(lambda ok: self.update(online=ok))
        r.keep_reconnecting()
        self._remote = r
        self.update(online=True, power="on" if r.is_on else "off", app=r.current_app)
        return r

    async def stop(self) -> None:
        if self._remote is not None:
            self._remote.disconnect()
            self._remote = None

    async def refresh(self) -> None:
        r = await self._connect()
        self.update(power="on" if r.is_on else "off", app=r.current_app)

    async def pair_start(self) -> dict[str, Any]:
        await self.stop()
        r = self._make()
        await r.async_generate_cert_if_missing()
        await r.async_start_pairing()
        self._pairing = r
        return {"needs_code": True, "message": "Enter the 6-character code shown on the TV."}

    async def pair_finish(self, code: str | None = None) -> dict[str, Any]:
        r = getattr(self, "_pairing", None)
        if r is None:
            raise DriverError("start pairing first")
        try:
            await r.async_finish_pairing(str(code or "").strip())
        except Exception as e:
            raise DriverError(f"pairing failed: {e}") from e
        finally:
            self._pairing = None
        return {"done": True, "message": "Android TV paired."}

    async def _key(self, key: str) -> None:
        (await self._connect()).send_key_command(key)

    async def cmd_power_on(self) -> None:
        r = await self._connect()
        if not r.is_on:
            r.send_key_command("POWER")
        self.update(power="on")

    async def cmd_power_off(self) -> None:
        r = await self._connect()
        if r.is_on:
            r.send_key_command("POWER")
        self.update(power="off")

    async def cmd_launch_app(self, app: str) -> None:
        (await self._connect()).send_launch_app_command(self.apps_map.get(app, app))

    async def cmd_text_send(self, text: str) -> None:
        (await self._connect()).send_text(str(text))

    async def apps(self) -> list[dict[str, str]]:
        return [{"id": v, "name": k} for k, v in sorted(self.apps_map.items())]

    async def run_custom(self, command: str, **args):
        if command in ATV_KEYS:
            return await self._key(ATV_KEYS[command])
        return await super().run_custom(command, **args)

    def extra_commands(self) -> list[str]:
        return list(ATV_KEYS)


# ---------------------------------------------------------------------------
# Amazon Fire TV (ADB over the network)
# ---------------------------------------------------------------------------

FIRE_KEYS = {"up": 19, "down": 20, "left": 21, "right": 22, "select": 23, "back": 4, "home": 3, "menu": 82,
             "play_pause": 85, "play": 126, "pause": 127, "stop": 86, "next": 87, "previous": 88,
             "rewind": 89, "fast_forward": 90, "volume_up": 24, "volume_down": 25, "mute_toggle": 164}
FIRE_APPS = {"Netflix": "com.netflix.ninja", "Prime Video": "com.amazon.firebat", "YouTube": "com.amazon.firetv.youtube",
             "Disney+": "com.disney.disneyplus", "Plex": "com.plexapp.android", "Kodi": "org.xbmc.kodi"}


class FireTVDriver(Driver):
    type_name = "firetv"
    description = "Amazon Fire TV / Fire TV Stick (ADB debugging over the network)"
    capabilities = frozenset({"power", "transport", "navigation", "apps", "keyboard"})
    supports_pairing = True
    options_schema = [HOST, {"key": "apps", "label": "Apps", "type": "map", "help": "name -> package name"}]
    setup_help = ("Fire TV: Settings > My Fire TV > Developer options > ADB debugging = On. "
                  "Save, press Pair and choose 'Always allow' on the TV. Needs 'marquee[firetv]'.")

    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.apps_map = {**FIRE_APPS, **dict(self.opt("apps", {}) or {})}
        self._dev = None
        self._lock = asyncio.Lock()

    def _signer(self):
        try:
            from adb_shell.auth.keygen import keygen
            from adb_shell.auth.sign_pythonrsa import PythonRSASigner
        except ImportError as e:
            raise DriverError("Fire TV support needs: pip install 'marquee[firetv]'") from e
        key = self._store_path().parent / "adbkey"
        pub = key.parent / "adbkey.pub"
        if not key.exists():
            keygen(str(key))  # writes adbkey and adbkey.pub
        return PythonRSASigner(pub.read_text(), key.read_text())

    async def _shell(self, cmd: str, auth_timeout: float = 10) -> str:
        async with self._lock:
            try:
                if self._dev is None:
                    from adb_shell.adb_device_async import AdbDeviceTcpAsync

                    dev = AdbDeviceTcpAsync(self.host, 5555, default_transport_timeout_s=8)
                    await dev.connect(rsa_keys=[self._signer()], auth_timeout_s=auth_timeout)
                    self._dev = dev
                out = await self._dev.shell(cmd)
            except DriverError:
                raise
            except Exception as e:
                self._dev = None
                self.update(online=False)
                raise DriverError(f"Fire TV: {e or type(e).__name__} (ADB debugging on? approved?)") from e
        self.update(online=True)
        return out or ""

    async def stop(self) -> None:
        if self._dev is not None:
            try:
                await self._dev.close()
            except Exception:
                pass
            self._dev = None

    async def pair_start(self) -> dict[str, Any]:
        await self.stop()
        await self._shell("echo ok", auth_timeout=60)
        return {"done": True, "message": "Fire TV connected. If asked on the TV, choose 'Always allow'."}

    async def refresh(self) -> None:
        out = await self._shell("dumpsys power | grep -m1 mWakefulness=")
        self.update(power="on" if "Awake" in out else "off")

    async def cmd_power_on(self) -> None:
        await self._shell("input keyevent 224")
        self.update(power="on")

    async def cmd_power_off(self) -> None:
        await self._shell("input keyevent 223")
        self.update(power="off")

    async def cmd_launch_app(self, app: str) -> None:
        pkg = self.apps_map.get(app, app)
        if not re.fullmatch(r"[\w.]+", pkg):
            raise DriverError(f"invalid package name: {pkg}")
        await self._shell(f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1")

    async def cmd_text_send(self, text: str) -> None:
        safe = re.sub(r"[^\w@.\-]", lambda m: "%s" if m.group(0) == " " else "", str(text))
        await self._shell(f"input text '{safe}'")

    async def apps(self) -> list[dict[str, str]]:
        return [{"id": v, "name": k} for k, v in sorted(self.apps_map.items())]

    async def run_custom(self, command: str, **args):
        if command in FIRE_KEYS:
            return await self._shell(f"input keyevent {FIRE_KEYS[command]}")
        return await super().run_custom(command, **args)

    def extra_commands(self) -> list[str]:
        return list(FIRE_KEYS)
