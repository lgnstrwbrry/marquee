"""Driver base class.

A driver turns standard commands (``power_on``, ``set_input`` ...) into whatever a
specific device speaks. Commands are plain ``async def cmd_<name>(self, **args)``
methods. They are discovered automatically and exposed to activities, the API and
the UI.
"""

from __future__ import annotations

import asyncio

import inspect
import json
import logging
import os
from pathlib import Path
from typing import Any, Callable, ClassVar

from ..config import DeviceConfig

_MISSING = object()


def _default_icon(type_name: str) -> str:
    from ..icons import default_icon

    return default_icon(type_name)

# Well-known command names. Drivers don't have to implement all of them, but when
# they do, these names keep activities and the remote UI brand-agnostic.
STANDARD_COMMANDS = (
    "power_on", "power_off", "power_toggle", "set_input",
    "volume_up", "volume_down", "set_volume", "mute", "mute_toggle",
    "play", "pause", "play_pause", "stop", "next", "previous", "rewind", "fast_forward",
    "up", "down", "left", "right", "select", "back", "home", "menu", "info",
    "launch_app", "scene", "brightness", "color",
)

POWER_STATES = ("on", "off", "warming", "cooling", "unknown")


class DriverError(Exception):
    """A device refused or failed a command."""


class UnsupportedCommand(DriverError):
    pass


class Driver:
    type_name: ClassVar[str] = ""
    description: ClassVar[str] = ""
    #: power, input, volume, mute, transport, navigation, lighting, apps,
    #: touchpad (native swipe gestures), keyboard (text entry), now_playing
    capabilities: ClassVar[frozenset[str]] = frozenset()
    #: False for fire-and-forget devices (IR, some LAN APIs): state is *assumed*
    #: from the last command sent instead of read back from the device.
    can_read_state: ClassVar[bool] = True
    #: True when power_on/power_off are discrete and safe to repeat (e.g. IR with
    #: separate on/off codes). Then they're always sent, even if the assumed
    #: state says the device is already in that state, so drift self-corrects.
    idempotent_power: ClassVar[bool] = False

    #: Form fields for the web UI's device editor. Each entry:
    #: {key, label, type, required?, default?, help?, choices?}
    #: types: string, host, int, float, bool, secret, select, map, codes, yaml
    options_schema: ClassVar[list[dict[str, Any]]] = []
    #: Suggested native input codes, label -> code, offered in the inputs editor.
    input_presets: ClassVar[dict[str, str]] = {}
    input_help: ClassVar[str] = ""
    #: Hint for the device editor, e.g. setup steps on the device itself.
    setup_help: ClassVar[str] = ""
    #: True when the driver implements pair_start/pair_finish (UI shows "Pair").
    supports_pairing: ClassVar[bool] = False

    def __init__(self, config: DeviceConfig) -> None:
        self.config = config
        self.id = config.id
        self.name = config.display_name
        self.options = config.options
        self.inputs = dict(config.inputs)
        self.log = logging.getLogger(f"marquee.device.{self.id}")
        self.state: dict[str, Any] = {"power": "unknown", "online": None}
        if not self.can_read_state:
            self.state["assumed"] = True
        self._listeners: list[Callable[["Driver", dict[str, Any]], None]] = []
        #: Private per-device folder (tokens, keys, certificates), set by the DeviceManager.
        self.storage: Path | None = None

    # -- options -------------------------------------------------------------

    def opt(self, key: str, default: Any = _MISSING) -> Any:
        if key in self.options and self.options[key] is not None:
            return self.options[key]
        if default is _MISSING:
            raise DriverError(f"device '{self.id}' ({self.type_name}) requires option '{key}'")
        return default

    # -- lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        """Open persistent connections, if the driver uses any."""

    async def stop(self) -> None:
        """Close connections."""

    async def refresh(self) -> None:
        """Poll the device and call :meth:`update` with what was read."""

    # -- pairing / stored credentials -------------------------------------------

    def _store_path(self) -> Path:
        if self.storage is None:
            raise DriverError(f"device '{self.id}' has no storage folder")
        self.storage.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.storage, 0o700)
        except OSError:
            pass
        return self.storage / "credentials.json"

    def load_credential(self, name: str) -> Any:
        try:
            return json.loads(self._store_path().read_text()).get(name)
        except (OSError, ValueError, DriverError):
            return None

    def save_credential(self, name: str, value: Any) -> None:
        p = self._store_path()
        try:
            data = json.loads(p.read_text())
        except (OSError, ValueError):
            data = {}
        data[name] = value
        tmp = p.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, p)

    async def pair_start(self) -> dict[str, Any]:
        """Begin pairing. Returns {"message": str, "needs_code": bool}."""
        raise UnsupportedCommand(f"{self.type_name} devices don't need pairing")

    async def pair_finish(self, code: str | None = None) -> dict[str, Any]:
        """Complete pairing. Returns {"message": str, "done": bool, "needs_code"?: bool}."""
        raise UnsupportedCommand(f"{self.type_name} devices don't need pairing")

    #: True when the driver can learn IR codes from a remote (UI shows "Learn").
    supports_learning: ClassVar[bool] = False

    async def learn_code(self, timeout: float = 20) -> str:
        raise UnsupportedCommand(f"{self.type_name} devices can't learn codes")

    # -- media extras (Remote screen) -------------------------------------------

    async def apps(self) -> list[dict[str, str]]:
        """Installed apps as [{"id", "name"}] for the app launcher."""
        return []

    async def artwork(self) -> tuple[bytes, str] | None:
        """Now-playing artwork as (bytes, mimetype)."""
        return None

    # -- state ---------------------------------------------------------------

    def on_change(self, listener: Callable[["Driver", dict[str, Any]], None]) -> None:
        self._listeners.append(listener)

    def update(self, **values: Any) -> None:
        changed = {k: v for k, v in values.items() if self.state.get(k, _MISSING) != v}
        if not changed:
            return
        self.state.update(changed)
        for fn in self._listeners:
            try:
                fn(self, changed)
            except Exception:  # pragma: no cover - listener bugs must not break drivers
                self.log.exception("state listener failed")

    # -- inputs --------------------------------------------------------------

    def resolve_input(self, name: str) -> str:
        """Friendly input name (``appletv``) -> native code (``SIMPLAY``)."""
        return str(self.inputs.get(name, name))

    async def list_inputs(self) -> list[dict[str, str]]:
        """Inputs read from the device itself, [{"code", "name"}]: the names you gave them on
        the device where the protocol has them. Default: none (the presets cover it)."""
        return []

    async def input_choices(self) -> dict[str, Any]:
        """Every input to offer in pickers. Merged by native code: your own names from the
        config first, then what the device reports, then the driver's standard list. ``value``
        is what a set_input step stores (your name when you have one, else the code)."""
        by_code: dict[str, dict[str, Any]] = {}

        def add(code: Any, name: str, source: str) -> None:
            key = str(code).lower()
            c = by_code.get(key)
            if c is None:
                by_code[key] = {"value": str(code), "code": str(code), "name": name, "source": source}
            elif source == "device" and c["source"] != "device":
                c["detail"] = name            # the device's own label, next to your name / the preset
        for alias, code in self.inputs.items():
            by_code[str(code).lower()] = {"value": alias, "code": str(code), "name": alias, "source": "config"}
        error, live = None, []
        try:
            live = await asyncio.wait_for(self.list_inputs(), 6)
        except Exception as e:                 # off, asleep, unreachable: the presets still work
            error = str(e) or type(e).__name__
        for i in live:
            add(i["code"], i.get("name") or str(i["code"]), "device")
        for label, code in self.input_presets.items():
            key = str(code).lower()
            if key in by_code:
                by_code[key].setdefault("preset", label)
            else:
                add(code, label, "preset")
        return {"inputs": list(by_code.values()), "live": bool(live), "error": error}

    def input_alias(self, native: Any) -> Any:
        """Native code -> friendly name, when an alias exists."""
        for alias, code in self.inputs.items():
            if str(code).lower() == str(native).lower():
                return alias
        return native

    # -- commands ------------------------------------------------------------

    def extra_commands(self) -> list[str]:
        """Commands defined in configuration rather than code (generic drivers)."""
        return []

    def commands(self) -> list[str]:
        names = [n[4:] for n, _ in inspect.getmembers(self, inspect.iscoroutinefunction) if n.startswith("cmd_")]
        if "power" not in self.capabilities and "power_toggle" in names:
            names.remove("power_toggle")
        for c in self.extra_commands():
            if c not in names:
                names.append(c)
        std = [c for c in STANDARD_COMMANDS if c in names]
        return std + sorted(c for c in names if c not in std)

    def volume_range(self) -> dict[str, float] | None:
        """{min, max, step} for the remote's volume slider, in the units of ``state.volume`` and
        ``set_volume``. None (the default) when there is no absolute level to set (IR, CEC...)."""
        return None

    def arg_choices(self, command: str, arg: str) -> list[str] | None:
        """Values to offer for a command's argument (a picker in the app). None = free entry."""
        if command == "set_input" and arg == "input":
            return list(self.inputs) or None
        return None

    def command_args(self) -> dict[str, list[dict[str, Any]]]:
        """What each command takes, read from its ``cmd_`` signature, so the app can ask for it:
        {command: [{name, type: text|int|number|bool, required, default?, choices?, help?}]}."""
        out: dict[str, list[dict[str, Any]]] = {}
        for c in self.commands():
            method = getattr(self, f"cmd_{c}", None)
            if method is None:
                continue
            specs = []
            for p in inspect.signature(method).parameters.values():
                if p.name == "force" or p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
                    continue
                ann = str(p.annotation if p.annotation is not p.empty else "")
                kind = ("bool" if "bool" in ann else "int" if "int" in ann
                        else "number" if "float" in ann else "text")
                spec: dict[str, Any] = {"name": p.name, "type": kind, "required": p.default is p.empty}
                if p.default is not p.empty and isinstance(p.default, (str, int, float, bool)):
                    spec["default"] = p.default
                choices = self.arg_choices(c, p.name)
                if choices:
                    spec["choices"] = [str(x) for x in choices]
                specs.append(spec)
            if specs:
                doc = inspect.getdoc(method)
                if doc:
                    specs[0]["help"] = doc.splitlines()[0]
                out[c] = specs
        return out

    async def execute(self, command: str, /, **args: Any) -> Any:
        method = getattr(self, f"cmd_{command}", None)
        if method is not None:
            return await method(**args)
        return await self.run_custom(command, **args)

    async def run_custom(self, command: str, **args: Any) -> Any:
        raise UnsupportedCommand(f"{self.type_name} device '{self.id}' has no command '{command}'")

    # Default power_toggle in terms of power_on/power_off when the driver has both.
    async def cmd_power_toggle(self) -> None:
        if self.state.get("power") == "on":
            await self.execute("power_off")
        else:
            await self.execute("power_on")

    @classmethod
    def schema(cls) -> dict[str, Any]:
        return {
            "type": cls.type_name,
            "description": cls.description,
            "capabilities": sorted(cls.capabilities),
            "options": cls.options_schema,
            "input_presets": cls.input_presets,
            "input_help": cls.input_help,
            "setup_help": cls.setup_help,
            "can_read_state": cls.can_read_state,
            "supports_pairing": cls.supports_pairing,
            "supports_learning": cls.supports_learning,
        }

    # -- description for the API ---------------------------------------------

    def wake_macs(self) -> list[str]:
        """MAC addresses to wake before power_on: the configured one plus any the driver learned."""
        macs = [self.config.wake_on_lan, self.load_credential("mac") if self.storage else None]
        return [m for m in dict.fromkeys(str(x).upper() for x in macs if x)]

    def describe(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "type": self.type_name,
            "room": self.config.room,
            "icon": self.config.icon or _default_icon(self.type_name),
            "capabilities": sorted(self.capabilities),
            "commands": self.commands(),
            "command_args": self.command_args(),
            "volume_range": self.volume_range() if "set_volume" in self.commands() else None,
            "inputs": list(self.inputs),
            "can_read_state": self.can_read_state,
            "supports_pairing": self.supports_pairing,
            "supports_learning": self.supports_learning,
            "state": dict(self.state),
        }
