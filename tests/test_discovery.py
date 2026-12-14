"""Network scan: type guessing, ARP table, vendor lookup, eISCP replies and the API."""

import asyncio
import ipaddress
import struct

import pytest

from marquee import discovery as D


def test_guess_types():
    g = lambda **kw: D.guess_type(D.Found("10.0.0.9", **kw))  # noqa: E731
    assert g(ports={60128}) == "integra"
    assert g(ports={20554}) == "jvc"
    assert g(ports={8060, 80}) == "roku"
    assert g(ports={1400}) == "sonos"
    assert g(ports={9529}) == "zidoo"
    assert g(ports={3000, 3001}, vendor="LG Electronics") == "webos"
    assert g(ports={3000}) is None                       # 3000 alone isn't enough
    assert g(ports={8002}, vendor="Samsung Electronics") == "samsung"
    assert g(model="AppleTV14,1", services={"_companion-link"}) == "appletv"
    assert g(ports={6466}) == "androidtv"
    assert g(ports={5555}, vendor="Amazon Technologies") == "firetv"
    assert g(manufacturer="Denon") == "denon"
    assert g(ports={4352}) == "pjlink"
    assert g(ports={80}, vendor="Raspberry Pi Trading") is None
    f = D.Found("10.0.0.9")
    f.hints["broadlink"] = True
    assert D.guess_type(f) == "broadlink_ir"


def test_neighbors_and_vendor(tmp_path, monkeypatch):
    arp = tmp_path / "arp"
    arp.write_text(
        "IP address       HW type     Flags       HW address            Mask     Device\n"
        "192.168.1.40     0x1         0x2         00:09:b0:aa:bb:cc     *        eth0\n"
        "192.168.1.41     0x1         0x0         00:00:00:00:00:00     *        eth0\n"
        "192.168.1.61     0x1         0x2         00:0e:58:11:22:33     *        eth0\n")
    real = D.Path
    monkeypatch.setattr(D, "Path", lambda p: arp if p == "/proc/net/arp" else real(p))
    n = D.read_neighbors()
    assert n == {"192.168.1.40": "00:09:B0:AA:BB:CC", "192.168.1.61": "00:0E:58:11:22:33"}
    assert D.vendor_of("00:09:B0:AA:BB:CC").startswith("Onkyo")
    assert D.vendor_of("00:0E:58:11:22:33") == "Sonos"
    assert D.vendor_of("5A:11:22:33:44:55") is None      # randomised MAC
    f = D.Found("1.2.3.4", mac="5A:11:22:33:44:55")
    assert f.to_dict()["private_mac"] is True


def test_hosts_to_sweep_limits_big_networks():
    assert len(D.hosts_to_sweep(ipaddress.IPv4Interface("192.168.1.10/24"))) == 253
    big = D.hosts_to_sweep(ipaddress.IPv4Interface("10.20.30.40/16"))
    assert len(big) == 253 and big[0] == "10.20.30.1"


async def test_eiscp_reply_gives_model_and_mac():
    """A fake receiver answering the eISCP discovery query on localhost."""
    loop = asyncio.get_running_loop()
    seen = []

    class Receiver(asyncio.DatagramProtocol):
        def connection_made(self, t):
            self.t = t

        def datagram_received(self, data, addr):
            seen.append(data)
            body = b"!1ECNDRX-8.4/60128/DX/0009B0AABBCC\x19\r\n"
            self.t.sendto(struct.pack(">4sIIB3x", b"ISCP", 16, len(body), 1) + body, addr)

    t, _ = await loop.create_datagram_endpoint(Receiver, local_addr=("127.0.0.1", 0))
    port = t.get_extra_info("sockname")[1]
    real_udp = D._udp

    async def udp(sends, listen, **kw):
        return await real_udp([(d, ("127.0.0.1", port)) for d, _ in sends], 0.3)
    D._udp = udp
    try:
        got = await D.eiscp(["127.255.255.255"])
    finally:
        D._udp = real_udp
        t.close()
    assert seen and seen[0].endswith(b"!xECNQSTN\r")
    assert got == {"127.0.0.1": {"model": "DRX-8.4", "mac": "00:09:B0:AA:BB:CC"}}


@pytest.fixture
def fake_network(monkeypatch):
    monkeypatch.setattr(D, "local_networks", lambda: [(ipaddress.IPv4Interface("192.168.1.10/24"), "eth0")])

    async def sweep(hosts, **kw):
        return {"192.168.1.50"}
    monkeypatch.setattr(D, "sweep", sweep)
    monkeypatch.setattr(D, "read_neighbors", lambda: {"192.168.1.50": "00:17:7A:11:22:33",
                                                      "192.168.1.61": "00:0E:58:11:22:33"})

    async def ssdp(listen=2.5):
        return {"192.168.1.61": {"servers": " Linux UPnP/1.0 Sonos/80.1", "locations": " http://192.168.1.61:1400/xml/device_description.xml", "st": ""}}

    async def details(info, timeout=2.0):
        return {"192.168.1.61": {"friendlyName": "Bathroom", "manufacturer": "Sonos, Inc.", "modelName": "Sonos Play:1", "modelNumber": "S1"}}

    async def nothing(*a, **k):
        return {}

    async def ports(hosts, **kw):
        return {"192.168.1.50": {20554}, "192.168.1.61": {1400}}
    for name, fn in (("ssdp", ssdp), ("ssdp_details", details), ("mdns", nothing), ("eiscp", nothing),
                     ("broadlink_devices", nothing), ("probe_ports", ports)):
        monkeypatch.setattr(D, name, fn)


async def test_scan_combines_everything(fake_network):
    r = await D.scan()
    by_ip = {d["ip"]: d for d in r["devices"]}
    assert r["scanned"] == 253 and set(by_ip) == {"192.168.1.50", "192.168.1.61"}
    jvc, sonos = by_ip["192.168.1.50"], by_ip["192.168.1.61"]
    assert jvc["type"] == "jvc" and jvc["mac"] == "00:17:7A:11:22:33" and jvc["port_labels"] == ["JVC"]
    assert sonos["type"] == "sonos" and sonos["name"] == "Bathroom" and sonos["model"] == "Sonos Play:1 S1"
    assert sonos["vendor"] == "Sonos" and sonos["sources"] == ["ssdp"]


async def test_scan_endpoint_marks_configured_devices(fake_network, tmp_path):
    import httpx

    from marquee.api import create_app
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"""
server: {{data_dir: {tmp_path / 'data'}}}
devices:
  - {{id: projector, name: JVC NZ8, type: jvc, host: 192.168.1.50, poll_interval: 0}}
activities: []
""")
    app = create_app(str(cfg))
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            r = (await c.post("/api/discovery/scan")).json()
    by_ip = {d["ip"]: d for d in r["devices"]}
    assert by_ip["192.168.1.50"]["configured"] == {"id": "projector", "name": "JVC NZ8", "type": "jvc",
                                                   "wake_on_lan": None, "same_ip": True}
    assert "configured" not in by_ip["192.168.1.61"]
