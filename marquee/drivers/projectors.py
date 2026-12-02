"""Projector drivers: Epson (ESC/VP.net), Sony (ADCP), BenQ (RS-232 over LAN), Optoma (telnet).

JVC is in jvc.py; any projector with PJLink can also use the ``pjlink`` driver.
"""

from __future__ import annotations

import asyncio
import hashlib

from .base import Driver, DriverError
from .transports import tcp_query

HOST = {"key": "host", "label": "Host / IP", "type": "host", "required": True}


class _ProjectorBase(Driver):
    capabilities = frozenset({"power", "input"})

    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.timeout = float(self.opt("timeout", 5))
        self._lock = asyncio.Lock()

    async def _wait_cooldown(self) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + float(self.opt("cooldown_timeout", 120))
        while self.state.get("power") == "cooling" and loop.time() < deadline:
            await asyncio.sleep(3)
            try:
                await self.refresh()
            except DriverError:
                pass


# ---------------------------------------------------------------------------
# Epson: ESC/VP.net on TCP 3629 (ESC/VP21 commands inside)
# ---------------------------------------------------------------------------

EPSON_POWER = {"00": "off", "01": "on", "02": "warming", "03": "cooling", "04": "off", "05": "error", "09": "off"}


class EpsonDriver(_ProjectorBase):
    type_name = "epson"
    description = "Epson projectors (ESC/VP.net, TCP 3629): Home Cinema, Pro Cinema, LS series"
    capabilities = frozenset({"power", "input", "mute"})
    options_schema = [HOST, {"key": "password", "label": "Web control password", "type": "secret",
                             "help": "Only if ESC/VP.net password protection is on"}]
    input_presets = {"HDMI 1": "30", "HDMI 2": "A0", "HDMI 3": "C0", "Computer": "11", "Video": "41", "LAN": "53"}
    input_help = "ESC/VP21 SOURCE codes"
    setup_help = "Network menu: enable Network Control; set Standby Mode = Communication On."

    def __init__(self, config) -> None:
        super().__init__(config)
        self.port = int(self.opt("port", 3629))
        self.password = str(self.opt("password", "") or "")

    def _header(self) -> bytes:
        if not self.password:
            return b"ESC/VP.net\x10\x03\x00\x00\x00\x00"
        pw = self.password.encode()[:16].ljust(16, b"\x00")
        return b"ESC/VP.net\x10\x03\x00\x00\x00\x01" + b"\x01\x01" + pw

    async def _cmd(self, line: str) -> str:
        async with self._lock:
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout)
            except (OSError, asyncio.TimeoutError) as e:
                self.update(online=False)
                raise DriverError(f"cannot reach Epson projector at {self.host}") from e
            try:
                writer.write(self._header())
                await writer.drain()
                resp = await asyncio.wait_for(reader.readexactly(16), self.timeout)
                if resp[:10] != b"ESC/VP.net":
                    raise DriverError("not an ESC/VP.net projector")
                if resp[14] == 0x41:
                    raise DriverError("Epson projector requires a password")
                if resp[14] == 0x43:
                    raise DriverError("Epson projector rejected the password")
                if resp[14] != 0x20:
                    raise DriverError(f"Epson handshake failed (status {resp[14]:#x})")
                writer.write((line + "\r").encode())
                await writer.drain()
                reply = await asyncio.wait_for(reader.readuntil(b":"), self.timeout * 4)
            except (asyncio.IncompleteReadError, asyncio.TimeoutError, OSError) as e:
                raise DriverError(f"Epson {line}: no reply") from e
            finally:
                writer.close()
        self.update(online=True)
        text = reply[:-1].decode(errors="replace").strip()
        if text.startswith("ERR"):
            raise DriverError(f"Epson {line}: error (busy or not available)")
        return text

    async def refresh(self) -> None:
        r = await self._cmd("PWR?")
        power = EPSON_POWER.get(r.partition("=")[2], "unknown")
        self.update(power=power)
        if power == "on":
            try:
                self.update(input=self.input_alias((await self._cmd("SOURCE?")).partition("=")[2]))
                self.update(muted=(await self._cmd("MUTE?")).endswith("ON"))
            except DriverError:
                pass

    async def cmd_power_on(self) -> None:
        await self.refresh()
        if self.state.get("power") in ("on", "warming"):
            return
        await self._wait_cooldown()
        await self._cmd("PWR ON")
        self.update(power="warming")

    async def cmd_power_off(self) -> None:
        await self._cmd("PWR OFF")
        self.update(power="cooling")

    async def cmd_set_input(self, input: str) -> None:
        await self._cmd(f"SOURCE {self.resolve_input(input)}")
        self.update(input=input)

    async def cmd_mute(self, on: bool = True) -> None:
        await self._cmd("MUTE ON" if on else "MUTE OFF")
        self.update(muted=bool(on))

    async def cmd_lens_memory(self, memory: int) -> None:
        """Recall lens memory 1-10 (2.35:1 screens)."""
        await self._cmd(f"POPLP {int(memory):02X}")

    async def cmd_raw(self, command: str) -> str:
        """Any ESC/VP21 command, e.g. CMODE 06"""
        return await self._cmd(command)


# ---------------------------------------------------------------------------
# Sony: ADCP on TCP 53595 (VPL-XW / VW 2019+)
# ---------------------------------------------------------------------------

SONY_POWER = {"standby": "off", "startup": "warming", "on": "on", "cooling1": "cooling", "cooling2": "cooling",
              "saving_cooling1": "cooling", "saving_cooling2": "cooling", "saving_standby": "off"}


class SonyProjectorDriver(_ProjectorBase):
    type_name = "sony_projector"
    description = "Sony projectors (ADCP, TCP 53595): VPL-XW5000/6000/7000, VW-series"
    options_schema = [HOST, {"key": "password", "label": "ADCP password", "type": "secret",
                             "help": "Default is 'Projector' when authentication is on"}]
    input_presets = {"HDMI 1": "hdmi1", "HDMI 2": "hdmi2"}
    setup_help = "Network Settings > ADCP: enable ADCP Service (and note the authentication setting)."

    def __init__(self, config) -> None:
        super().__init__(config)
        self.port = int(self.opt("port", 53595))
        self.password = str(self.opt("password", "") or "Projector")

    async def _cmd(self, line: str) -> str:
        async with self._lock:
            try:
                reader, writer = await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout)
            except (OSError, asyncio.TimeoutError) as e:
                self.update(online=False)
                raise DriverError(f"cannot reach Sony projector at {self.host}") from e
            try:
                greet = (await asyncio.wait_for(reader.readline(), self.timeout)).decode().strip()
                if greet != "NOKEY":
                    writer.write((hashlib.sha256((greet + self.password).encode()).hexdigest() + "\r\n").encode())
                    await writer.drain()
                    ok = (await asyncio.wait_for(reader.readline(), self.timeout)).decode().strip()
                    if ok != "ok":
                        raise DriverError("Sony projector rejected the ADCP password")
                writer.write((line + "\r\n").encode())
                await writer.drain()
                reply = (await asyncio.wait_for(reader.readline(), self.timeout)).decode().strip()
            except (asyncio.IncompleteReadError, asyncio.TimeoutError, OSError) as e:
                raise DriverError(f"Sony {line}: no reply") from e
            finally:
                writer.close()
        self.update(online=True)
        if reply.startswith("err"):
            raise DriverError(f"Sony {line}: {reply}")
        return reply.strip('"')

    async def refresh(self) -> None:
        power = SONY_POWER.get(await self._cmd("power_status ?"), "unknown")
        self.update(power=power)
        if power == "on":
            try:
                self.update(input=self.input_alias(await self._cmd("input ?")))
            except DriverError:
                pass

    async def cmd_power_on(self) -> None:
        await self.refresh()
        if self.state.get("power") in ("on", "warming"):
            return
        await self._wait_cooldown()
        await self._cmd('power "on"')
        self.update(power="warming")

    async def cmd_power_off(self) -> None:
        await self._cmd('power "off"')
        self.update(power="cooling")

    async def cmd_set_input(self, input: str) -> None:
        await self._cmd(f'input "{self.resolve_input(input)}"')
        self.update(input=input)

    async def cmd_picture_mode(self, mode: str) -> None:
        """e.g. cinema_film1, reference, tv, bright_cinema, user"""
        await self._cmd(f'picture_mode "{mode}"')

    async def cmd_raw(self, command: str) -> str:
        """Any ADCP command, e.g. lens_memory ?"""
        return await self._cmd(command)


# ---------------------------------------------------------------------------
# BenQ: RS-232 command set over LAN (TCP 8000 on current models)
# ---------------------------------------------------------------------------


class BenQDriver(_ProjectorBase):
    type_name = "benq"
    description = "BenQ projectors (RS-232 commands over LAN, TCP 8000): W/HT/TK/V series"
    capabilities = frozenset({"power", "input", "mute", "volume"})
    options_schema = [HOST, {"key": "port", "label": "Port", "type": "int", "default": 8000,
                             "help": "8000 on current models; use an IP-to-serial bridge port for RS-232"}]
    input_presets = {"HDMI 1": "hdmi", "HDMI 2": "hdmi2", "HDMI 3": "hdmi3", "USB reader": "usbreader"}
    setup_help = "Set Standby Settings > Network to On so the projector can be turned on over LAN."

    def __init__(self, config) -> None:
        super().__init__(config)
        self.port = int(self.opt("port", 8000))

    async def _cmd(self, body: str) -> str:
        cmd = f"*{body}#"
        async with self._lock:
            try:
                reply = await tcp_query(self.host, self.port, f"\r{cmd}\r".encode(),
                                        accept=lambda l: l.startswith("*") and l != cmd, timeout=self.timeout)
            except DriverError:
                self.update(online=False)
                raise
        self.update(online=True)
        if "block" in reply.lower() or "illegal" in reply.lower():
            raise DriverError(f"BenQ {body}: {reply.strip('*#')} (projector busy or unsupported)")
        return reply.strip("*#")

    async def refresh(self) -> None:
        val = (await self._cmd("pow=?")).partition("=")[2].upper()
        power = {"ON": "on", "OFF": "off"}.get(val, "unknown")
        self.update(power=power)
        if power == "on":
            try:
                self.update(input=self.input_alias((await self._cmd("sour=?")).partition("=")[2].lower()))
            except DriverError:
                pass

    async def cmd_power_on(self) -> None:
        await self._cmd("pow=on")
        self.update(power="warming")

    async def cmd_power_off(self) -> None:
        await self._cmd("pow=off")
        self.update(power="cooling")

    async def cmd_set_input(self, input: str) -> None:
        await self._cmd(f"sour={self.resolve_input(input)}")
        self.update(input=input)

    async def cmd_mute(self, on: bool = True) -> None:
        await self._cmd("mute=on" if on else "mute=off")
        self.update(muted=bool(on))

    async def cmd_volume_up(self) -> None:
        await self._cmd("vol=+")

    async def cmd_volume_down(self) -> None:
        await self._cmd("vol=-")

    async def cmd_picture_mode(self, mode: str) -> None:
        """e.g. cine, user1, user2, dicomsim, hdr, isfnight"""
        await self._cmd(f"appmod={mode}")

    async def cmd_raw(self, command: str) -> str:
        """Command body without * and #, e.g. lampm=eco"""
        return await self._cmd(command)


# ---------------------------------------------------------------------------
# Optoma: RS-232 command set over telnet (TCP 23)
# ---------------------------------------------------------------------------


class OptomaDriver(_ProjectorBase):
    type_name = "optoma"
    description = "Optoma projectors (RS-232 commands over LAN, telnet 23): UHD series"
    options_schema = [HOST, {"key": "projector_id", "label": "Projector ID", "type": "string", "default": "00"}]
    input_presets = {"HDMI 1": "1", "HDMI 2": "15", "HDMI 3": "16"}
    input_help = "Optoma input numbers (~XX12 n); check your model's RS-232 table"
    setup_help = "Enable LAN control / 'Network Standby' (or 'Always On') in the projector's settings."

    def __init__(self, config) -> None:
        super().__init__(config)
        self.port = int(self.opt("port", 23))
        self.pid = str(self.opt("projector_id", "00")).zfill(2)

    async def _cmd(self, code: str, value: str, query: bool = False) -> str:
        line = f"~{self.pid}{code} {value}\r"
        async with self._lock:
            try:
                reply = await tcp_query(self.host, self.port, line.encode(), timeout=self.timeout,
                                        accept=(lambda l: l.startswith("Ok") or l == "F") if query else (lambda l: l in ("P", "F")))
            except DriverError:
                self.update(online=False)
                raise
        self.update(online=True)
        if reply == "F":
            raise DriverError(f"Optoma ~{code} {value}: failed (busy or unsupported)")
        return reply[2:] if reply.startswith("Ok") else reply

    async def refresh(self) -> None:
        val = await self._cmd("124", "1", query=True)
        self.update(power="on" if val.startswith("1") else "off")

    async def cmd_power_on(self) -> None:
        await self._cmd("00", "1")
        self.update(power="warming")

    async def cmd_power_off(self) -> None:
        await self._cmd("00", "0")
        self.update(power="cooling")

    async def cmd_set_input(self, input: str) -> None:
        await self._cmd("12", self.resolve_input(input))
        self.update(input=input)

    async def cmd_raw(self, code: str, value: str) -> str:
        """Any command: code (e.g. 20 for display mode) and value."""
        return await self._cmd(code, value)
