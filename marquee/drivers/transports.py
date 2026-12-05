"""Network transports shared by drivers: TCP (one-shot and persistent), UDP, Wake-on-LAN."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import socket
import subprocess
from typing import Awaitable, Callable

from .base import DriverError

log = logging.getLogger(__name__)


def decode_escapes(s: str) -> bytes:
    r"""Turn a config string like ``"PWR ON\r"`` or ``"hex:0D0A"`` into bytes."""
    if s.lower().startswith("hex:"):
        return bytes.fromhex(re.sub(r"[\s:]", "", s[4:]))
    return s.encode("latin-1").decode("unicode_escape").encode("latin-1")


async def tcp_exchange(
    host: str,
    port: int,
    payload: bytes,
    *,
    read_until: bytes | None = b"\r",
    timeout: float = 5.0,
) -> bytes:
    """Open a connection, send ``payload``, optionally read one reply, close."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, asyncio.TimeoutError) as e:
        raise DriverError(f"cannot connect to {host}:{port}: {e or 'timeout'}") from e
    try:
        writer.write(payload)
        await writer.drain()
        if read_until is None:
            return b""
        return await asyncio.wait_for(reader.readuntil(read_until), timeout)
    except asyncio.IncompleteReadError as e:
        return e.partial
    except (OSError, asyncio.TimeoutError) as e:
        raise DriverError(f"no reply from {host}:{port}: {e or 'timeout'}") from e
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass


class LineConnection:
    """A persistent TCP connection that reads delimited lines in the background.

    Used for devices that push unsolicited status (Denon/Marantz, many RS-232
    bridges). Reconnects with backoff; ``send`` waits briefly for a connection.
    """

    def __init__(
        self,
        host: str,
        port: int,
        on_line: Callable[[str], Awaitable[None] | None],
        *,
        eol: bytes = b"\r",
        name: str = "",
        encoding: str = "latin-1",
        connect_timeout: float = 5.0,
        on_state: Callable[[bool], None] | None = None,
        min_send_interval: float = 0.0,
    ) -> None:
        self.host, self.port = host, port
        self.on_line, self.on_state = on_line, on_state
        self.eol, self.encoding = eol, encoding
        self.name = name or f"{host}:{port}"
        self.connect_timeout = connect_timeout
        self.min_send_interval = min_send_interval
        self._writer: asyncio.StreamWriter | None = None
        self._task: asyncio.Task | None = None
        self._connected = asyncio.Event()
        self._send_lock = asyncio.Lock()
        self._last_send = 0.0
        self._closing = False

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    async def start(self) -> None:
        self._closing = False
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name=f"line:{self.name}")

    async def close(self) -> None:
        self._closing = True
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        self._drop()

    def _drop(self) -> None:
        if self._writer:
            self._writer.close()
        self._writer = None
        if self._connected.is_set():
            self._connected.clear()
            if self.on_state:
                self.on_state(False)

    async def _run(self) -> None:
        backoff = 1.0
        while not self._closing:
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(self.host, self.port), self.connect_timeout
                )
            except (OSError, asyncio.TimeoutError) as e:
                log.debug("%s: connect failed (%s), retry in %.0fs", self.name, e, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
                continue
            backoff = 1.0
            self._writer = writer
            self._connected.set()
            if self.on_state:
                self.on_state(True)
            log.info("%s: connected", self.name)
            try:
                while True:
                    raw = await reader.readuntil(self.eol)
                    line = raw.rstrip(b"\r\n").decode(self.encoding, "replace").strip()
                    if line:
                        res = self.on_line(line)
                        if asyncio.iscoroutine(res):
                            await res
            except (asyncio.IncompleteReadError, OSError) as e:
                log.info("%s: disconnected (%s)", self.name, type(e).__name__)
            except asyncio.LimitOverrunError:
                log.warning("%s: oversized line, reconnecting", self.name)
            finally:
                self._drop()
            if not self._closing:
                await asyncio.sleep(1.0)

    async def send(self, line: str | bytes, wait: float = 5.0) -> None:
        if self._task is None:
            await self.start()
        try:
            await asyncio.wait_for(self._connected.wait(), wait)
        except asyncio.TimeoutError as e:
            raise DriverError(f"{self.name}: not connected") from e
        data = line if isinstance(line, bytes) else line.encode(self.encoding)
        if not data.endswith(self.eol):
            data += self.eol
        async with self._send_lock:
            loop = asyncio.get_running_loop()
            gap = self.min_send_interval - (loop.time() - self._last_send)
            if gap > 0:
                await asyncio.sleep(gap)
            if not self._writer:
                raise DriverError(f"{self.name}: not connected")
            try:
                self._writer.write(data)
                await self._writer.drain()
            except OSError as e:
                self._drop()
                raise DriverError(f"{self.name}: send failed: {e}") from e
            self._last_send = loop.time()


async def udp_send(host: str, port: int, payload: bytes, *, broadcast: bool = False) -> None:
    """Send one UDP datagram.

    Uses a plain non-blocking sendto: the server runs on uvloop, which doesn't implement
    loop.sock_sendto() (it raised NotImplementedError, so Wake-on-LAN never left the Pi)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        if broadcast:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setblocking(False)
        for _ in range(20):  # a full send buffer clears in milliseconds
            try:
                sock.sendto(payload, (host, port))
                return
            except BlockingIOError:
                await asyncio.sleep(0.01)
        raise DriverError(f"UDP send to {host}:{port} failed: send buffer full")
    except OSError as e:
        raise DriverError(f"UDP send to {host}:{port} failed: {e}") from e
    finally:
        sock.close()


def magic_packet(mac: str) -> bytes:
    clean = re.sub(r"[^0-9A-Fa-f]", "", mac)
    if len(clean) != 12:
        raise DriverError(f"invalid MAC address for Wake-on-LAN: {mac}")
    return b"\xff" * 6 + bytes.fromhex(clean) * 16


async def wake_on_lan(mac: str, broadcast: str = "255.255.255.255", port: int = 9) -> None:
    pkt = magic_packet(mac)
    await udp_send(broadcast, port, pkt, broadcast=True)


def local_ipv4_networks() -> list[ipaddress.IPv4Network]:
    """IPv4 networks of this machine's interfaces (empty if `ip` isn't available)."""
    try:
        out = subprocess.run(["ip", "-j", "-4", "addr", "show"], capture_output=True, text=True, timeout=3).stdout
        nets = []
        for link in json.loads(out or "[]"):
            for a in link.get("addr_info", []):
                if a.get("family") == "inet" and a.get("scope") != "host":
                    nets.append(ipaddress.ip_network(f"{a['local']}/{a['prefixlen']}", strict=False))
        return nets
    except Exception:
        return []


def wake_targets(host: str | None = None, broadcast: str | None = None,
                 networks: list[ipaddress.IPv4Network] | None = None) -> list[str]:
    """Where to send a magic packet so it reaches a device on the local network.

    255.255.255.255 leaves through one interface only (the default route), so also use
    the directed broadcast of the network the device is on, and the device's own
    address (works while its address is still in the ARP cache, as it is after use)."""
    targets = [broadcast or "255.255.255.255"]
    try:
        ip = ipaddress.IPv4Address(host) if host else None
    except ValueError:
        ip = None  # a host name: broadcasts only
    if ip is not None:
        nets = networks if networks is not None else local_ipv4_networks()
        on_link = [n for n in nets if ip in n] or [ipaddress.ip_network(f"{ip}/24", strict=False)]
        targets += [str(n.broadcast_address) for n in on_link] + [str(ip)]
    return list(dict.fromkeys(targets))


async def wake_device(macs, host: str | None = None, broadcast: str | None = None) -> int:
    """Send magic packets for each MAC to every wake target on ports 9 and 7.
    Returns how many were sent; raises only if none could be sent."""
    macs = [m for m in dict.fromkeys(m for m in (macs if isinstance(macs, (list, tuple, set)) else [macs]) if m)]
    sent, errors = 0, []
    for mac in macs:
        pkt = magic_packet(mac)
        for target in wake_targets(host, broadcast):
            for port in (9, 7):
                try:
                    await udp_send(target, port, pkt, broadcast=True)
                    sent += 1
                except DriverError as e:
                    errors.append(str(e))
    if macs and not sent:
        raise DriverError("could not send Wake-on-LAN: " + "; ".join(dict.fromkeys(errors)))
    return sent


def neighbor_mac(ip: str, arp_table: str | None = None) -> str | None:
    """The MAC this machine has seen for `ip` (from the kernel's ARP table), if any."""
    if arp_table is None:
        try:
            arp_table = open("/proc/net/arp").read()
        except OSError:
            return None
    for line in arp_table.splitlines()[1:]:
        f = line.split()
        if len(f) >= 4 and f[0] == ip and f[2] != "0x0" and f[3] != "00:00:00:00:00:00":
            return f[3].upper()
    return None


async def tcp_query(
    host: str,
    port: int,
    payload: bytes | None,
    *,
    accept: Callable[[str], bool] | None = None,
    terminators: bytes = b"\r\n",
    timeout: float = 4.0,
    encoding: str = "latin-1",
) -> str:
    """Open a connection, send ``payload`` and return the first reply line that
    ``accept`` approves (echoes, banners and unsolicited status lines are skipped).
    With ``accept=None`` nothing is read."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except (OSError, asyncio.TimeoutError) as e:
        raise DriverError(f"cannot connect to {host}:{port}: {e or 'timeout'}") from e
    try:
        if payload:
            writer.write(payload)
            await writer.drain()
        if accept is None:
            return ""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        buf = b""
        split = re.compile(b"[" + re.escape(terminators) + b"]")
        while True:
            parts = split.split(buf)
            buf = parts.pop()  # incomplete tail
            for raw in parts:
                line = raw.decode(encoding, "replace").strip()
                if line and accept(line):
                    return line
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise DriverError(f"no reply from {host}:{port}")
            chunk = await asyncio.wait_for(reader.read(1024), remaining)
            if not chunk:
                tail = buf.decode(encoding, "replace").strip()
                if tail and accept(tail):
                    return tail
                raise DriverError(f"{host}:{port} closed the connection")
            buf += chunk
    except asyncio.TimeoutError as e:
        raise DriverError(f"no reply from {host}:{port}") from e
    except OSError as e:
        raise DriverError(f"{host}:{port}: {e}") from e
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
