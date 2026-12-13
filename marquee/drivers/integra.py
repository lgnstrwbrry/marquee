"""Integra / Onkyo / Pioneer (2016+) receivers over eISCP (TCP 60128).

Enable on the receiver: Setup > Hardware > Network > Network Standby = On
(otherwise it can't be powered on over the network).

Each ISCP message (``!1PWR01``) is wrapped in a 16-byte binary header. The
receiver pushes changes (front-panel knob, other apps), so one persistent
connection is kept open.

Volume: ``MVL`` is hex. Most current models count in 0.5 dB steps, so the raw
value 0-200 maps to the displayed 0.0-100.0 (``volume_resolution: 200``). If
``set_volume 40`` shows 20 on the front panel, set ``volume_resolution: 100``.

Config::

    - id: avr
      type: integra
      host: 192.168.1.60
      max_volume: 70
      inputs:           # friendly name -> SLI code
        appletv: "11"   # STRM BOX
        zidoo: "10"     # BD/DVD
        tv: "12"        # TV (eARC/ARC)
      hdmi_outputs: {main: "01", sub: "02", both: "03"}
"""

from __future__ import annotations

import asyncio
import html
import re
import struct

from .base import Driver, DriverError

HEADER = struct.Struct(">4sIIB3x")  # "ISCP", header size, data size, version


def encode(message: str) -> bytes:
    data = f"!1{message}\r".encode("latin-1")
    return HEADER.pack(b"ISCP", HEADER.size, len(data), 1) + data


_SELECTOR = re.compile(r"<selector\b([^>]*)/?>", re.I)
_ATTR = re.compile(r'(\w+)\s*=\s*"([^"]*)"')


def parse_selectors(xml: str) -> list[dict[str, str]]:
    """Inputs from an NRI reply: <selector id="10" value="1" name="Apple TV" .../>.
    (A regex, not an XML parser: no entity tricks, and odd firmware XML still works.)"""
    out = []
    for m in _SELECTOR.finditer(xml or ""):
        a = dict(_ATTR.findall(m.group(1)))
        if a.get("id") and a.get("value", "1") != "0":
            out.append({"code": a["id"].upper(), "name": html.unescape(a.get("name") or a["id"]).strip()})
    return out


async def read_message(reader: asyncio.StreamReader) -> str:
    head = await reader.readexactly(HEADER.size)
    magic, hsize, dsize, _ = HEADER.unpack(head)
    if magic != b"ISCP":
        raise DriverError("bad eISCP header")
    if hsize > HEADER.size:
        await reader.readexactly(hsize - HEADER.size)
    data = (await reader.readexactly(dsize)).decode("latin-1", "replace")
    data = data.rstrip("\x1a\r\n\x00")
    return data[2:] if data.startswith("!1") else data


class IntegraDriver(Driver):
    type_name = "integra"
    description = "Integra / Onkyo / Pioneer receivers (eISCP, TCP 60128)"
    capabilities = frozenset({"power", "input", "volume", "mute"})
    options_schema = [{'key': 'host', 'label': 'Host / IP', 'type': 'host', 'required': True}, {'key': 'port', 'label': 'Port', 'type': 'int', 'default': 60128}, {'key': 'max_volume', 'label': 'Max volume (safety)', 'type': 'float', 'default': 100}, {'key': 'volume_resolution', 'label': 'Volume resolution', 'type': 'select', 'choices': ['200', '100', '80', '50'], 'default': '200', 'help': '200 = 0.5 dB steps. Use 100 if levels show at half.'}, {'key': 'hdmi_outputs', 'label': 'HDMI output codes', 'type': 'map', 'help': 'name -> HDO code (main 01, sub 02, both 03)'}]
    input_presets = {'BD/DVD': '10', 'CBL/SAT': '01', 'GAME': '02', 'STRM BOX': '11', 'PC': '05', 'AUX': '03', 'TV (eARC)': '12', 'CD': '23', 'PHONO': '22', 'FM': '24', 'NET': '2B', 'BLUETOOTH': '2E', 'USB': '29'}
    input_help = 'Integra/Onkyo SLI codes'
    setup_help = 'Setup > Hardware > Network > Network Standby = On.'


    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.port = int(self.opt("port", 60128))
        self.resolution = float(self.opt("volume_resolution", 200))
        self.max_volume = float(self.opt("max_volume", 100))
        self.hdmi_outputs = {str(k): str(v) for k, v in (self.opt("hdmi_outputs", {}) or {}).items()} or {
            "main": "01", "sub": "02", "both": "03",
        }
        self._writer: asyncio.StreamWriter | None = None
        self._task: asyncio.Task | None = None
        self._connected = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self._closing = False
        self._nri: asyncio.Future | None = None

    # -- connection --------------------------------------------------------------

    async def start(self) -> None:
        self._closing = False
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name=f"eiscp:{self.id}")

    async def stop(self) -> None:
        self._closing = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        if self._writer:
            self._writer.close()

    async def _run(self) -> None:
        backoff = 1.0
        while not self._closing:
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), 5)
            except (OSError, asyncio.TimeoutError):
                self.update(online=False)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30)
                continue
            backoff = 1.0
            self._writer = writer
            self._connected.set()
            self.update(online=True)
            try:
                while True:
                    self._handle(await read_message(reader))
            except (asyncio.IncompleteReadError, OSError, DriverError) as e:
                self.log.info("eISCP connection closed: %s", type(e).__name__)
            finally:
                self._connected.clear()
                self._writer = None
                writer.close()
                self.update(online=False)
            await asyncio.sleep(1)

    async def send(self, message: str) -> None:
        if self._task is None:
            await self.start()
        try:
            await asyncio.wait_for(self._connected.wait(), 5)
        except asyncio.TimeoutError as e:
            raise DriverError(f"receiver {self.host}:{self.port} not connected (Network Standby on?)") from e
        async with self._send_lock:
            if not self._writer:
                raise DriverError("receiver disconnected")
            self._writer.write(encode(message))
            await self._writer.drain()
            await asyncio.sleep(0.06)  # spec: >= 50 ms between messages

    # -- incoming ------------------------------------------------------------------

    def _handle(self, msg: str) -> None:
        cmd, val = msg[:3], msg[3:]
        if val in ("N/A", "QSTN"):
            return
        if cmd == "NRI":
            if self._nri is not None and not self._nri.done():
                self._nri.set_result(val)
            return
        if cmd == "PWR":
            self.update(power="on" if val == "01" else "off")
        elif cmd == "MVL":
            try:
                self.update(volume=self._to_display(int(val, 16)))
            except ValueError:
                pass
        elif cmd == "AMT":
            self.update(muted=val == "01")
        elif cmd == "SLI":
            self.update(input=self.input_alias(val))
        elif cmd == "LMD":
            self.update(listening_mode=val)
        elif cmd == "HDO":
            rev = {v: k for k, v in self.hdmi_outputs.items()}
            self.update(hdmi_output=rev.get(val, val))

    def _to_display(self, raw: int) -> float:
        return round(raw * 100.0 / self.resolution * 2) / 2

    def _to_raw(self, level: float) -> int:
        return int(round(level * self.resolution / 100.0))

    async def refresh(self) -> None:
        if not self._connected.is_set():
            await self.start()
        for q in ("PWRQSTN", "MVLQSTN", "AMTQSTN", "SLIQSTN", "LMDQSTN", "HDOQSTN"):
            await self.send(q)

    async def list_inputs(self) -> list[dict[str, str]]:
        """The receiver's own input list (NRI), with the names set on it, enabled inputs only."""
        self._nri = asyncio.get_running_loop().create_future()
        try:
            await self.send("NRIQSTN")
            xml = await asyncio.wait_for(self._nri, 5)
        finally:
            self._nri = None
        return parse_selectors(xml)

    # -- commands ------------------------------------------------------------------

    async def cmd_power_on(self) -> None:
        await self.send("PWR01")
        self.update(power="on")

    async def cmd_power_off(self) -> None:
        await self.send("PWR00")
        self.update(power="off")

    async def cmd_set_input(self, input: str) -> None:
        code = self.resolve_input(input)
        await self.send(f"SLI{code}")
        self.update(input=self.input_alias(code))

    async def cmd_volume_up(self, steps: int = 1) -> None:
        for _ in range(max(1, int(steps))):
            await self.send("MVLUP")

    async def cmd_volume_down(self, steps: int = 1) -> None:
        for _ in range(max(1, int(steps))):
            await self.send("MVLDOWN")

    async def cmd_set_volume(self, level: float) -> None:
        level = max(0.0, min(float(level), self.max_volume))
        await self.send(f"MVL{self._to_raw(level):02X}")
        self.update(volume=self._to_display(self._to_raw(level)))

    async def cmd_mute(self, on: bool = True) -> None:
        await self.send("AMT01" if on else "AMT00")
        self.update(muted=bool(on))

    async def cmd_mute_toggle(self) -> None:
        await self.send("AMTTG")

    def volume_range(self) -> dict[str, float] | None:
        return {"min": 0, "max": self.max_volume, "step": 0.5 if self.resolution >= 200 else 1}

    def arg_choices(self, command: str, arg: str) -> list[str] | None:
        if command == "hdmi_output":
            return list(self.hdmi_outputs)
        return super().arg_choices(command, arg)

    async def cmd_hdmi_output(self, output: str) -> None:
        """main / sub / both (codes configurable with ``hdmi_outputs``)."""
        await self.send("HDO" + self.hdmi_outputs.get(output, output))
        self.update(hdmi_output=output)

    async def cmd_listening_mode(self, mode: str) -> None:
        """LMD code (e.g. 00 stereo, 01 direct, 11 pure audio) or MOVIE / MUSIC / GAME."""
        await self.send("LMD" + mode.upper())

    async def cmd_raw(self, command: str) -> None:
        """Any ISCP command without the !1 prefix, e.g. ``DIM02``."""
        await self.send(command)
