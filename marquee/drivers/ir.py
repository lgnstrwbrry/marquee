"""IR drivers using network IR blasters: Broadlink RM and Global Caché iTach / GC-100.

IR is one-way, so these drivers keep *assumed* state. When a device only has a
power toggle code, the assumed state decides whether to send it. That keeps
devices shared between activities from being switched off by mistake. If the
assumed state drifts (someone used the original remote), send the command with
``force: true`` or use the "sync" buttons in the UI.

Codes are named freely; any code name becomes a command. A code can be a list,
sent in sequence ``sequence_delay`` apart (e.g. JVC standby needs two presses).
Codes can be learned (base64/hex/Pronto) or generated: ``jvc:73:05``, ``nec:04:08``, or a 32-bit
NEC value from a code table, ``nec32:482C807F`` (``482C807F:NEC:32`` works too). Names that match a
standard command (power_on, volume_up, ...) also work with activities and the
remote UI. ``inputs`` map friendly names to code names.

Broadlink config::

    - id: tv
      type: broadlink_ir
      host: 192.168.1.40           # RM4 mini / RM4 pro
      codes:
        power_toggle: "JgBQAAABKJIUEhQ2FBIU..."   # base64, as learned
        input_hdmi1:  "JgBQAAAB..."
      inputs: {appletv: input_hdmi1}

Global Caché config::

    - id: screen
      type: globalcache_ir
      host: 192.168.1.41
      connector: "1:1"
      codes:
        power_on:  "38000,1,1,342,171,21,21,21,64,..."   # sendir data after the id
        power_off: "pronto:0000 006D 0022 0002 0157 00AC ..."   # Pronto hex works too
"""

from __future__ import annotations

import asyncio
import base64
import itertools
import re
from typing import Any

from .base import Driver, DriverError, UnsupportedCommand
from .ir_codes import parse_generated, to_broadlink, to_sendir_params

STANDARD_IR = {
    "power_on", "power_off", "power_toggle", "volume_up", "volume_down", "mute_toggle",
    "play", "pause", "play_pause", "stop", "up", "down", "left", "right", "select",
    "back", "home", "menu", "info", "rewind", "fast_forward", "next", "previous",
}


class IRDriver(Driver):
    can_read_state = False

    def __init__(self, config) -> None:
        super().__init__(config)
        self.codes: dict[str, list[str]] = {
            str(k): [str(x) for x in v] if isinstance(v, list) else [str(v)]
            for k, v in (self.opt("codes", {}) or {}).items()
        }
        self.repeat_delay = float(self.opt("repeat_delay", 0.25))
        # Gap between codes in a sequence, e.g. JVC "standby" must be pressed twice.
        self.sequence_delay = float(self.opt("sequence_delay", 1.0))
        caps = set()
        if {"power_on", "power_off", "power_toggle"} & set(self.codes):
            caps.add("power")
        if self.inputs:
            caps.add("input")
        if {"volume_up", "volume_down"} & set(self.codes):
            caps.add("volume")
        if "mute_toggle" in self.codes:
            caps.add("mute")
        if {"play", "pause", "play_pause"} & set(self.codes):
            caps.add("transport")
        if {"up", "down", "select"} & set(self.codes):
            caps.add("navigation")
        self.capabilities = frozenset(caps)  # type: ignore[misc]
        self.idempotent_power = {"power_on", "power_off"} <= set(self.codes)  # type: ignore[misc]
        self.state["power"] = str(self.opt("initial_power", "off"))

    async def send_code(self, code: str) -> None:  # pragma: no cover - abstract
        raise NotImplementedError

    async def _send_named(self, name: str, repeat: int = 1) -> None:
        if name not in self.codes:
            raise UnsupportedCommand(f"IR device '{self.id}' has no code '{name}'")
        for i in range(max(1, int(repeat))):
            if i:
                await asyncio.sleep(self.repeat_delay)
            for j, code in enumerate(self.codes[name]):
                if not code.strip():
                    raise DriverError(f"IR code '{name}' hasn't been learned yet (Settings > {self.name} > Learn)")
                if j:
                    await asyncio.sleep(self.sequence_delay)
                await self.send_code(code)

    def extra_commands(self) -> list[str]:
        return list(self.codes)

    async def cmd_power_on(self, force: bool = False) -> None:
        if "power_on" in self.codes:
            await self._send_named("power_on")
        elif "power_toggle" in self.codes:
            if self.state.get("power") == "on" and not force:
                return
            await self._send_named("power_toggle")
        else:
            raise UnsupportedCommand(f"IR device '{self.id}' has no power_on or power_toggle code")
        self.update(power="on")

    async def cmd_power_off(self, force: bool = False) -> None:
        if "power_off" in self.codes:
            await self._send_named("power_off")
        elif "power_toggle" in self.codes:
            if self.state.get("power") == "off" and not force:
                return
            await self._send_named("power_toggle")
        else:
            raise UnsupportedCommand(f"IR device '{self.id}' has no power_off or power_toggle code")
        self.update(power="off")

    async def cmd_power_toggle(self) -> None:
        if "power_toggle" in self.codes:
            await self._send_named("power_toggle")
            self.update(power="off" if self.state.get("power") == "on" else "on")
        else:
            await super().cmd_power_toggle()

    async def list_inputs(self) -> list[dict[str, str]]:
        """Learned codes named like inputs (input_hdmi1, hdmi2, source_tv ...)."""
        return [{"code": k, "name": k.replace("_", " ").title()} for k in self.codes
                if re.match(r"(input|hdmi|source|src)", k, re.I) and k not in self.inputs.values()]

    async def cmd_set_input(self, input: str) -> None:
        await self._send_named(self.resolve_input(input))
        self.update(input=input)

    async def cmd_volume_up(self, steps: int = 1) -> None:
        await self._send_named("volume_up", steps)

    async def cmd_volume_down(self, steps: int = 1) -> None:
        await self._send_named("volume_down", steps)

    async def cmd_sync_state(self, power: str = "on") -> None:
        """Correct the assumed power state without sending anything."""
        self.update(power=power)

    async def run_custom(self, command: str, **args: Any):
        if command in self.codes:
            return await self._send_named(command, int(args.get("repeat", 1)))
        return await super().run_custom(command, **args)


# ---------------------------------------------------------------------------
# Broadlink
# ---------------------------------------------------------------------------


def _decode_code(code: str) -> bytes:
    generated = parse_generated(code)
    if generated is not None:
        return to_broadlink(generated)
    if code.lower().startswith("hex:"):
        return bytes.fromhex(re.sub(r"\s", "", code[4:]))
    if re.fullmatch(r"\s*(0x)?[0-9a-fA-F]{8}\s*", code):
        # 8 hex digits is a code-table value, not a Broadlink packet (it would also pass as base64)
        raise DriverError(f"{code.strip()!r} looks like a 32-bit NEC value: write it as nec32:{code.strip()[-8:].upper()}")
    try:
        return base64.b64decode(code, validate=True)
    except ValueError:
        pass
    raw = re.sub(r"\s", "", code)
    try:
        return bytes.fromhex(raw)
    except ValueError as e:
        raise DriverError(f"can't read IR code {code!r} (expected base64, hex, nec:/nec32:/jvc:)") from e


BROADLINK_LOCKED = (
    "The Broadlink is locked, so it only accepts the BroadLink app. In the BroadLink app open the "
    "device, tap ... (top right) > Property, and turn off Lock device. Then try again."
)


class BroadlinkIRDriver(IRDriver):
    type_name = "broadlink_ir"
    description = "IR/RF via a Broadlink RM blaster (pip install 'marquee[broadlink]')"
    options_schema = [
        {"key": "host", "label": "Broadlink IP", "type": "host", "required": True},
        {"key": "codes", "label": "IR codes", "type": "codes", "required": True,
         "help": "name -> learned base64, or generated jvc:73:05 / nec:04:08 / nec32:482C807F. Several codes = a sequence."},
        {"key": "sequence_delay", "label": "Delay between sequenced codes (s)", "type": "float", "default": 1.0},
    ]
    input_help = "IR: map each input to the name of its code"
    setup_help = "Learn codes: python -m marquee.tools broadlink-learn <broadlink-ip>"

    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self._dev = None
        self._lock = asyncio.Lock()

    def _connect_sync(self):
        try:
            import broadlink
        except ImportError as e:
            raise DriverError("Broadlink support needs: pip install 'marquee[broadlink]'") from e
        try:
            dev = broadlink.hello(self.host)
        except Exception as e:
            raise DriverError(f"Broadlink {self.host} didn't answer: check the IP and that it's on the same network ({e})") from e
        if getattr(dev, "is_locked", False):
            raise DriverError(BROADLINK_LOCKED)
        try:
            dev.auth()
        except Exception as e:
            raise DriverError(f"Broadlink {self.host} refused the login ({e}). {BROADLINK_LOCKED}") from e
        return dev

    supports_learning = True

    async def learn_code(self, timeout: float = 20) -> str:
        """Put the Broadlink in learning mode and return the next IR code as base64."""
        async with self._lock:
            try:
                if self._dev is None:
                    self._dev = await asyncio.to_thread(self._connect_sync)
                dev = self._dev
                await asyncio.to_thread(dev.enter_learning)
            except DriverError:
                self._dev = None
                raise
            except Exception as e:      # stale session (blaster rebooted, locked meanwhile, ...)
                self._dev = None
                raise DriverError(f"Broadlink {self.host}: {e}") from e
            loop = asyncio.get_running_loop()
            deadline = loop.time() + min(float(timeout), 60)
            while loop.time() < deadline:
                await asyncio.sleep(1)
                try:
                    data = await asyncio.to_thread(dev.check_data)
                except Exception:  # "storage full"/"not ready" until a code arrives
                    continue
                if data:
                    return base64.b64encode(data).decode()
        raise DriverError("no IR code received; point the remote at the Broadlink and press the button")

    async def send_code(self, code: str) -> None:
        payload = _decode_code(code)
        async with self._lock:
            for attempt in range(2):
                try:
                    if self._dev is None:
                        self._dev = await asyncio.to_thread(self._connect_sync)
                    await asyncio.to_thread(self._dev.send_data, payload)
                    self.update(online=True)
                    return
                except DriverError:
                    raise
                except Exception as e:
                    self._dev = None
                    if attempt:
                        self.update(online=False)
                        raise DriverError(f"Broadlink {self.host}: {e}") from e


# ---------------------------------------------------------------------------
# Global Caché
# ---------------------------------------------------------------------------


def pronto_to_sendir(pronto: str) -> str:
    """Convert Pronto hex to the parameter part of a Global Caché sendir command
    (``freq,repeat,offset,on,off,...``)."""
    words = [int(w, 16) for w in pronto.split()]
    if len(words) < 6 or words[0] != 0:
        raise DriverError("only raw Pronto codes (starting 0000) are supported")
    freq = round(1_000_000 / (words[1] * 0.241246))
    once, rep = words[2], words[3]
    data = words[4:]
    if len(data) != 2 * (once + rep):
        raise DriverError("malformed Pronto code (length mismatch)")
    offset = 2 * once + 1 if rep else 1
    return ",".join(str(x) for x in [freq, 1, offset, *data])


class GlobalCacheIRDriver(IRDriver):
    type_name = "globalcache_ir"
    description = "IR via Global Caché iTach / GC-100 / Flex (TCP 4998)"
    options_schema = [
        {"key": "host", "label": "Global Caché IP", "type": "host", "required": True},
        {"key": "connector", "label": "IR connector", "type": "string", "default": "1:1"},
        {"key": "codes", "label": "IR codes", "type": "codes", "required": True,
         "help": "name -> sendir params, pronto:..., or generated jvc:73:05 / nec:04:08 / nec32:482C807F"},
        {"key": "sequence_delay", "label": "Delay between sequenced codes (s)", "type": "float", "default": 1.0},
    ]
    input_help = "IR: map each input to the name of its code"
    _ids = itertools.count(1)

    def __init__(self, config) -> None:
        super().__init__(config)
        self.host = self.opt("host")
        self.port = int(self.opt("port", 4998))
        self.connector = str(self.opt("connector", "1:1"))
        self._lock = asyncio.Lock()

    def _build(self, code: str) -> str:
        code = code.strip()
        generated = parse_generated(code)
        if generated is not None:
            params = to_sendir_params(generated)
        elif code.lower().startswith("pronto:"):
            params = pronto_to_sendir(code[7:])
        elif code.lower().startswith("sendir,"):
            return code  # full command given verbatim
        else:
            params = code
        return f"sendir,{self.connector},{next(self._ids) % 65535},{params}"

    async def send_code(self, code: str) -> None:
        from .transports import tcp_exchange

        cmd = self._build(code)
        async with self._lock:
            resp = (await tcp_exchange(self.host, self.port, (cmd + "\r").encode(), timeout=5)).decode().strip()
        if not resp.startswith("completeir"):
            self.update(online=bool(resp))
            raise DriverError(f"Global Caché: {resp or 'no reply'}")
        self.update(online=True)
