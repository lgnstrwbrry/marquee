"""JVC D-ILA projectors (DLA-X/RS/NX/NZ series) over LAN or RS-232.

LAN (recommended): TCP 20554. The projector sends ``PJ_OK``, we answer
``PJREQ`` (or ``PJREQ_<password>`` on models with a network password) within
five seconds, it answers ``PJACK``, then binary commands follow. Unlike IR,
this reports warm-up and cool-down, so activities can wait for the picture.

The projector is fussy about connections, so (as pyjvcprojector does):
* one connection at a time, kept open for a moment so a status poll's
  queries share one handshake, then closed (it only takes one client);
* at least 0.75 s between connections, and a refused connection or
  ``PJ_NG`` (busy) is retried with back-off for a few seconds;
* 1 s after an operation before the next command (0.1 s after a query);
* a password is tried padded to 16 bytes, then in the SHA-256 form newer
  firmware expects, then as typed; the one that works is remembered;
* during warm-up / cool-down it may not answer queries at all; that keeps
  the last known state instead of showing the projector offline.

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
import time
from hashlib import sha256

from .base import Driver, DriverError

HDR_OP, HDR_REF, HDR_RESP, HDR_ACK = 0x21, 0x3F, 0x40, 0x06
UNIT = b"\x89\x01"
END = b"\x0a"

PJ_OK, PJ_NG, PJREQ, PJACK, PJNAK = b"PJ_OK", b"PJ_NG", b"PJREQ", b"PJACK", b"PJNAK"
AUTH_SALT = "JVCKWPJ"
CONNECT_GAP = 0.75        # s between connections
CONNECT_TRIES = 8         # refused / PJ_NG retries (about 6 s in all)
KEEP_OPEN = 1.0           # s a connection stays open after the last command
CONNECT_WINDOW = 6.0      # s spent retrying before calling it offline
AFTER_OP, AFTER_KEY, AFTER_REF = 1.0, 0.25, 0.1   # pause before the next command


class _Busy(DriverError):
    """Connected and authenticated, but the projector didn't answer the command."""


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
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._closer: asyncio.Task | None = None
        self._last_connect = 0.0
        self._next_send = 0.0
        self._auth: bytes | None = None          # the password form this projector accepted

    # -- connection ----------------------------------------------------------

    @property
    def _connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def _close(self, delay: float = 0.0) -> None:
        if delay:
            await asyncio.sleep(delay)
        w, self._reader, self._writer = self._writer, None, None
        if w is not None:
            w.close()
            try:
                await w.wait_closed()
            except Exception:
                pass

    async def _open(self) -> None:
        """TCP connection + PJ_OK, retrying while the projector refuses or says PJ_NG (busy)."""
        loop = asyncio.get_running_loop()
        wait = self._last_connect + CONNECT_GAP - loop.time()
        if wait > 0:
            await asyncio.sleep(wait)
        last: Exception | None = None
        give_up = loop.time() + CONNECT_WINDOW
        for attempt in range(1, CONNECT_TRIES + 1):
            if attempt > 1 and loop.time() > give_up:
                break
            self._last_connect = loop.time()
            try:
                self._reader, self._writer = await asyncio.wait_for(
                    asyncio.open_connection(self.host, self.port), min(self.timeout, 3.0))
            except asyncio.TimeoutError as e:
                last = e                            # no answer at all: off the network, or asleep
                if attempt >= 2:
                    break
                continue
            except OSError as e:
                # refused while it's still tearing down the last connection
                last = e
                await asyncio.sleep(0.25 * (attempt + 1))
                continue
            if self.transport != "lan":
                return
            try:
                greet = await asyncio.wait_for(self._reader.readexactly(5), self.timeout)
            except (asyncio.IncompleteReadError, asyncio.TimeoutError, OSError) as e:
                last = e
                await self._close()
                await asyncio.sleep(0.25 * (attempt + 1))
                continue
            if greet == PJ_NG:                      # busy: another client, or too soon
                last = DriverError("projector busy (PJ_NG)")
                await self._close()
                await asyncio.sleep(0.2 * attempt + 0.3)
                continue
            if greet != PJ_OK:
                await self._close()
                raise DriverError(f"unexpected JVC greeting {greet!r}")
            return
        self.update(online=False)
        why = "busy (PJ_NG): is another app connected?" if isinstance(last, DriverError) else (str(last) or type(last).__name__)
        raise DriverError(f"cannot connect to JVC projector at {self.host}:{self.port}: {why}")

    def _auth_variants(self) -> list[bytes]:
        if not self.password:
            return [b""]
        if self._auth is not None:
            return [self._auth]
        raw = self.password.encode()
        padded = raw.ljust(16, b"\0")
        hashed = sha256(f"{self.password}{AUTH_SALT}".encode()).hexdigest().encode()
        return list(dict.fromkeys([padded, hashed, raw]))

    async def _connect(self) -> None:
        """Open, then send PJREQ within five seconds of PJ_OK; PJACK means we're in.
        With a password, try the forms projectors accept (16-byte padded, SHA-256 on newer
        firmware, plain), each on a fresh connection, and remember the one that works."""
        variants = self._auth_variants()
        for i, auth in enumerate(variants):
            if i:
                await self._close()
            await self._open()
            if self.transport != "lan":
                return
            try:
                self._writer.write(PJREQ + (b"_" + auth if auth else b""))
                await self._writer.drain()
                ack = await asyncio.wait_for(self._reader.readexactly(5), self.timeout)
            except (asyncio.IncompleteReadError, asyncio.TimeoutError, OSError) as e:
                await self._close()
                raise DriverError("JVC handshake: no PJACK within the time limit") from e
            if ack == PJACK:
                if self.password:
                    self._auth = auth
                return
            if ack != PJNAK:
                await self._close()
                raise DriverError(f"JVC handshake: unexpected {ack!r}")
        await self._close()
        self.update(online=True)
        raise DriverError("JVC refused the connection (PJNAK): check the network password")

    # -- protocol ------------------------------------------------------------

    async def _transact(self, packet: bytes, reference: bool, cmd: bytes) -> bytes:
        """Send one command on the shared connection (opening it if needed)."""
        async with self._lock:
            if self._closer:
                self._closer.cancel()
                self._closer = None
            loop = asyncio.get_running_loop()
            if self._next_send > loop.time():
                await asyncio.sleep(self._next_send - loop.time())
            reused = self._connected
            try:
                if not reused:
                    await self._connect()
                try:
                    data = await self._exchange(packet, reference, cmd)
                except (asyncio.IncompleteReadError, ConnectionError) as e:
                    if not reused:
                        raise
                    # the projector dropped the kept-open connection: try once on a fresh one
                    await self._close()
                    await self._connect()
                    data = await self._exchange(packet, reference, cmd)
            except (asyncio.IncompleteReadError, asyncio.TimeoutError, OSError) as e:
                await self._close()
                # During warm-up/cool-down the projector often ignores commands.
                raise _Busy(f"JVC {cmd.decode(errors='replace')}: no reply (projector busy?)") from e
            except BaseException:
                await self._close()
                raise
            self._next_send = loop.time() + (AFTER_REF if reference else AFTER_KEY if cmd == b"RC" else AFTER_OP)
            self._closer = asyncio.ensure_future(self._close(KEEP_OPEN))
            return data

    async def _exchange(self, packet: bytes, reference: bool, cmd: bytes) -> bytes:
        self._writer.write(packet)
        await self._writer.drain()
        # Every command gets an ACK: 06 89 01 <first 2 cmd bytes> 0A
        ack = await asyncio.wait_for(self._reader.readuntil(END), self.timeout)
        if not (ack[:1] == bytes([HDR_ACK]) and ack[3:5] == cmd[:2]):
            raise DriverError(f"JVC: unexpected ACK {ack.hex()}")
        if not reference:
            return b""
        # Reference replies follow: 40 89 01 <cmd> <data> 0A
        resp = await asyncio.wait_for(self._reader.readuntil(END), self.timeout)
        if resp[:1] != bytes([HDR_RESP]) or resp[3:5] != cmd[:2]:
            raise DriverError(f"JVC: unexpected response {resp.hex()}")
        return resp[3 + len(cmd):-1]

    async def _op(self, cmd: str, data: str = "") -> None:
        c = cmd.encode()
        await self._transact(bytes([HDR_OP]) + UNIT + c + data.encode() + END, False, c)
        self.update(online=True)

    async def _ref(self, cmd: str) -> str:
        c = cmd.encode()
        data = await self._transact(bytes([HDR_REF]) + UNIT + c + END, True, c)
        self.update(online=True)
        return data.decode(errors="replace")

    async def stop(self) -> None:
        if self._closer:
            self._closer.cancel()
        await self._close()
        await super().stop()

    # -- state ---------------------------------------------------------------

    async def refresh(self) -> None:
        try:
            power = POWER.get(await self._ref("PW"), "unknown")
        except _Busy:
            # It took the connection but didn't answer: it's there, just busy (typically
            # warming up or cooling down). Keep what we knew rather than flagging it offline.
            if self.state.get("online") is not False and self.state.get("power") in ("warming", "cooling", "on"):
                return
            raise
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

    def arg_choices(self, command: str, arg: str) -> list[str] | None:
        if command == "picture_mode":
            return list(PICTURE_MODES)
        if command == "lens_memory":
            return [str(i) for i in range(1, 11)]
        return super().arg_choices(command, arg)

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
