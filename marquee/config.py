"""Configuration models and YAML loading.

Secrets never need to live in the YAML file: any ``${VAR}`` or ``${VAR:-default}``
is replaced from the environment before parsing.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


class ConfigError(Exception):
    pass


# ---------------------------------------------------------------------------
# Devices
# ---------------------------------------------------------------------------


class DeviceConfig(BaseModel):
    """A device. Driver-specific settings (host, port, password, ...) sit at the top
    level next to the common fields and are handed to the driver as ``options``."""

    model_config = ConfigDict(extra="allow")

    id: str
    type: str
    name: str | None = None
    room: str | None = None
    #: Built-in icon name (see icons.py) or "custom:<file>"; empty = per-type default.
    icon: str | None = None
    inputs: dict[str, str] = Field(default_factory=dict)
    poll_interval: float = 15.0
    wake_on_lan: str | None = None
    enabled: bool = True

    @property
    def options(self) -> dict[str, Any]:
        return dict(self.model_extra or {})

    @property
    def display_name(self) -> str:
        return self.name or self.id


# ---------------------------------------------------------------------------
# Activities
# ---------------------------------------------------------------------------


class Condition(BaseModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    device: str
    key: str = "power"
    equals: Any = None
    not_equals: Any = None
    in_: list[Any] | None = Field(default=None, alias="in")

    def matches(self, value: Any) -> bool:
        if self.in_ is not None:
            return value in self.in_
        if self.not_equals is not None:
            return value != self.not_equals
        return value == self.equals


class WaitFor(Condition):
    timeout: float = 60.0
    interval: float = 1.0


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # exactly one of these "kinds"
    device: str | None = None
    delay: float | None = None
    wait_for: WaitFor | None = None
    parallel: list["Step"] | None = None

    # command step
    command: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)

    # modifiers
    label: str | None = None
    when: Condition | None = None
    retries: int = 0
    retry_delay: float = 2.0
    continue_on_error: bool = False

    @model_validator(mode="after")
    def _one_kind(self) -> "Step":
        kinds = [k for k in ("device", "delay", "wait_for", "parallel") if getattr(self, k) is not None]
        if len(kinds) != 1:
            raise ValueError(
                "each step needs exactly one of: device (+command), delay, wait_for, parallel"
                f" (got {kinds or 'none'})"
            )
        if self.device is not None and not self.command:
            raise ValueError(f"step for device '{self.device}' is missing 'command'")
        return self

    @property
    def kind(self) -> str:
        for k in ("device", "delay", "wait_for", "parallel"):
            if getattr(self, k) is not None:
                return "command" if k == "device" else k
        raise AssertionError

    def describe(self) -> str:
        if self.label:
            return self.label
        if self.kind == "command":
            arg_txt = ", ".join(f"{k}={v}" for k, v in self.args.items())
            return f"{self.device}: {self.command}" + (f" ({arg_txt})" if arg_txt else "")
        if self.kind == "delay":
            return f"Wait {self.delay:g}s"
        if self.kind == "wait_for":
            w = self.wait_for
            target = w.in_ if w.in_ is not None else (f"!= {w.not_equals}" if w.not_equals is not None else w.equals)
            return f"Wait for {w.device} {w.key} = {target}"
        return f"{len(self.parallel or [])} steps in parallel"

    def command_devices(self) -> list[str]:
        if self.kind == "command":
            return [self.device]  # type: ignore[list-item]
        if self.kind == "parallel":
            out: list[str] = []
            for s in self.parallel or []:
                out.extend(s.command_devices())
            return out
        return []

    def referenced_devices(self) -> list[str]:
        refs = self.command_devices()
        if self.wait_for:
            refs.append(self.wait_for.device)
        if self.when:
            refs.append(self.when.device)
        for s in self.parallel or []:
            refs.extend(s.referenced_devices())
        return refs


Step.model_rebuild()


class Controls(BaseModel):
    model_config = ConfigDict(extra="forbid")

    volume: str | None = None
    transport: str | None = None
    navigation: str | None = None


class QuickButton(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str
    device: str
    command: str
    args: dict[str, Any] = Field(default_factory=dict)


class Activity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    icon: str = "play"
    description: str | None = None
    #: Room this activity runs in. Empty: the room its devices are in (see AppConfig.activity_room).
    room: str | None = None
    start: list[Step]
    stop: list[Step] | None = None
    uses: list[str] = Field(default_factory=list)
    controls: Controls = Field(default_factory=Controls)
    buttons: list[QuickButton] = Field(default_factory=list)

    def devices(self) -> list[str]:
        """Devices this activity owns, in the order they're first commanded."""
        seen: dict[str, None] = {}
        for s in self.start:
            for d in s.command_devices():
                seen.setdefault(d, None)
        for d in self.uses:
            seen.setdefault(d, None)
        return list(seen)


# ---------------------------------------------------------------------------
# Root
# ---------------------------------------------------------------------------


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    host: str = "0.0.0.0"
    port: int = 8080
    api_token: str | None = None
    data_dir: str = "data"
    title: str = "Marquee"
    #: Allow adding/changing devices and activities from the web UI.
    config_editing: bool = True
    #: GitHub "owner/repo" whose Releases provide in-app updates (Pi image).
    update_repo: str | None = None
    #: "stable" or "beta" (beta includes pre-releases).
    update_channel: str | None = None
    #: Colour theme every phone uses unless it picks its own (see THEMES).
    theme: str = "marquee"
    #: Style every phone uses unless it picks its own (see STYLES).
    style: str = "marquee"


THEMES = ["marquee", "midnight", "velvet", "emerald", "lagoon", "drivein", "neon", "silver", "oled", "lightsout",
          "daylight", "popcorn"]
STYLES = ["marquee", "glass", "60s", "70s", "80s", "90s", "00s"]


class RoomConfig(BaseModel):
    """Optional per-room settings. Rooms themselves come from devices' and activities' room."""
    model_config = ConfigDict(extra="forbid")

    name: str
    icon: str | None = None


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    server: ServerConfig = Field(default_factory=ServerConfig)
    devices: list[DeviceConfig] = Field(default_factory=list)
    activities: list[Activity] = Field(default_factory=list)
    rooms: list[RoomConfig] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check_refs(self) -> "AppConfig":
        if self.server.theme not in THEMES:
            raise ValueError(f"server.theme must be one of {THEMES}")
        if self.server.style not in STYLES:
            raise ValueError(f"server.style must be one of {STYLES}")
        names = [r.name.strip() for r in self.rooms]
        if len(names) != len(set(names)):
            raise ValueError("rooms: each room can only be listed once")
        dev_ids = [d.id for d in self.devices]
        dupes = {i for i in dev_ids if dev_ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate device ids: {sorted(dupes)}")
        act_ids = [a.id for a in self.activities]
        dupes = {i for i in act_ids if act_ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate activity ids: {sorted(dupes)}")

        known = set(dev_ids)
        problems: list[str] = []
        for a in self.activities:
            refs: list[str] = []
            for s in (a.start or []) + (a.stop or []):
                refs.extend(s.referenced_devices())
            refs.extend(a.uses)
            refs.extend(x for x in (a.controls.volume, a.controls.transport, a.controls.navigation) if x)
            refs.extend(b.device for b in a.buttons)
            for r in refs:
                if r not in known:
                    problems.append(f"activity '{a.id}' references unknown device '{r}'")
        if problems:
            raise ValueError("; ".join(sorted(set(problems))))
        return self

    def device(self, device_id: str) -> DeviceConfig:
        for d in self.devices:
            if d.id == device_id:
                return d
        raise KeyError(device_id)

    def activity(self, activity_id: str) -> Activity:
        for a in self.activities:
            if a.id == activity_id:
                return a
        raise KeyError(activity_id)

    # -- rooms -------------------------------------------------------------------
    # Each room runs one activity at a time, independently of the others. An activity's
    # room is set explicitly, or taken from its devices when they're all in one room.
    # "" is the house-wide room: used when nothing has a room (so a setup without rooms
    # behaves as before) and for activities that span rooms.

    def room_names(self) -> list[str]:
        """Named rooms: those in the rooms section first, then any other room a device or
        activity mentions, in the order they first appear."""
        seen: dict[str, None] = {}
        for r in self.rooms:
            if r.name.strip():
                seen.setdefault(r.name.strip(), None)
        for d in self.devices:
            if d.room and d.room.strip():
                seen.setdefault(d.room.strip(), None)
        for a in self.activities:
            if a.room and a.room.strip():
                seen.setdefault(a.room.strip(), None)
        return list(seen)

    def room_icons(self) -> dict[str, str]:
        return {r.name.strip(): r.icon for r in self.rooms if r.icon}

    def device_room(self, device_id: str) -> str:
        try:
            return (self.device(device_id).room or "").strip()
        except KeyError:
            return ""

    def activity_room(self, act: Activity) -> str:
        if act.room and act.room.strip():
            return act.room.strip()
        rooms = {self.device_room(d) for d in act.devices()} - {""}
        return rooms.pop() if len(rooms) == 1 else ""


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------



class _Loader(yaml.SafeLoader):
    """safe_load, except a bare ``on`` / ``off`` / ``yes`` / ``no`` used as a mapping *key* stays a
    string. YAML 1.1 (PyYAML) would make ``args: {on: true}`` a boolean key, which breaks mute,
    night mode and other on/off commands; the app writes YAML 1.2, where it's just "on".
    Values keep their meaning (``on: off`` is still False)."""

    def construct_mapping(self, node, deep=False):
        if isinstance(node, yaml.MappingNode):
            for key_node, _ in node.value:
                if isinstance(key_node, yaml.ScalarNode) and key_node.tag == "tag:yaml.org,2002:bool":
                    key_node.tag = "tag:yaml.org,2002:str"
        return super().construct_mapping(node, deep)


def load_yaml(text: str):
    return yaml.load(text, Loader=_Loader)  # noqa: S506 - a SafeLoader subclass

def substitute_env(text: str, env: dict[str, str] | None = None) -> str:
    env = os.environ if env is None else env
    missing: list[str] = []

    def repl(m: re.Match) -> str:
        name, default = m.group(1), m.group(2)
        if name in env:
            return env[name]
        if default is not None:
            return default
        missing.append(name)
        return ""

    # Leave full-line comments alone so documentation like "${NAME}" isn't expanded.
    out = "".join(
        line if line.lstrip().startswith("#") else _ENV_RE.sub(repl, line)
        for line in text.splitlines(keepends=True)
    )
    if missing:
        raise ConfigError(f"environment variables not set: {', '.join(sorted(set(missing)))}")
    return out


def parse_config(text: str, env: dict[str, str] | None = None) -> AppConfig:
    raw = load_yaml(substitute_env(text, env)) or {}
    try:
        cfg = AppConfig.model_validate(raw)
    except ValidationError as e:
        raise ConfigError(str(e)) from e
    if not cfg.server.api_token:
        source = os.environ if env is None else env
        cfg.server.api_token = source.get("MARQUEE_API_TOKEN") or None
    return cfg


def load_config(path: str | Path) -> AppConfig:
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"config file not found: {p}")
    return parse_config(p.read_text(encoding="utf-8"))
