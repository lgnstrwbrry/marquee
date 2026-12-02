"""Fake device servers speaking real protocols, for driver tests."""

from __future__ import annotations

import asyncio
import hashlib


class FakePJLink:
    """Minimal PJLink class 1 projector."""

    def __init__(self, password: str = "", warmup: float = 0.3, cooldown: float = 0.3) -> None:
        self.password = password
        self.warmup, self.cooldown = warmup, cooldown
        self.power = "0"
        self.input = "31"
        self.mute = "30"
        self.commands: list[str] = []
        self.server: asyncio.base_events.Server | None = None
        self.port = 0

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    def _later(self, delay: float, value: str) -> None:
        async def go() -> None:
            await asyncio.sleep(delay)
            self.power = value

        asyncio.get_running_loop().create_task(go())

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        rnd = "498e4a67"
        writer.write(f"PJLINK {'1 ' + rnd if self.password else '0'}\r".encode())
        await writer.drain()
        try:
            line = (await reader.readuntil(b"\r")).decode().strip()
        except asyncio.IncompleteReadError:
            writer.close()
            return
        if self.password:
            digest, line = line[:32], line[32:]
            if digest != hashlib.md5((rnd + self.password).encode()).hexdigest():
                writer.write(b"PJLINK ERRA\r")
                await writer.drain()
                writer.close()
                return
        cmd, _, param = line[2:].partition(" ")
        self.commands.append(f"{cmd} {param}")
        writer.write(f"%1{cmd}={self._respond(cmd, param)}\r".encode())
        await writer.drain()
        writer.close()

    def _respond(self, cmd: str, param: str) -> str:
        if cmd == "POWR":
            if param == "?":
                return self.power
            if param == "1":
                if self.power == "2":
                    return "ERR3"
                if self.power == "0":
                    self.power = "3"
                    self._later(self.warmup, "1")
                return "OK"
            if param == "0":
                if self.power in ("1", "3"):
                    self.power = "2"
                    self._later(self.cooldown, "0")
                return "OK"
        if cmd == "INPT":
            if param == "?":
                return self.input if self.power == "1" else "ERR3"
            if self.power != "1":
                return "ERR3"
            self.input = param
            return "OK"
        if cmd == "AVMT":
            if param == "?":
                return self.mute
            self.mute = param
            return "OK"
        if cmd == "LAMP":
            return "1234 1"
        return "ERR1"


class FakeDenon:
    """Minimal Denon telnet AVR that echoes state like the real thing."""

    def __init__(self) -> None:
        self.zm = "OFF"
        self.si = "TV"
        self.mv = "40"
        self.mu = "OFF"
        self.received: list[str] = []
        self.writers: list[asyncio.StreamWriter] = []
        self.server: asyncio.base_events.Server | None = None
        self.port = 0

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        for w in self.writers:
            w.close()
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    def push(self, line: str) -> None:
        for w in self.writers:
            w.write((line + "\r").encode())

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.writers.append(writer)
        try:
            while True:
                line = (await reader.readuntil(b"\r")).decode().strip()
                self.received.append(line)
                for out in self._respond(line):
                    writer.write((out + "\r").encode())
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass

    def _respond(self, c: str) -> list[str]:
        if c == "ZM?":
            return [f"ZM{self.zm}"]
        if c in ("ZMON", "ZMOFF"):
            self.zm = c[2:]
            return [c, "PWON" if c == "ZMON" else "PWSTANDBY"]
        if c == "SI?":
            return [f"SI{self.si}"]
        if c.startswith("SI"):
            self.si = c[2:]
            return [c]
        if c == "MV?":
            return [f"MV{self.mv}", "MVMAX 98"]
        if c == "MVUP":
            v = int(self.mv[:2]) + 1
            self.mv = f"{v:02d}"
            return [f"MV{self.mv}"]
        if c.startswith("MV") and c[2:].isdigit():
            self.mv = c[2:]
            return [c]
        if c == "MU?":
            return [f"MU{self.mu}"]
        if c in ("MUON", "MUOFF"):
            self.mu = c[2:]
            return [c]
        if c == "MS?":
            return ["MSDOLBY ATMOS"]
        return []
