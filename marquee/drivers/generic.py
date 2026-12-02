"""Config-driven drivers for devices without a dedicated driver.

``generic_tcp`` covers line-based IP protocols and **RS-232 through IP-to-serial
bridges** (Global Caché IP2SL / iTach Flex serial on TCP 4999, USR-TCP232,
Waveshare, ser2net on a Pi...). Most projector, display, matrix-switch and
lighting-panel serial protocols fit this model.

``generic_http`` covers smart plugs, relays, screen controllers and anything with
a REST endpoint (Shelly, Tasmota, ESPHome...).

Command strings support ``{arg}`` placeholders filled from the step's ``args``.

generic_tcp example (Epson ESC/VP21 over a serial bridge)::

    - id: epson
      type: generic_tcp
      host: 192.168.1.42
      port: 4999
      eol: "\\r"
      persistent: false
      commands:
        power_on: "PWR ON"
        power_off: "PWR OFF"
        set_input: "SOURCE {code}"     # {code} = resolved input code
        lens_memory: "POPLP {slot}"
      inputs: {hdmi1: "30", hdmi2: "A0"}
      queries:
        - send: "PWR?"
          match: "PWR=(\\d\\d)"
          key: power
          map: {"00": "off", "01": "on", "02": "warming", "03": "cooling", "04": "off"}

generic_http example (Shelly plug)::

    - id: amp_plug
      type: generic_http
      base_url: http://192.168.1.95
      commands:
        power_on:  "GET /relay/0?turn=on"
        power_off: "GET /relay/0?turn=off"
      queries:
        - path: /relay/0
          json_path: ison
          key: power
          map: {true: "on", false: "off"}
"""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx

from .base import Driver, DriverError
from .transports import LineConnection, decode_escapes, tcp_exchange

_KNOWN_CAPS = {
    "power": {"power_on", "power_off", "power_toggle"},
    "input": {"set_input"},
    "volume": {"volume_up", "volume_down", "set_volume"},
    "mute": {"mute", "mute_toggle"},
    "transport": {"play", "pause", "play_pause"},
    "navigation": {"up", "down", "select"},
}


def _fmt(template: str, args: dict[str, Any]) -> str:
    try:
        return template.format(**args)
    except KeyError as e:
        raise DriverError(f"command needs argument {e}") from e


class _ConfigDriverMixin(Driver):
    def _setup_common(self) -> None:
        self.cmd_map: dict[str, Any] = dict(self.opt("commands", {}) or {})
        self.queries: list[dict[str, Any]] = list(self.opt("queries", []) or [])
        self.can_read_state = bool(self.queries)  # type: ignore[misc]
        if not self.can_read_state:
            self.state["assumed"] = True
        names = set(self.cmd_map)
        self.capabilities = frozenset(c for c, cmds in _KNOWN_CAPS.items() if names & cmds)  # type: ignore[misc]

    def extra_commands(self) -> list[str]:
        return list(self.cmd_map)

    def _apply_mapping(self, q: dict[str, Any], raw: Any) -> None:
        # Compare as lower-case strings so YAML true/True/"true" and 1/"01" quirks don't bite.
        mapping = {str(k).lower(): v for k, v in (q.get("map") or {}).items()}
        value = mapping.get(str(raw).lower(), raw)
        if q.get("key") == "input":
            value = self.input_alias(value)
        elif q.get("type") == "number":
            try:
                value = float(value)
            except (TypeError, ValueError):
                return
        self.update(**{q.get("key", "power"): value})

    def _args_for(self, command: str, args: dict[str, Any]) -> dict[str, Any]:
        a = dict(args)
        if command == "set_input" and "input" in a:
            a["code"] = self.resolve_input(a["input"])
        return a

    def _assume(self, command: str, args: dict[str, Any]) -> None:
        if self.can_read_state:
            return
        if command == "power_on":
            self.update(power="on")
        elif command == "power_off":
            self.update(power="off")
        elif command == "set_input" and "input" in args:
            self.update(input=args["input"])


class GenericTCPDriver(_ConfigDriverMixin):
    type_name = "generic_tcp"
    description = "Any line-based TCP protocol, incl. RS-232 via IP-to-serial bridges"
    options_schema = [
        {"key": "host", "label": "Host / bridge IP", "type": "host", "required": True},
        {"key": "port", "label": "Port", "type": "int", "required": True, "help": "Global Caché serial = 4999"},
        {"key": "eol", "label": "Line ending", "type": "string", "default": "\\r"},
        {"key": "persistent", "label": "Keep connection open", "type": "bool", "default": False},
        {"key": "commands", "label": "Commands", "type": "map",
         "help": "name -> string to send; {arg} placeholders, {code} = input code for set_input"},
        {"key": "queries", "label": "Status queries", "type": "yaml",
         "help": "list of {send, match (regex), key, map}"},
    ]
    input_help = "Codes substituted as {code} in your set_input command"

    def __init__(self, config) -> None:
        super().__init__(config)
        self._setup_common()
        self.host = self.opt("host")
        self.port = int(self.opt("port"))
        self.eol = decode_escapes(str(self.opt("eol", "\\r")))
        self.reply_eol = decode_escapes(str(self.opt("reply_eol", self.opt("eol", "\\r"))))
        self.persistent = bool(self.opt("persistent", False))
        self.timeout = float(self.opt("timeout", 3))
        self.expect_reply = bool(self.opt("expect_reply", True))
        self.command_delay = float(self.opt("command_delay", 0.1))
        self._compiled = [(q, re.compile(q["match"])) for q in self.queries if q.get("match")]
        self._lock = asyncio.Lock()
        self.conn: LineConnection | None = None
        if self.persistent:
            self.conn = LineConnection(
                self.host, self.port, self._on_line, eol=self.reply_eol, name=f"tcp:{self.id}",
                on_state=lambda up: self.update(online=up), min_send_interval=self.command_delay,
            )

    async def start(self) -> None:
        if self.conn:
            await self.conn.start()

    async def stop(self) -> None:
        if self.conn:
            await self.conn.close()

    def _on_line(self, line: str) -> None:
        for q, rx in self._compiled:
            m = rx.search(line)
            if m:
                self._apply_mapping(q, m.group(1) if m.groups() else m.group(0))

    async def _send(self, text: str) -> str:
        payload = decode_escapes(text)
        if not payload.endswith(self.eol):
            payload += self.eol
        if self.conn:
            await self.conn.send(payload)
            return ""
        async with self._lock:
            try:
                reply = await tcp_exchange(
                    self.host, self.port, payload,
                    read_until=self.reply_eol if self.expect_reply else None, timeout=self.timeout,
                )
            except DriverError:
                self.update(online=False)
                raise
            await asyncio.sleep(self.command_delay)
        self.update(online=True)
        line = reply.decode("latin-1", "replace").strip()
        if line:
            self._on_line(line)
        return line

    async def refresh(self) -> None:
        for q in self.queries:
            if q.get("send"):
                await self._send(q["send"])

    async def run_custom(self, command: str, **args: Any) -> Any:
        if command not in self.cmd_map:
            return await super().run_custom(command, **args)
        spec = self.cmd_map[command]
        a = self._args_for(command, args)
        replies = []
        for part in spec if isinstance(spec, list) else [spec]:
            replies.append(await self._send(_fmt(str(part), a)))
        self._assume(command, args)
        return replies[-1] if replies else None


class GenericHTTPDriver(_ConfigDriverMixin):
    type_name = "generic_http"
    description = "Any HTTP/REST device: smart plugs, relays, screen controllers"
    options_schema = [
        {"key": "base_url", "label": "Base URL", "type": "string", "required": True, "help": "http://192.168.1.95"},
        {"key": "commands", "label": "Commands", "type": "map", "help": "name -> 'GET /relay/0?turn=on'"},
        {"key": "queries", "label": "Status queries", "type": "yaml", "help": "list of {path, json_path or match, key, map}"},
        {"key": "headers", "label": "Headers", "type": "map"},
    ]

    def __init__(self, config) -> None:
        super().__init__(config)
        self._setup_common()
        self.base_url = str(self.opt("base_url", "")).rstrip("/")
        self.client = httpx.AsyncClient(
            timeout=float(self.opt("timeout", 5)),
            headers=dict(self.opt("headers", {}) or {}),
            verify=bool(self.opt("verify_tls", True)),
        )

    async def stop(self) -> None:
        await self.client.aclose()

    def _url(self, path: str) -> str:
        return path if re.match(r"https?://", path) else self.base_url + path

    async def _request(self, spec: Any, a: dict[str, Any]) -> httpx.Response:
        if isinstance(spec, str):
            method, _, path = spec.partition(" ")
            if not path:
                method, path = "GET", method
            req: dict[str, Any] = {"method": method.upper(), "url": _fmt(path, a)}
        else:
            req = {"method": str(spec.get("method", "GET")).upper(), "url": _fmt(spec.get("path") or spec["url"], a)}
            if "json" in spec:
                req["json"] = _fill(spec["json"], a)
            if "data" in spec:
                req["content"] = _fmt(str(spec["data"]), a)
            if "params" in spec:
                req["params"] = _fill(spec["params"], a)
        try:
            r = await self.client.request(req.pop("method"), self._url(req.pop("url")), **req)
            r.raise_for_status()
        except httpx.HTTPError as e:
            self.update(online=False)
            raise DriverError(f"HTTP {self.id}: {e}") from e
        self.update(online=True)
        return r

    async def refresh(self) -> None:
        for q in self.queries:
            r = await self._request(q.get("request") or f"GET {q.get('path', '')}", {})
            if "json_path" in q:
                value: Any = r.json()
                for part in str(q["json_path"]).split("."):
                    value = value[int(part)] if isinstance(value, list) else value.get(part)
                self._apply_mapping(q, value)
            elif "match" in q:
                m = re.search(q["match"], r.text)
                if m:
                    self._apply_mapping(q, m.group(1) if m.groups() else m.group(0))

    async def run_custom(self, command: str, **args: Any) -> Any:
        if command not in self.cmd_map:
            return await super().run_custom(command, **args)
        spec = self.cmd_map[command]
        a = self._args_for(command, args)
        for part in spec if isinstance(spec, list) else [spec]:
            await self._request(part, a)
        self._assume(command, args)
        if self.can_read_state:
            try:
                await self.refresh()
            except DriverError:
                pass


def _fill(obj: Any, a: dict[str, Any]) -> Any:
    if isinstance(obj, str):
        # A string that is exactly "{arg}" keeps the arg's type (numbers stay numbers).
        m = re.fullmatch(r"\{(\w+)\}", obj)
        if m and m.group(1) in a:
            return a[m.group(1)]
        return _fmt(obj, a)
    if isinstance(obj, dict):
        return {k: _fill(v, a) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_fill(v, a) for v in obj]
    return obj
