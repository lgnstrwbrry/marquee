"""JVC D-ILA projectors (DLA-X/RS/NX/NZ series) over LAN or RS-232.

LAN (recommended): TCP 20554. The projector sends ``PJ_OK``, we answer
``PJREQ`` (or ``PJREQ_<password>`` on models with a network password), it
answers ``PJACK``, then binary commands follow. Unlike IR, this reports
warm-up and cool-down, so activities can wait for the picture properly.

On the projector, set ECO Mode = Off (otherwise the LAN port sleeps in standby)
and give it a static IP / DHCP reservation.

RS-232 via an IP-to-serial bridge: set ``transport: serial`` (19200 8N1; no
handshake). Point ``host``/``port`` at the bridge.

Config::

    - id: projector
      type: jvc
      host: 192.168.1.50
      inputs: {hdmi1: "6", hdmi2: "7"}
"""

from __future__ import annotations

import asyncio

from .base import Driver, DriverError

HDR_OP, HDR_REF, HDR_RESP, HDR_ACK = 0x21, 0x3F, 0x40, 0x06
UNIT = b"\x89\x01"
END = b"\x0a"

POWER = {"0": "off", "1": "on", "2": "cooling", "3": "warming", "4": "error"}

# Remote-control emulation codes (RC + 4 hex chars), from JVC's IR key table.
RC_KEYS = {
    "menu": "732E", "up": "7301", "down": "7302", "left": "7336", "right": "7334",
    "select": "732F", "back": "7303", "info": "7374", "hide": "731D",
}

PICTURE_MODES = {
    "film": "00", "cinema": "01", "animation": "02", "natural": "03", "hdr10": "04",
    "thx": "06", "user1": "0C", "user2": "0D", "user3": "0E", "user4": "0F",
    "user5": "10", "user6": "11", "hlg": "14",
}


class JVCDriver(Driver):
    type_name = "jvc"
    description = "JVC D-ILA projectors (LAN port 20554 or RS-232)"
    capabilities = frozenset({"power", "input", "navigation"})
    options_schema = [{'key': 'host', 'label': 'Host / IP', 'type': 'host', 'required': True}, {'key': 'transport', 'label': 'Connection', 'type': 'select', 'choices': ['lan', 'serial'], 'default': 'lan', 'help': 'serial = RS-232 through an IP-to-serial bridge'}, {'key': 'port', 'label': 'Port', 'type': 'int', 'help': 'LAN 20554; serial bridge port (e.g. 4999)'}, {'key': 'password', 'label': 'Network password', 'type': 'secret', 'help': 'Only on models that require one (NZ series)'}, {'key': 'cooldown_timeout', 'label': 'Cool-down wait (s)', 'type': 'float', 'default': 120}]
    input_presets = {'HDMI 1': '6', 'HDMI 2': '7'}
    input_help = 'JVC input codes'
    setup_help = 'Projector menu: ECO Mode = Off so LAN works in standby.'


    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.transport = str(self.opt("transport", "lan")).lower()
        self.port = int(self.opt("port", 20554 if self.transport == "lan" else 4999))
        self.password = str(self.opt("password", "") or "")
        self.timeout = float(self.opt("timeout", 5))
        if not self.inputs:
            self.inputs = {"hdmi1": "6", "hdmi2": "7"}
        self._lock = asyncio.Lock()

    # -- protocol ------------------------------------------------------------

    async def _session(self, packet: bytes, reference: bool, cmd: bytes) -> bytes:
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout)
        except (OSError, asyncio.TimeoutError) as e:
            self.update(online=False)
            raise DriverError(f"cannot reach JVC projector at {self.host}:{self.port}") from e
        try:
            if self.transport == "lan":
                greet = await asyncio.wait_for(reader.readexactly(5), self.timeout)
                if greet != b"PJ_OK":
                    raise DriverError(f"unexpected JVC greeting {greet!r}")
                writer.write(b"PJREQ" + (b"_" + self.password.encode() if self.password else b""))
                await writer.drain()
                ack = await asyncio.wait_for(reader.readexactly(5), self.timeout)
                if ack != b"PJACK":
                    raise DriverError("JVC refused connection (PJNAK): check the network password")
            writer.write(packet)
            await writer.drain()
            # Every command gets an ACK: 06 89 01 <first 2 cmd bytes> 0A
            ack = await asyncio.wait_for(reader.readuntil(END), self.timeout)
            if not (ack[:1] == bytes([HDR_ACK]) and ack[3:5] == cmd[:2]):
                raise DriverError(f"JVC: unexpected ACK {ack.hex()}")
            if not reference:
                return b""
            # Reference replies follow: 40 89 01 <cmd> <data> 0A
            resp = await asyncio.wait_for(reader.readuntil(END), self.timeout)
            if resp[:1] != bytes([HDR_RESP]) or resp[3:5] != cmd[:2]:
                raise DriverError(f"JVC: unexpected response {resp.hex()}")
            return resp[3 + len(cmd):-1]
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, OSError) as e:
            # During warm-up/cool-down the projector often ignores commands.
            raise DriverError(f"JVC {cmd.decode(errors='replace')}: no reply (projector busy?)") from e
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass

    async def _op(self, cmd: str, data: str = "") -> None:
        c = cmd.encode()
        async with self._lock:
            await self._session(bytes([HDR_OP]) + UNIT + c + data.encode() + END, False, c)
        self.update(online=True)

    async def _ref(self, cmd: str) -> str:
        c = cmd.encode()
        async with self._lock:
            data = await self._session(bytes([HDR_REF]) + UNIT + c + END, True, c)
        self.update(online=True)
        return data.decode(errors="replace")

    # -- state ---------------------------------------------------------------

    async def refresh(self) -> None:
        power = POWER.get(await self._ref("PW"), "unknown")
        self.update(power=power)
        if power == "on":
            try:
                self.update(input=self.input_alias(await self._ref("IP")))
            except DriverError:
                pass

    # -- commands ------------------------------------------------------------

    async def cmd_power_on(self) -> None:
        try:
            await self.refresh()
        except DriverError:
            pass
        if self.state.get("power") == "cooling":
            # JVC ignores power-on while cooling (about 60 s); wait it out.
            loop = asyncio.get_running_loop()
            deadline = loop.time() + float(self.opt("cooldown_timeout", 120))
            while self.state.get("power") == "cooling" and loop.time() < deadline:
                await asyncio.sleep(3)
                try:
                    await self.refresh()
                except DriverError:
                    pass
        await self._op("PW", "1")
        self.update(power="warming")

    async def cmd_power_off(self) -> None:
        await self._op("PW", "0")
        self.update(power="cooling")

    async def cmd_set_input(self, input: str) -> None:
        await self._op("IP", self.resolve_input(input))
        self.update(input=self.input_alias(self.resolve_input(input)))

    async def cmd_picture_mode(self, mode: str) -> None:
        """film, cinema, natural, hdr10, hlg, thx, user1..user6 (model dependent)"""
        code = PICTURE_MODES.get(mode.lower(), mode)
        await self._op("PMPM", code)
        self.update(picture_mode=mode)

    async def cmd_lens_memory(self, memory: int) -> None:
        """Recall installation/lens memory 1-10 (2:35 screens)."""
        await self._op("INML", str(int(memory) - 1))

    async def cmd_remote(self, code: str) -> None:
        """Send any 4-hex-digit remote code, e.g. 732E (menu)."""
        await self._op("RC", code.upper())

    async def run_custom(self, command: str, **args):
        if command in RC_KEYS:
            return await self._op("RC", RC_KEYS[command])
        return await super().run_custom(command, **args)

    def extra_commands(self) -> list[str]:
        return list(RC_KEYS)
