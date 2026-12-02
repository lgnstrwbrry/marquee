"""Run the real theater config end to end: Integra over a fake eISCP server, Zidoo
over a mocked HTTP API, and projector/TV/Apple TV simulated (no hardware here)."""

from pathlib import Path

import httpx
import yaml

from marquee.activities import ActivityEngine
from marquee.config import AppConfig, substitute_env
from marquee.devices import DeviceManager
from marquee.events import EventBus

from .test_new_drivers import FakeIntegra

CONFIG = Path(__file__).resolve().parent.parent / "config.theater.yaml"


async def test_theater_activities(tmp_path):
    avr = await _start_avr()
    raw = yaml.safe_load(substitute_env(CONFIG.read_text(), {}))
    for d in raw["devices"]:
        if d["id"] in ("projector", "tv", "appletv", "bluray"):
            keep = {k: d[k] for k in ("id", "name", "inputs") if k in d}
            d.clear()
            d.update(keep, type="mock", poll_interval=0)
        elif d["id"] == "avr":
            d.update(host="127.0.0.1", port=avr.port)
        elif d["id"] == "zidoo":
            d.pop("wake_on_lan")
    cfg = AppConfig.model_validate(raw)

    bus = EventBus()
    devices = DeviceManager(cfg, bus)
    await devices.start()
    zkeys = []
    devices.drivers["zidoo"].client = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda r: (zkeys.append(r.url.params.get("key")) or httpx.Response(200, json={"status": 200, "model": "Z9X"}))
    ))
    engine = ActivityEngine(cfg, devices, bus, tmp_path)
    try:
        # Projector + Zidoo
        await (await engine.start("zidoo_projector"))
        assert engine.status == "active", engine.error
        assert avr.state["PWR"] == "01" and avr.state["SLI"] == "01" and avr.state["HDO"] == "02"
        assert avr.state["MVL"] == f"{90:02X}"  # 45.0 in half steps
        assert devices.drivers["projector"].state["power"] == "on"

        # Switch to Apple TV on the OLED: projector + Zidoo off, receiver stays on
        await (await engine.start("atv_tv"))
        assert engine.status == "active", engine.error
        assert devices.drivers["projector"].state["power"] == "off"
        assert "Key.PowerOn.Standby" in zkeys
        assert avr.state["SLI"] == "11" and avr.state["HDO"] == "01"
        assert "PWR00" not in avr.received
        assert devices.drivers["tv"].state["input"] == "avr"

        # Blu-ray on the projector: BD/DVD input, HDMI out sub
        await (await engine.start("bluray_projector"))
        assert engine.status == "active", engine.error
        assert avr.state["SLI"] == "10" and avr.state["HDO"] == "02"
        assert devices.drivers["tv"].state["power"] == "off"

        # LG apps, then everything off
        await (await engine.start("lg_apps"))
        assert engine.status == "active", engine.error
        assert avr.state["SLI"] == "12"
        await (await engine.stop())
        assert engine.status == "idle"
        assert avr.state["PWR"] == "00"
        assert devices.drivers["tv"].state["power"] == "off"
    finally:
        await devices.stop()
        await avr.close()


async def _start_avr():
    avr = FakeIntegra()
    await avr.start()
    return avr
