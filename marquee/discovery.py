"""Find AV gear on the local network: IP, MAC, brand, model, open control ports, a suggested type.

Runs only when asked (Settings > Devices > Scan network) and needs no root:

1. Sweep the Pi's own subnet with a quick TCP connect to each address. To try an address, the
   kernel first has to ARP for it, so afterwards /proc/net/arp holds the MAC of everything on
   the subnet that's awake, even hosts that refuse the connection.
2. Probe the live hosts on the control ports Marquee's drivers use (60128 Integra, 20554 JVC,
   8060 Roku, 1400 Sonos, ...).
3. Meanwhile listen for devices that announce themselves: SSDP/UPnP (Roku, Sonos, LG, Denon,
   Yamaha, Sony, Hue...), mDNS (Apple TV, Android/Google TV, Chromecast, Kodi), Integra/Onkyo's
   own eISCP query, and BroadLink discovery. These give names and models.
4. MAC -> brand from the IEEE list (netaddr), then guess the Marquee device type.

Only the local subnet: ARP and multicast don't cross routers. Bigger subnets than /22 are
limited to the /24 the Pi is in.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import socket
import struct
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# control port -> (driver type it suggests, label)
PORTS: dict[int, tuple[str | None, str]] = {
    60128: ("integra", "eISCP"),
    20554: ("jvc", "JVC"),
    8060: ("roku", "Roku ECP"),
    1400: ("sonos", "Sonos"),
    9529: ("zidoo", "Zidoo"),
    4352: ("pjlink", "PJLink"),
    3629: ("epson", "Epson ESC/VP.net"),
    53595: ("sony_projector", "Sony ADCP"),
    3000: (None, "LG webOS"),
    3001: (None, "LG webOS"),
    8002: (None, "Samsung TV"),
    14999: ("anthem", "Anthem"),
    4998: ("globalcache_ir", "Global Caché"),
    5555: (None, "ADB"),
    6466: ("androidtv", "Android TV Remote"),
    7000: (None, "AirPlay"),
    9090: ("kodi", "Kodi JSON-RPC"),
    23: (None, "telnet"),
    80: (None, "HTTP"),
}
SWEEP_PORT = 80
MDNS_TYPES = ["_companion-link._tcp.local.", "_airplay._tcp.local.", "_androidtvremote2._tcp.local.",
              "_googlecast._tcp.local.", "_sonos._tcp.local.", "_xbmc-jsonrpc-h._tcp.local.",
              "_hue._tcp.local."]
MAX_HOSTS = 1022


@dataclass
class Found:
    ip: str
    mac: str | None = None
    vendor: str | None = None
    name: str | None = None
    model: str | None = None
    manufacturer: str | None = None
    ports: set[int] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)
    services: set[str] = field(default_factory=set)
    hints: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        guess = guess_type(self)
        return {
            "ip": self.ip, "mac": self.mac, "vendor": self.vendor, "name": self.name, "model": self.model,
            "manufacturer": self.manufacturer, "ports": sorted(self.ports),
            "port_labels": list(dict.fromkeys(PORTS[p][1] for p in sorted(self.ports) if p in PORTS and p not in (80, 23))),
            "sources": sorted(self.sources), "type": guess,
            "private_mac": bool(self.mac and int(self.mac.split(":")[0], 16) & 0x02),
        }


# ------------------------------------------------------------------ networks

def local_networks() -> list[tuple[ipaddress.IPv4Interface, str]]:
    """The Pi's IPv4 networks (interface address/prefix, interface name), skipping loopback,
    Docker bridges and link-local."""
    nets: list[tuple[ipaddress.IPv4Interface, str]] = []
    try:
        out = subprocess.run(["ip", "-4", "-o", "addr", "show", "scope", "global"],
                             capture_output=True, text=True, timeout=3).stdout
        for line in out.splitlines():
            m = re.search(r"^\d+:\s+(\S+)\s+inet\s+(\S+)", line)
            if not m:
                continue
            ifname, cidr = m.group(1), m.group(2)
            if ifname.startswith(("docker", "br-", "veth", "virbr", "tailscale", "wg", "zt")):
                continue
            iface = ipaddress.IPv4Interface(cidr)
            if not iface.ip.is_link_local:
                nets.append((iface, ifname))
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    if not nets:                                   # no `ip`: take the default route's address, /24
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("192.0.2.1", 9))        # TEST-NET: nothing is sent
                nets.append((ipaddress.IPv4Interface(f"{s.getsockname()[0]}/24"), ""))
        except OSError:
            pass
    return nets


def hosts_to_sweep(iface: ipaddress.IPv4Interface) -> list[str]:
    net = iface.network
    if net.num_addresses > MAX_HOSTS + 2:
        net = ipaddress.IPv4Network(f"{iface.ip}/24", strict=False)
    return [str(h) for h in net.hosts() if h != iface.ip]


def read_neighbors() -> dict[str, str]:
    """IP -> MAC from the kernel's ARP table (complete entries only)."""
    out: dict[str, str] = {}
    try:
        for line in Path("/proc/net/arp").read_text().splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 4 and parts[2] == "0x2" and parts[3] != "00:00:00:00:00:00":
                out[parts[0]] = parts[3].upper()
    except OSError:
        pass
    return out


def vendor_of(mac: str | None) -> str | None:
    if not mac:
        return None
    if int(mac.split(":")[0], 16) & 0x02:
        return None                                 # randomised (phones, laptops)
    try:
        from netaddr import EUI
        org = EUI(mac).oui.registration().org
    except Exception:
        return None
    return re.sub(r",?\s*(Inc|Ltd|Co|Corp|Corporation|K\.K|LLC|GmbH|S\.A|AG|Limited)\.?$", "", org.strip(), flags=re.I).strip(" ,.")


# ------------------------------------------------------------------ probes

async def _connect(ip: str, port: int, timeout: float) -> bool:
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout)
    except (OSError, asyncio.TimeoutError):
        return False
    w.close()
    try:
        await w.wait_closed()
    except Exception:
        pass
    return True


async def sweep(hosts: list[str], timeout: float = 0.35, limit: int = 256) -> set[str]:
    """Touch every address once so the kernel ARPs for it; return those that accepted."""
    sem = asyncio.Semaphore(limit)
    up: set[str] = set()

    async def one(ip):
        async with sem:
            if await _connect(ip, SWEEP_PORT, timeout):
                up.add(ip)
    await asyncio.gather(*(one(h) for h in hosts))
    return up


async def probe_ports(hosts: list[str], ports=tuple(PORTS), timeout: float = 0.6, limit: int = 256) -> dict[str, set[int]]:
    sem = asyncio.Semaphore(limit)
    found: dict[str, set[int]] = {h: set() for h in hosts}

    async def one(ip, port):
        async with sem:
            if await _connect(ip, port, timeout):
                found[ip].add(port)
    await asyncio.gather(*(one(h, p) for h in hosts for p in ports))
    return found


class _Collector(asyncio.DatagramProtocol):
    def __init__(self):
        self.replies: list[tuple[bytes, str]] = []

    def datagram_received(self, data, addr):
        self.replies.append((data, addr[0]))


async def _udp(send: list[tuple[bytes, tuple[str, int]]], listen: float, bind_port: int = 0,
               broadcast: bool = False, multicast_ttl: int | None = None) -> list[tuple[bytes, str]]:
    loop = asyncio.get_running_loop()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if broadcast:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    if multicast_ttl:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, multicast_ttl)
    sock.bind(("0.0.0.0", bind_port))
    transport, proto = await loop.create_datagram_endpoint(_Collector, sock=sock)
    try:
        for _ in range(2):
            for data, addr in send:
                try:
                    transport.sendto(data, addr)
                except OSError as e:
                    log.debug("udp send to %s failed: %s", addr, e)
            await asyncio.sleep(0.3)
        await asyncio.sleep(listen)
    finally:
        transport.close()
    return proto.replies


async def ssdp(listen: float = 2.5) -> dict[str, dict[str, str]]:
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
           "MX: 2\r\nST: ssdp:all\r\n\r\n").encode()
    out: dict[str, dict[str, str]] = {}
    for data, ip in await _udp([(msg, ("239.255.255.250", 1900))], listen, multicast_ttl=2):
        headers = {}
        for line in data.decode("latin-1", "replace").split("\r\n")[1:]:
            k, _, v = line.partition(":")
            if k:
                headers[k.strip().lower()] = v.strip()
        entry = out.setdefault(ip, {"servers": "", "locations": ""})
        if headers.get("server") and headers["server"] not in entry["servers"]:
            entry["servers"] += " " + headers["server"]
        st = headers.get("st", "") + " " + headers.get("usn", "")
        entry["st"] = entry.get("st", "") + " " + st
        loc = headers.get("location", "")
        if loc and loc not in entry["locations"].split():
            entry["locations"] += " " + loc
    return out


_XML = {k: re.compile(rf"<{k}>([^<]{{1,120}})</{k}>", re.I) for k in ("friendlyName", "manufacturer", "modelName", "modelNumber")}


async def ssdp_details(info: dict[str, dict[str, str]], timeout: float = 2.0) -> dict[str, dict[str, str]]:
    """Fetch each device's UPnP description for its name, manufacturer and model."""
    import httpx
    details: dict[str, dict[str, str]] = {}
    sem = asyncio.Semaphore(16)

    async def one(ip, url, client):
        async with sem:
            try:
                r = await client.get(url)
                text = r.text[:200_000]
            except Exception:
                return
        got = {k: m.group(1).strip() for k, rx in _XML.items() if (m := rx.search(text))}
        d = details.setdefault(ip, {})
        for k, v in got.items():
            d.setdefault(k, v)

    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        jobs = []
        for ip, entry in info.items():
            for url in entry["locations"].split()[:3]:
                if url.startswith("http://") and ip in url:
                    jobs.append(one(ip, url, client))
        await asyncio.gather(*jobs)
    return details


def _eiscp_query() -> bytes:
    data = b"!xECNQSTN\r"
    return struct.pack(">4sIIB3x", b"ISCP", 16, len(data), 1) + data


async def eiscp(broadcasts: list[str], listen: float = 1.5) -> dict[str, dict[str, str]]:
    """Integra / Onkyo / Pioneer answer "!1ECN<model>/<port>/<region>/<MAC>"."""
    out = {}
    sends = [(_eiscp_query(), (b, 60128)) for b in broadcasts]
    for data, ip in await _udp(sends, listen, broadcast=True):
        m = re.search(rb"!1ECN([^/]+)/(\d+)/(\w+)/([0-9A-Fa-f]{12})", data)
        if m:
            mac = m.group(4).decode().upper()
            out[ip] = {"model": m.group(1).decode(errors="replace"),
                       "mac": ":".join(mac[i:i + 2] for i in range(0, 12, 2))}
    return out


async def mdns(listen: float = 3.0) -> dict[str, dict[str, Any]]:
    try:
        from zeroconf import IPVersion, ServiceStateChange
        from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf
    except ImportError:
        return {}
    out: dict[str, dict[str, Any]] = {}
    pending: set[tuple[str, str]] = set()

    def on_change(zeroconf, service_type, name, state_change):
        if state_change is ServiceStateChange.Added:
            pending.add((service_type, name))

    azc = AsyncZeroconf(ip_version=IPVersion.V4Only)
    browser = AsyncServiceBrowser(azc.zeroconf, MDNS_TYPES, handlers=[on_change])
    try:
        await asyncio.sleep(listen)
        infos = []
        for stype, name in list(pending):
            info = AsyncServiceInfo(stype, name)
            infos.append((stype, name, info))
        await asyncio.gather(*(i.async_request(azc.zeroconf, 1500) for _, _, i in infos), return_exceptions=True)
        for stype, name, info in infos:
            props = {(k.decode(errors="replace") if isinstance(k, bytes) else str(k)):
                     (v.decode(errors="replace") if isinstance(v, bytes) else v)
                     for k, v in (info.properties or {}).items()}
            for ip in info.parsed_addresses(IPVersion.V4Only):
                d = out.setdefault(ip, {"services": set(), "props": {}})
                d["services"].add(stype.split(".")[0])
                d["props"].update({k: v for k, v in props.items() if v})
                d.setdefault("name", name.split("." + stype)[0].split("._")[0])
    finally:
        await browser.async_cancel()
        await azc.async_close()
    return out


async def broadlink_devices(timeout: int = 2) -> dict[str, dict[str, str]]:
    try:
        import broadlink
    except ImportError:
        return {}
    try:
        devs = await asyncio.to_thread(broadlink.discover, timeout=timeout)
    except Exception:
        return {}
    out = {}
    for d in devs:
        mac = ":".join(f"{b:02X}" for b in d.mac) if isinstance(d.mac, (bytes, bytearray)) else None
        out[d.host[0]] = {"model": f"{getattr(d, 'manufacturer', 'Broadlink')} {getattr(d, 'model', '') or d.type}".strip(),
                          "mac": mac}
    return out


# ------------------------------------------------------------------ guessing

def guess_type(f: Found) -> str | None:
    text = " ".join(filter(None, [f.vendor, f.manufacturer, f.model, f.name, f.hints.get("servers"), f.hints.get("st")])).lower()
    has = f.ports.__contains__
    if "eiscp" in f.sources or has(60128):
        return "integra"
    if f.hints.get("broadlink"):
        return "broadlink_ir"
    svc = f.services
    model = (f.model or "").lower()
    if ("companion-link" in str(svc) or "airplay" in str(svc)) and ("appletv" in model or "apple tv" in text):
        return "appletv"
    if has(8060) or "roku" in text:
        return "roku"
    if has(1400) or "sonos" in text or "zoneplayer" in text:
        return "sonos"
    if has(20554):
        return "jvc"
    if has(9529) or "zidoo" in text:
        return "zidoo"
    if has(3629):
        return "epson"
    if has(53595):
        return "sony_projector"
    if (has(3000) or has(3001)) and ("lg" in text.split() or "lg electronics" in text or "webos" in text):
        return "webos"
    if has(8002) and "samsung" in text:
        return "samsung"
    if "amazon" in text and (has(5555) or "fire" in text):
        return "firetv"
    if has(6466) or "_androidtvremote2" in svc:
        return "androidtv"
    if "ircc" in text or ("sony" in text and "bravia" in text):
        return "sony_bravia"
    if "denon" in text or "marantz" in text or "d&m holdings" in text or "sound united" in text:
        return "denon"
    if "yamaha" in text:
        return "yamaha"
    if has(14999) or "anthem" in text:
        return "anthem"
    if "nad electronics" in text or (has(23) and text.startswith("nad")):
        return "nad"
    if "oppo" in text:
        return "oppo"
    if has(9090) or "_xbmc-jsonrpc-h" in svc or "kodi" in text:
        return "kodi"
    if "panasonic" in text and ("blu-ray" in text or "bd player" in text or "dmp-" in text or "dp-ub" in text):
        return "panasonic_bd"
    if has(4998) or "global cach" in text:
        return "globalcache_ir"
    if "_hue" in svc or "ipbridge" in text or "philips hue" in text:
        return "hue"
    if has(4352):
        return "pjlink"
    return None


# ------------------------------------------------------------------ scan

async def scan(extra_hosts: list[str] | None = None) -> dict[str, Any]:
    started = time.monotonic()
    nets = local_networks()
    hosts: list[str] = []
    for iface, _ in nets:
        hosts += hosts_to_sweep(iface)
    hosts = list(dict.fromkeys(hosts + (extra_hosts or [])))
    broadcasts = [str(i.network.broadcast_address) for i, _ in nets] or ["255.255.255.255"]
    own = {str(i.ip) for i, _ in nets}

    # Announcements run while the sweep fills the ARP table.
    ann = asyncio.gather(ssdp(), mdns(), eiscp(broadcasts), broadlink_devices(), return_exceptions=True)
    accepted = await sweep(hosts)
    await asyncio.sleep(0.6)                       # let late ARP replies land
    ssdp_info, mdns_info, eiscp_info, bl_info = [r if isinstance(r, dict) else {} for r in await ann]
    neigh = read_neighbors()

    live = (set(neigh) & set(hosts)) | accepted | set(ssdp_info) | set(mdns_info) | set(eiscp_info) | set(bl_info)
    live -= own
    ports = await probe_ports(sorted(live))
    details = await ssdp_details(ssdp_info)
    neigh.update(read_neighbors())

    found: dict[str, Found] = {}
    for ip in live:
        f = found.setdefault(ip, Found(ip))
        f.ports = ports.get(ip, set())
        f.mac = neigh.get(ip)
        if ip in ssdp_info:
            f.sources.add("ssdp")
            f.hints["servers"] = ssdp_info[ip].get("servers", "").strip()
            f.hints["st"] = ssdp_info[ip].get("st", "").strip()
            d = details.get(ip, {})
            f.name = f.name or d.get("friendlyName")
            f.manufacturer = d.get("manufacturer")
            name, number = d.get("modelName") or "", d.get("modelNumber") or ""
            f.model = (name if number in name else f"{name} {number}").strip() or None
        if ip in mdns_info:
            m = mdns_info[ip]
            f.sources.add("mdns")
            f.services |= m["services"]
            props = m["props"]
            f.name = f.name or props.get("fn") or m.get("name")
            f.model = f.model or props.get("model") or props.get("rpMd") or props.get("md")
        if ip in eiscp_info:
            f.sources.add("eiscp")
            f.model = eiscp_info[ip]["model"]
            f.mac = f.mac or eiscp_info[ip]["mac"]
        if ip in bl_info:
            f.sources.add("broadlink")
            f.hints["broadlink"] = True
            f.model = f.model or bl_info[ip]["model"]
            f.mac = f.mac or bl_info[ip]["mac"]
        f.vendor = vendor_of(f.mac)

    def sort_key(ip):
        f = found[ip]
        return (guess_type(f) is None, ipaddress.IPv4Address(ip))
    devices = [found[ip].to_dict() for ip in sorted(found, key=sort_key)]
    return {
        "networks": [{"interface": n, "address": str(i)} for i, n in nets],
        "scanned": len(hosts),
        "devices": devices,
        "seconds": round(time.monotonic() - started, 1),
    }
