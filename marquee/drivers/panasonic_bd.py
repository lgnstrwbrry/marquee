"""Panasonic Blu-ray / UHD players (DP-UB820/824, UB9000/9004, UB420/424, DMP-BDT series)
over the player's HTTP control interface (``/WAN/dvdr/dvdr_ctrl.cgi``).

Protocol behaviour matches the Home Assistant ``panasonic_ub`` integration
(github.com/matteoraf/ha-panasonic_ub) and openHAB's ``panasonicbdp`` binding;
this is an independent implementation, not a copy of either.

Two modes:
  * **Authenticated** (stock firmware): needs the 32-character player key. Each
    authenticated request first fetches a nonce from ``/cgi-bin/get_nonce.cgi``
    and adds ``cAUTH_FORM`` (first characters of the key) and ``cAUTH_VALUE``
    (uppercase SHA-256 of key + nonce).
  * **Unauthenticated** (modified / "region-free" firmware): leave the key empty.

Player setup (UB820 etc.):
  * Player Settings > Network > Voice Control = On (enables the HTTP interface)
  * Player Settings > System > Quick Start = On (network stays up in standby);
    otherwise set ``wake_on_lan`` (and enable Remote Start) so Marquee can wake it.
  * Player and controller on the same subnet.

Config::

    - id: bluray
      type: panasonic_bd
      host: 192.168.1.86
      player_key: ${PANASONIC_PLAYER_KEY:-}   # empty = unauthenticated firmware
      wake_on_lan: "AA:BB:CC:DD:EE:FF"        # optional, for Eco Standby
"""

from __future__ import annotations

import asyncio
import hashlib
import time

import httpx

from .base import Driver, DriverError

USER_AGENT = "MEI-LAN-REMOTE-CALL"

# REVIEW status codes
STATUS = {"00": "stopped", "01": "tray_open", "02": "reverse", "05": "forward", "06": "slow_forward",
          "07": "off", "08": "playing", "09": "paused", "86": "slow_reverse"}
PLAYING_CODES = {"02", "05", "06", "08", "09", "86"}

# Marquee command -> player button (sent as cCMD_RC_<button>)
KEYS = {
    # transport
    "play": "PLAYBACK", "pause": "PAUSE", "stop": "STOP", "next": "SKIPFWD", "previous": "SKIPREV",
    "fast_forward": "CUE", "rewind": "REV", "skip_forward": "MNSKIP", "skip_backward": "MNBACK", "eject": "OP_CL",
    # navigation
    "up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT", "select": "SELECT", "back": "RETURN",
    "home": "MLTNAVI", "menu": "MENU", "popup_menu": "PUPMENU", "top_menu": "TITLE", "info": "DSPSEL",
    "playback_info": "PLAYBACKINFO", "clear": "CLEAR", "setup": "SETUP", "exit": "EXIT",
    # colour / number keys
    "red": "RED", "green": "GREEN", "yellow": "YELLOW", "blue": "BLUE", "dot": "SHARP",
    **{f"digit_{i}": f"D{i}" for i in range(10)},
    # features
    "audio": "AUDIOSEL", "subtitle": "TITLEONOFF", "closed_caption": "CLOSED_CAPTION",
    "hdr_mode": "HDR_PICTUREMODE", "picture_settings": "PICTURESETTINGS", "sound_effect": "SOUNDEFFECT",
    "high_clarity": "HIGHCLARITY", "netflix": "NETFLIX", "internet": "V_CAST", "mirroring": "MIRACAST",
    "skip_trailer": "SKIP_THE_TRAILER",
}
# Optimistic state after a button, until the next poll confirms it.
OPTIMISTIC = {"PLAYBACK": "08", "PAUSE": "09", "STOP": "00", "POWEROFF": "07"}


class PanasonicBDDriver(Driver):
    type_name = "panasonic_bd"
    description = "Panasonic Blu-ray / UHD players (UB820, UB9000, UB420, DMP-BDT) over IP"
    capabilities = frozenset({"power", "transport", "navigation", "now_playing"})
    options_schema = [
        {"key": "host", "label": "Host / IP", "type": "host", "required": True},
        {"key": "player_key", "label": "Player key", "type": "secret",
         "help": "32 characters, required by stock firmware. Leave empty for modified (unauthenticated) firmware."},
        {"key": "auth_form_length", "label": "Key prefix length (cAUTH_FORM)", "type": "select",
         "choices": ["2", "3", "auto"], "default": "2",
         "help": "2 = Home Assistant panasonic_ub behaviour. 'auto' = openHAB rule (2 if the key contains '2', else 3)."},
    ]
    setup_help = ("Player Settings > Network > Voice Control = On, and System > Quick Start = On "
                  "(or set the Wake-on-LAN MAC below for Eco Standby). Stock firmware needs the player key.")

    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.player_key = str(self.opt("player_key", "") or "")
        if self.player_key and len(self.player_key) != 32:
            raise DriverError(f"player_key must be 32 characters (got {len(self.player_key)})")
        mode = str(self.opt("auth_form_length", "2"))
        if mode == "auto":
            n = 2 if "2" in self.player_key else 3
        else:
            n = 3 if mode == "3" else 2
        self.auth_form = self.player_key[:n]
        self.url = f"http://{self.host}/WAN/dvdr/dvdr_ctrl.cgi"
        self.headers = {"User-Agent": USER_AGENT, "Connection": "keep-alive"}
        self.client = httpx.AsyncClient(timeout=4.0)
        self._lock = asyncio.Lock()

    async def stop(self) -> None:
        await self.client.aclose()

    # -- protocol ------------------------------------------------------------------

    async def _auth_fields(self) -> dict[str, str]:
        if not self.player_key:
            return {}
        try:
            r = await self.client.post(f"http://{self.host}/cgi-bin/get_nonce.cgi", data={"SID": "MARQUEE"},
                                       headers=self.headers, timeout=3.0)
            r.raise_for_status()
        except httpx.HTTPError as e:
            raise DriverError(f"Panasonic player: couldn't get a nonce ({e})") from e
        nonce = r.text.strip()
        if not nonce:
            raise DriverError("Panasonic player returned an empty nonce")
        value = hashlib.sha256((self.player_key + nonce).encode("utf-8")).hexdigest().upper()
        return {"cAUTH_FORM": self.auth_form, "cAUTH_VALUE": value}

    async def _send(self, code: str, auth: bool = True) -> str:
        """POST cCMD_<code>. Returns the response text."""
        fields = {f"cCMD_{code}.x": "100", f"cCMD_{code}.y": "100"}
        async with self._lock:
            try:
                if auth:
                    fields.update(await self._auth_fields())
                r = await self.client.post(self.url, data=fields, headers=self.headers)
            except httpx.HTTPError as e:
                self.update(online=False)
                raise DriverError(f"Panasonic player not reachable: {e}") from e
        if r.status_code != 200:
            self.update(online=False)
            raise DriverError(f"Panasonic player returned HTTP {r.status_code} (Voice Control on? correct key?)")
        self.update(online=True)
        text = r.text
        if text.startswith('52,"'):
            raise DriverError("Panasonic player rejected the command (check the player key / key prefix length)")
        return text

    @staticmethod
    def _field(text: str, index: int) -> str | None:
        """Responses look like '00, "", 1\\r\\n<data>'; fields are counted across
        the whole text split on commas (same indexing both integrations use)."""
        parts = text.split(",")
        return parts[index].strip() if len(parts) > index else None

    def _apply_status(self, code: str) -> None:
        status = STATUS.get(code, "unknown")
        self.update(
            power="off" if code == "07" else "on",
            player_status=status,
            media_state={"08": "playing", "09": "paused", "05": "playing", "02": "playing"}.get(code, "idle"),
        )
        if code not in PLAYING_CODES:
            self.update(media_title=None, media_position=None)

    async def button(self, name: str) -> None:
        await self._send(f"RC_{name}")
        if name in OPTIMISTIC:
            self._apply_status(OPTIMISTIC[name])

    # -- state ---------------------------------------------------------------------

    async def refresh(self) -> None:
        try:
            text = await self._send("REVIEW", auth=True)
        except DriverError:
            # Eco Standby: the network is down until woken, so unreachable means off.
            self.update(power="off", player_status="unreachable")
            raise
        code = self._field(text, 5)
        if code is None:
            raise DriverError(f"unexpected status reply: {text[:60]!r}")
        self._apply_status(code)
        if code in PLAYING_CODES:
            try:
                # PST works without authentication (one request instead of two).
                pos = int(self._field(await self._send("PST", auth=False), 3) or "")
                self.update(media_title="Disc", media_position=pos, media_duration=None, media_updated_at=time.time())
            except (DriverError, ValueError):
                pass

    # -- commands ---------------------------------------------------------------------

    async def cmd_power_on(self) -> None:
        # Wake-on-LAN (wake_on_lan option) is sent first by the DeviceManager.
        last: DriverError | None = None
        for attempt in range(3):
            try:
                await self.button("POWERON")
                self.update(power="on")
                return
            except DriverError as e:
                last = e
                await asyncio.sleep(2)
        raise last or DriverError("power on failed")

    async def cmd_power_off(self) -> None:
        await self.button("POWEROFF")

    async def cmd_power_toggle(self) -> None:
        await self.button("POWER")

    async def cmd_play_pause(self) -> None:
        await self.button("PAUSE" if self.state.get("player_status") == "playing" else "PLAYBACK")

    async def cmd_button(self, name: str) -> None:
        """Any Panasonic button code, e.g. SOUNDEFFECT, D1, MIRACAST"""
        name = name.upper().removeprefix("RC_")
        if not name.replace("_", "").isalnum():
            raise DriverError("invalid button name")
        await self.button(name)

    async def run_custom(self, command: str, **args):
        if command in KEYS:
            return await self.button(KEYS[command])
        return await super().run_custom(command, **args)

    def extra_commands(self) -> list[str]:
        return list(KEYS)
