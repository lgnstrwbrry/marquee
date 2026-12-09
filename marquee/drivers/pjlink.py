"""PJLink (class 1) projector driver: Epson, Sony, NEC, Panasonic, BenQ, Optoma, ...

PJLink is a small text protocol on TCP 4352. Many projectors drop idle
connections, so this driver opens a fresh connection per command and handles
the optional MD5 password handshake each time.

Config::

    - id: projector
      type: pjlink
      host: 192.168.1.50
      password: ${PJLINK_PASSWORD:-}     # leave empty if auth is disabled
      inputs: {hdmi1: "31", hdmi2: "32"}  # PJLink input codes (3x = digital)
"""

from __future__ import annotations

import asyncio
import hashlib

from .base import Driver, DriverError

POWER_MAP = {"0": "off", "1": "on", "2": "cooling", "3": "warming"}
ERRORS = {
    "ERR1": "undefined command",
    "ERR2": "parameter out of range",
    "ERR3": "projector busy (warming/cooling)",
    "ERR4": "projector failure",
}


class PJLinkError(DriverError):
    def __init__(self, code: str, command: str) -> None:
        self.code = code
        super().__init__(f"PJLink {command}: {ERRORS.get(code, code)}")


class PJLinkDriver(Driver):
    type_name = "pjlink"
    description = "Projectors over PJLink (TCP 4352)"
    capabilities = frozenset({"power", "input", "mute"})
    options_schema = [{'key': 'host', 'label': 'Host / IP', 'type': 'host', 'required': True}, {'key': 'port', 'label': 'Port', 'type': 'int', 'default': 4352}, {'key': 'password', 'label': 'PJLink password', 'type': 'secret', 'help': 'Leave empty if PJLink authentication is off'}, {'key': 'cooldown_timeout', 'label': 'Cool-down wait (s)', 'type': 'float', 'default': 120}]
    input_presets = {'HDMI 1': '31', 'HDMI 2': '32', 'HDMI 3': '33', 'RGB 1': '11', 'Video': '21', 'Network': '51'}
    input_help = 'PJLink codes: 1x RGB, 2x video, 3x digital/HDMI, 5x network'
    setup_help = "Enable PJLink in the projector's network menu."


    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.port = int(self.opt("port", 4352))
        self.password = str(self.opt("password", "") or "")
        self.timeout = float(self.opt("timeout", 5))
        self.cooldown_timeout = float(self.opt("cooldown_timeout", 120))
        self._lock = asyncio.Lock()

    # -- protocol ------------------------------------------------------------

    async def _transact(self, command: str, param: str) -> str:
        async with self._lock:
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(self.host, self.port), self.timeout
                )
            except (OSError, asyncio.TimeoutError) as e:
                self.update(online=False)
                raise DriverError(f"cannot reach projector at {self.host}:{self.port}") from e
            try:
                greeting = (await asyncio.wait_for(reader.readuntil(b"\r"), self.timeout)).decode().strip()
                if greeting.startswith("PJLINK ERRA"):
                    raise DriverError("PJLink authentication error")
                parts = greeting.split()
                if len(parts) < 2 or parts[0] != "PJLINK":
                    raise DriverError(f"unexpected PJLink greeting: {greeting!r}")
                prefix = ""
                if parts[1] == "1":
                    if not self.password:
                        raise DriverError("projector requires a PJLink password")
                    prefix = hashlib.md5((parts[2] + self.password).encode()).hexdigest()
                writer.write(f"{prefix}%1{command} {param}\r".encode())
                await writer.drain()
                resp = (await asyncio.wait_for(reader.readuntil(b"\r"), self.timeout)).decode().strip()
            except (asyncio.IncompleteReadError, asyncio.TimeoutError, OSError) as e:
                self.update(online=False)
                raise DriverError(f"PJLink {command}: no reply") from e
            finally:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass
        self.update(online=True)
        if resp.startswith("PJLINK ERRA"):
            raise DriverError("PJLink authentication error (check password)")
        head, _, value = resp.partition("=")
        if not head.upper().endswith(command):
            raise DriverError(f"PJLink {command}: unexpected reply {resp!r}")
        if value in ERRORS:
            raise PJLinkError(value, command)
        return value

    # -- state ---------------------------------------------------------------

    async def query_power(self) -> str:
        power = POWER_MAP.get(await self._transact("POWR", "?"), "unknown")
        self.update(power=power)
        return power

    async def refresh(self) -> None:
        power = await self.query_power()
        if power == "on":
            try:
                self.update(input=self.input_alias(await self._transact("INPT", "?")))
            except PJLinkError:
                pass
            try:
                self.update(muted=(await self._transact("AVMT", "?")) in ("31", "11", "21"))
            except PJLinkError:
                pass
        try:
            lamp = await self._transact("LAMP", "?")
            self.update(lamp_hours=int(lamp.split()[0]))
        except (PJLinkError, ValueError, IndexError):
            pass

    # -- commands ------------------------------------------------------------

    async def cmd_power_on(self) -> None:
        power = await self.query_power()
        if power in ("on", "warming"):
            return
        if power == "cooling":
            # Projectors refuse power-on while cooling down; wait it out.
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self.cooldown_timeout
            while power == "cooling" and loop.time() < deadline:
                await asyncio.sleep(3)
                power = await self.query_power()
        for attempt in range(4):
            try:
                await self._transact("POWR", "1")
                break
            except PJLinkError as e:
                if e.code != "ERR3" or attempt == 3:
                    raise
                await asyncio.sleep(5)
        self.update(power="warming")

    async def cmd_power_off(self) -> None:
        await self._transact("POWR", "0")
        self.update(power="cooling")

    async def list_inputs(self) -> list[dict[str, str]]:
        """Inputs this projector actually has (INST)."""
        kinds = {"1": "RGB", "2": "Video", "3": "Digital", "4": "Storage", "5": "Network", "6": "Internal"}
        codes = (await self._transact("INST", "?")).split()
        named = {v: k for k, v in self.input_presets.items()}
        return [{"code": c, "name": named.get(c) or f"{kinds.get(c[:1], 'Input')} {c[1:]}"} for c in codes]

    async def cmd_set_input(self, input: str) -> None:
        await self._transact("INPT", self.resolve_input(input))
        self.update(input=self.input_alias(self.resolve_input(input)))

    async def cmd_mute(self, on: bool = True) -> None:
        await self._transact("AVMT", "31" if on else "30")
        self.update(muted=bool(on))

    async def cmd_mute_toggle(self) -> None:
        await self.cmd_mute(not self.state.get("muted", False))
