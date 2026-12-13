"""AV receiver / processor drivers: Yamaha (MusicCast YXC), Anthem (MRX/AVM), NAD.

Denon/Marantz are in denon.py; Integra/Onkyo/Pioneer in integra.py.
"""

from __future__ import annotations

import asyncio
import re

import httpx

from .base import Driver, DriverError
from .transports import tcp_query

HOST = {"key": "host", "label": "Host / IP", "type": "host", "required": True}
MAXVOL = {"key": "max_volume", "label": "Max volume (safety)", "type": "float"}


# ---------------------------------------------------------------------------
# Yamaha: Yamaha Extended Control (HTTP)
# ---------------------------------------------------------------------------


class YamahaDriver(Driver):
    type_name = "yamaha"
    description = "Yamaha AV receivers (MusicCast / Yamaha Extended Control HTTP API): RX-A, RX-V, CX-A"
    capabilities = frozenset({"power", "input", "volume", "mute"})
    options_schema = [HOST, {"key": "zone", "label": "Zone", "type": "select", "choices": ["main", "zone2", "zone3"],
                             "default": "main"}, {**MAXVOL, "help": "In Yamaha's raw volume units (see the app)"}]
    input_presets = {f"HDMI {i}": f"hdmi{i}" for i in range(1, 8)} | {"TV (ARC)": "tv", "AV 1": "av1", "Bluetooth": "bluetooth",
                                                                         "AirPlay": "airplay", "Spotify": "spotify", "Net radio": "net_radio", "Tuner": "tuner"}
    setup_help = "Setup > Network > Network Standby = On."

    def __init__(self, config) -> None:
        super().__init__(config)
        self.zone = str(self.opt("zone", "main"))
        self.base = f"http://{self.opt('host')}/YamahaExtendedControl/v1/{self.zone}"
        self.max_volume = self.opt("max_volume", None)
        self.client = httpx.AsyncClient(timeout=float(self.opt("timeout", 5)))

    async def stop(self) -> None:
        await self.client.aclose()

    async def _get(self, path: str, **params) -> dict:
        try:
            r = await self.client.get(f"{self.base}/{path}", params=params or None)
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            self.update(online=False)
            raise DriverError(f"Yamaha {path}: {e}") from e
        self.update(online=True)
        if data.get("response_code", 0) != 0:
            raise DriverError(f"Yamaha {path}: response code {data.get('response_code')}")
        return data

    async def refresh(self) -> None:
        s = await self._get("getStatus")
        db = (s.get("actual_volume") or {}).get("value")
        self.update(power="on" if s.get("power") == "on" else "off", volume=s.get("volume"), volume_db=db, volume_max=s.get("max_volume"),
                    muted=bool(s.get("mute")), input=self.input_alias(s.get("input")), sound_program=s.get("sound_program"))

    async def cmd_power_on(self) -> None:
        await self._get("setPower", power="on")
        self.update(power="on")

    async def cmd_power_off(self) -> None:
        await self._get("setPower", power="standby")
        self.update(power="off")

    async def cmd_set_input(self, input: str) -> None:
        await self._get("setInput", input=self.resolve_input(input))
        self.update(input=input)

    async def cmd_volume_up(self, steps: int = 1) -> None:
        await self._get("setVolume", volume="up", step=int(steps))

    async def cmd_volume_down(self, steps: int = 1) -> None:
        await self._get("setVolume", volume="down", step=int(steps))

    def volume_range(self) -> dict[str, float] | None:
        top = float(self.state.get("volume_max") or 161)
        if self.max_volume is not None:
            top = min(top, float(self.max_volume))
        return {"min": 0, "max": top, "step": 1}

    async def cmd_set_volume(self, level: int) -> None:
        level = int(level)
        if self.max_volume is not None:
            level = min(level, int(self.max_volume))
        await self._get("setVolume", volume=level)
        self.update(volume=level)

    async def cmd_mute(self, on: bool = True) -> None:
        await self._get("setMute", enable="true" if on else "false")
        self.update(muted=bool(on))

    async def cmd_mute_toggle(self) -> None:
        await self.cmd_mute(not self.state.get("muted"))

    async def cmd_sound_mode(self, mode: str) -> None:
        """Sound program, e.g. straight, surr_decoder, sci-fi, adventure, 2ch_stereo"""
        await self._get("setSoundProgram", program=mode)

    async def cmd_scene(self, scene: int) -> None:
        await self._get("recallScene", num=int(scene))


# ---------------------------------------------------------------------------
# Anthem: MRX / AVM / STR (TCP 14999, ';'-terminated)
# ---------------------------------------------------------------------------


class AnthemDriver(Driver):
    type_name = "anthem"
    description = "Anthem receivers/processors (MRX, AVM, STR; TCP 14999)"
    capabilities = frozenset({"power", "input", "volume", "mute"})
    options_schema = [HOST, {**MAXVOL, "help": "Max volume in dB, e.g. -10"},
                      {"key": "zone", "label": "Zone", "type": "select", "choices": ["1", "2"], "default": "1"}]
    input_presets = {f"Input {i}": str(i) for i in range(1, 13)}
    input_help = "Anthem input numbers (order in Setup > Inputs)"
    setup_help = "Setup > Network: enable 'IP control in standby'. Only one app can be connected at a time."

    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.port = int(self.opt("port", 14999))
        self.z = f"Z{self.opt('zone', '1')}"
        self.max_db = float(self.opt("max_volume", 0))
        self._lock = asyncio.Lock()

    async def _q(self, cmd: str) -> str:
        m = re.match(r"Z\d[A-Z]{3}|[A-Z]{3,}", cmd)
        prefix = m.group(0) if m else cmd.rstrip("?")
        async with self._lock:
            try:
                reply = await tcp_query(self.host, self.port, (cmd + ";").encode(), terminators=b";\r\n",
                                        accept=lambda l: (l.startswith(prefix) and "?" not in l) or l.startswith("!"), timeout=4)
            except DriverError:
                self.update(online=False)
                raise
        self.update(online=True)
        if reply.startswith("!"):
            raise DriverError(f"Anthem {cmd}: rejected ({reply})")
        return reply[len(prefix):]

    async def refresh(self) -> None:
        on = (await self._q(f"{self.z}POW?")) == "1"
        self.update(power="on" if on else "off")
        if on:
            try:
                self.update(volume=float(await self._q(f"{self.z}VOL?")),
                            muted=(await self._q(f"{self.z}MUT?")) == "1",
                            input=self.input_alias(await self._q(f"{self.z}INP?")))
            except (DriverError, ValueError):
                pass

    async def cmd_power_on(self) -> None:
        await self._q(f"{self.z}POW1")
        self.update(power="on")

    async def cmd_power_off(self) -> None:
        await self._q(f"{self.z}POW0")
        self.update(power="off")

    async def cmd_set_input(self, input: str) -> None:
        await self._q(f"{self.z}INP{self.resolve_input(input)}")
        self.update(input=input)

    def volume_range(self) -> dict[str, float] | None:
        return {"min": -80.0, "max": self.max_db, "step": 0.5}

    async def cmd_set_volume(self, level: float) -> None:
        db = max(-90.0, min(float(level), self.max_db))
        await self._q(f"{self.z}VOL{db:+.1f}")
        self.update(volume=db)

    async def _step(self, delta: float) -> None:
        if self.state.get("volume") is None:
            self.update(volume=float(await self._q(f"{self.z}VOL?")))
        await self.cmd_set_volume(self.state["volume"] + delta)

    async def cmd_volume_up(self) -> None:
        await self._step(0.5)

    async def cmd_volume_down(self) -> None:
        await self._step(-0.5)

    async def cmd_mute(self, on: bool = True) -> None:
        await self._q(f"{self.z}MUT{1 if on else 0}")
        self.update(muted=bool(on))

    async def cmd_mute_toggle(self) -> None:
        await self.cmd_mute(not self.state.get("muted"))

    async def cmd_raw(self, command: str) -> str:
        """Any Anthem command without ';', e.g. Z1ALM3"""
        return await self._q(command)


# ---------------------------------------------------------------------------
# NAD: telnet (TCP 23), "Main.Power=On"
# ---------------------------------------------------------------------------


class NADDriver(Driver):
    type_name = "nad"
    description = "NAD receivers/amps with IP control (T 758, T 778, M10, C 658...; telnet 23)"
    capabilities = frozenset({"power", "input", "volume", "mute"})
    options_schema = [HOST, {**MAXVOL, "help": "Max volume in dB, e.g. -10"}]
    input_presets = {f"Source {i}": str(i) for i in range(1, 11)}
    setup_help = "Enable network standby / IP control in the NAD settings."

    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.port = int(self.opt("port", 23))
        self.max_db = float(self.opt("max_volume", 0))
        self._lock = asyncio.Lock()

    async def _q(self, item: str, op: str) -> str:
        key = f"Main.{item}"
        async with self._lock:
            try:
                reply = await tcp_query(self.host, self.port, f"\r{key}{op}\r".encode(),
                                        accept=lambda l: l.startswith(key + "="), timeout=4)
            except DriverError:
                self.update(online=False)
                raise
        self.update(online=True)
        return reply.split("=", 1)[1]

    async def refresh(self) -> None:
        on = (await self._q("Power", "?")).lower() == "on"
        self.update(power="on" if on else "off")
        if on:
            try:
                self.update(volume=float(await self._q("Volume", "?")),
                            muted=(await self._q("Mute", "?")).lower() == "on",
                            input=self.input_alias(await self._q("Source", "?")))
            except (DriverError, ValueError):
                pass

    async def cmd_power_on(self) -> None:
        await self._q("Power", "=On")
        self.update(power="on")

    async def cmd_power_off(self) -> None:
        await self._q("Power", "=Off")
        self.update(power="off")

    async def cmd_set_input(self, input: str) -> None:
        await self._q("Source", "=" + self.resolve_input(input))
        self.update(input=input)

    async def cmd_volume_up(self) -> None:
        self.update(volume=float(await self._q("Volume", "+")))

    async def cmd_volume_down(self) -> None:
        self.update(volume=float(await self._q("Volume", "-")))

    def volume_range(self) -> dict[str, float] | None:
        return {"min": -80.0, "max": self.max_db, "step": 0.5}

    async def cmd_set_volume(self, level: float) -> None:
        db = min(float(level), self.max_db)
        self.update(volume=float(await self._q("Volume", f"={db:g}")))

    async def cmd_mute(self, on: bool = True) -> None:
        await self._q("Mute", "=On" if on else "=Off")
        self.update(muted=bool(on))

    async def cmd_mute_toggle(self) -> None:
        await self.cmd_mute(not self.state.get("muted"))
