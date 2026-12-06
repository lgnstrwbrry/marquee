"""Setup helpers: ``python -m marquee.tools <command>``.

  hue-pair <bridge-ip>           press the bridge link button first; prints an app key
  broadlink-learn <ip> [--rf]    learn an IR code from a remote; prints base64
  pjlink-test <ip> [password]    query a projector's power/input/name
  wol <mac>                      send a Wake-on-LAN packet
  webos-pair <tv-ip>             pair with an LG TV (accept on screen); prints client key
  jvc-test <ip> [password]       query a JVC projector's power and input over LAN
  eiscp-test <ip>                query an Integra/Onkyo receiver over eISCP
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import sys
import time


def hue_pair(ip: str) -> None:
    import httpx

    r = httpx.post(f"http://{ip}/api", json={"devicetype": "marquee#controller"}, timeout=10)
    data = r.json()
    if data and "success" in data[0]:
        print("Hue app key (set as HUE_APP_KEY):", data[0]["success"]["username"])
    else:
        print("Pairing failed. Press the round link button on the bridge, then retry within 30s.")
        print(data)
        sys.exit(1)


def broadlink_learn(ip: str, timeout: int = 20) -> None:
    try:
        import broadlink
    except ImportError:
        sys.exit("pip install 'marquee[broadlink]' first")
    from .drivers.ir import BROADLINK_LOCKED

    dev = broadlink.hello(ip)
    if getattr(dev, "is_locked", False):
        sys.exit(BROADLINK_LOCKED)
    try:
        dev.auth()
    except Exception as e:
        sys.exit(f"Login refused ({e}). {BROADLINK_LOCKED}")
    dev.enter_learning()
    print(f"Point the remote at the Broadlink and press the button (waiting {timeout}s)...")
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(1)
        try:
            data = dev.check_data()
        except Exception:
            continue
        if data:
            print(base64.b64encode(data).decode())
            return
    sys.exit("No code received.")


async def pjlink_test(ip: str, password: str = "") -> None:
    for cmd in ("POWR", "INPT", "NAME", "INF1", "INF2", "LAMP"):
        reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, 4352), 5)
        greeting = (await reader.readuntil(b"\r")).decode().strip()
        prefix = ""
        parts = greeting.split()
        if len(parts) > 2 and parts[1] == "1":
            prefix = hashlib.md5((parts[2] + password).encode()).hexdigest()
        writer.write(f"{prefix}%1{cmd} ?\r".encode())
        reply = (await reader.readuntil(b"\r")).decode().strip()
        print(f"{cmd:5} -> {reply}")
        writer.close()


async def webos_pair(ip: str) -> None:
    try:
        from aiowebostv import WebOsClient
    except ImportError:
        sys.exit("pip install 'marquee[lg]' first (Python 3.12+)")
    client = WebOsClient(ip, None)
    print("Accept the connection prompt on the TV...")
    await client.connect()
    print("LG client key (set as LG_CLIENT_KEY):", client.client_key)
    await client.disconnect()


async def jvc_test(ip: str, password: str = "") -> None:
    from .config import DeviceConfig
    from .drivers.jvc import JVCDriver

    d = JVCDriver(DeviceConfig(id="jvc", type="jvc", host=ip, password=password))
    await d.refresh()
    print({k: v for k, v in d.state.items() if k != "assumed"})


async def eiscp_test(ip: str) -> None:
    from .drivers.integra import encode, read_message

    reader, writer = await asyncio.wait_for(asyncio.open_connection(ip, 60128), 5)
    for q in ("PWRQSTN", "MVLQSTN", "AMTQSTN", "SLIQSTN", "HDOQSTN", "LMDQSTN"):
        writer.write(encode(q))
        await writer.drain()
        await asyncio.sleep(0.1)
    try:
        while True:
            print(await asyncio.wait_for(read_message(reader), 2))
    except asyncio.TimeoutError:
        pass
    writer.close()


def main() -> None:
    p = argparse.ArgumentParser(prog="marquee.tools")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("hue-pair"); s.add_argument("ip")
    s = sub.add_parser("broadlink-learn"); s.add_argument("ip"); s.add_argument("--timeout", type=int, default=20)
    s = sub.add_parser("pjlink-test"); s.add_argument("ip"); s.add_argument("password", nargs="?", default="")
    s = sub.add_parser("wol"); s.add_argument("mac"); s.add_argument("--broadcast", default="255.255.255.255")
    s = sub.add_parser("webos-pair"); s.add_argument("ip")
    s = sub.add_parser("jvc-test"); s.add_argument("ip"); s.add_argument("password", nargs="?", default="")
    s = sub.add_parser("eiscp-test"); s.add_argument("ip")
    a = p.parse_args()
    if a.cmd == "hue-pair":
        hue_pair(a.ip)
    elif a.cmd == "broadlink-learn":
        broadlink_learn(a.ip, a.timeout)
    elif a.cmd == "pjlink-test":
        asyncio.run(pjlink_test(a.ip, a.password))
    elif a.cmd == "wol":
        from .drivers.transports import wake_on_lan

        asyncio.run(wake_on_lan(a.mac, a.broadcast))
        print("sent")
    elif a.cmd == "webos-pair":
        asyncio.run(webos_pair(a.ip))
    elif a.cmd == "jvc-test":
        asyncio.run(jvc_test(a.ip, a.password))
    elif a.cmd == "eiscp-test":
        asyncio.run(eiscp_test(a.ip))


if __name__ == "__main__":
    main()
