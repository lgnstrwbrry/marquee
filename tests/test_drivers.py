import asyncio
import json

import httpx
import pytest

from marquee.config import DeviceConfig
from marquee.drivers import DriverError, get_driver_class
from marquee.drivers.ir import GlobalCacheIRDriver, pronto_to_sendir
from marquee.drivers.transports import magic_packet

from .fakes import FakeDenon, FakePJLink


def make(type_: str, **opts):
    return get_driver_class(type_)(DeviceConfig(id="dev", type=type_, **opts))


async def wait_until(pred, timeout=3.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if pred():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("condition not met")


# --- PJLink -------------------------------------------------------------------

@pytest.mark.parametrize("password", ["", "secret"])
async def test_pjlink_power_cycle(password):
    pj = FakePJLink(password=password)
    await pj.start()
    try:
        d = make("pjlink", host="127.0.0.1", port=pj.port, password=password, inputs={"hdmi2": "32"})
        await d.refresh()
        assert d.state["power"] == "off" and d.state["online"] is True
        await d.execute("power_on")
        assert d.state["power"] == "warming"
        await asyncio.sleep(0.4)
        await d.refresh()
        assert d.state["power"] == "on"
        assert d.state["lamp_hours"] == 1234
        await d.execute("set_input", input="hdmi2")
        assert pj.input == "32" and d.state["input"] == "hdmi2"
        await d.execute("power_off")
        assert d.state["power"] == "cooling"
    finally:
        await pj.close()


async def test_pjlink_waits_out_cooldown_before_power_on():
    pj = FakePJLink(cooldown=0.5)
    await pj.start()
    try:
        pj.power = "2"  # cooling

        async def finish_cooling():
            await asyncio.sleep(0.5)
            pj.power = "0"

        asyncio.create_task(finish_cooling())
        d = make("pjlink", host="127.0.0.1", port=pj.port)
        await d.execute("power_on")
        assert pj.power in ("3", "1")
    finally:
        await pj.close()


async def test_pjlink_bad_password():
    pj = FakePJLink(password="right")
    await pj.start()
    try:
        d = make("pjlink", host="127.0.0.1", port=pj.port, password="wrong")
        with pytest.raises(DriverError, match="authentication"):
            await d.refresh()
    finally:
        await pj.close()


async def test_pjlink_unreachable():
    d = make("pjlink", host="127.0.0.1", port=1, timeout=1)
    with pytest.raises(DriverError):
        await d.refresh()
    assert d.state["online"] is False


# --- Denon --------------------------------------------------------------------

async def test_denon_commands_and_push_updates():
    avr = FakeDenon()
    await avr.start()
    d = make("denon", host="127.0.0.1", port=avr.port, max_volume=60, inputs={"appletv": "MPLAY"})
    try:
        await d.start()
        await d.refresh()
        await wait_until(lambda: d.state.get("power") == "off" and d.state.get("volume") == 40)
        await wait_until(lambda: d.state.get("sound_mode") == "DOLBY ATMOS")

        await d.execute("power_on")
        await d.execute("set_input", input="appletv")
        await d.execute("set_volume", level=75)  # clamped to 60
        await wait_until(lambda: avr.si == "MPLAY" and avr.mv == "60")
        assert d.state["input"] == "appletv"

        await d.execute("set_volume", level=42.5)
        await wait_until(lambda: avr.mv == "425")
        await wait_until(lambda: d.state["volume"] == 42.5)

        avr.push("MV47")  # someone turned the knob
        avr.push("MUON")
        await wait_until(lambda: d.state["volume"] == 47 and d.state["muted"] is True)
    finally:
        await d.stop()
        await avr.close()


# --- Generic TCP (RS-232 bridge style) ----------------------------------------

async def test_generic_tcp_commands_and_queries():
    received = []
    power = {"v": "00"}

    async def handle(reader, writer):
        line = (await reader.readuntil(b"\r")).decode().strip()
        received.append(line)
        if line == "PWR ON":
            power["v"] = "01"
            writer.write(b":\r")
        elif line == "PWR?":
            writer.write(f"PWR={power['v']}\r".encode())
        else:
            writer.write(b":\r")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        d = make(
            "generic_tcp", host="127.0.0.1", port=port, command_delay=0,
            commands={"power_on": "PWR ON", "set_input": "SOURCE {code}", "lens": "POPLP {slot}"},
            inputs={"hdmi1": "30"},
            queries=[{"send": "PWR?", "match": r"PWR=(\d\d)", "key": "power", "map": {"00": "off", "01": "on"}}],
        )
        assert {"power", "input"} <= d.capabilities
        await d.refresh()
        assert d.state["power"] == "off"
        await d.execute("power_on")
        await d.execute("set_input", input="hdmi1")
        await d.execute("lens", slot=2)
        await d.refresh()
        assert d.state["power"] == "on"
        assert received == ["PWR?", "PWR ON", "SOURCE 30", "POPLP 2", "PWR?"]
        with pytest.raises(DriverError, match="argument"):
            await d.execute("lens")
    finally:
        server.close()
        await server.wait_closed()


# --- Generic HTTP ----------------------------------------------------------------

async def test_generic_http_shelly_style():
    relay = {"ison": False}
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}?{request.url.query.decode()}")
        if request.url.params.get("turn") == "on":
            relay["ison"] = True
        return httpx.Response(200, json=relay)

    d = make(
        "generic_http", base_url="http://plug",
        commands={"power_on": "GET /relay/0?turn=on", "set_level": {"method": "POST", "path": "/level", "json": {"v": "{level}"}}},
        queries=[{"path": "/relay/0", "json_path": "ison", "key": "power", "map": {True: "on", False: "off"}}],
    )
    d.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await d.refresh()
    assert d.state["power"] == "off"
    await d.execute("power_on")
    assert d.state["power"] == "on"
    await d.execute("set_level", level=7)
    assert calls[0] == "GET /relay/0?"
    await d.stop()


# --- Roku / Hue (HTTP mocks) ----------------------------------------------------

async def test_roku_keys_and_apps():
    paths = []

    def handler(request):
        paths.append(request.url.path)
        if request.url.path == "/query/device-info":
            return httpx.Response(200, text="<device-info><power-mode>PowerOn</power-mode></device-info>")
        if request.url.path == "/query/active-app":
            return httpx.Response(200, text='<active-app><app id="12">Netflix</app></active-app>')
        return httpx.Response(200)

    d = make("roku", host="roku", apps={"netflix": "12"})
    d.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await d.refresh()
    assert d.state["power"] == "on" and d.state["app"] == "Netflix"
    await d.execute("launch_app", app="netflix")
    await d.execute("select")
    await d.execute("play_pause")
    assert paths[-3:] == ["/launch/12", "/keypress/Select", "/keypress/Play"]
    with pytest.raises(DriverError):
        await d.execute("launch_app", app="../../evil")


async def test_hue_scene_and_brightness():
    bodies = []

    def handler(request):
        if request.method == "PUT":
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json=[{"success": {}}])
        return httpx.Response(200, json={"state": {"any_on": True}, "action": {"bri": 127}})

    d = make("hue", host="bridge", username="key", group="3", transition=2, scenes={"movie": "abc"})
    d.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await d.execute("scene", scene="movie")
    await d.execute("brightness", level=50)
    assert bodies[0] == {"scene": "abc", "transitiontime": 20}
    assert bodies[1]["bri"] == 127
    await d.refresh()
    assert d.state["brightness"] == 50 and d.state["power"] == "on"


# --- IR ---------------------------------------------------------------------------

async def test_ir_power_toggle_uses_assumed_state():
    class FakeIR(GlobalCacheIRDriver):
        sent: list

        async def send_code(self, code):
            self.sent.append(code)

    d = FakeIR(DeviceConfig(id="tv", type="globalcache_ir", host="gc", codes={"power_toggle": "T", "hdmi1": "H1"},
                            inputs={"appletv": "hdmi1"}))
    d.sent = []
    assert "power" in d.capabilities and "input" in d.capabilities
    await d.execute("power_on")
    await d.execute("power_on")  # already on: no second toggle
    await d.execute("set_input", input="appletv")
    await d.execute("power_off")
    assert d.sent == ["T", "H1", "T"]
    assert d.state["assumed"] is True


def test_pronto_conversion():
    pronto = "0000 006D 0002 0000 0157 00AC 0015 0689"
    assert pronto_to_sendir(pronto) == "38029,1,1,343,172,21,1673"


def test_magic_packet():
    pkt = magic_packet("00:11:22:33:44:55")
    assert len(pkt) == 102 and pkt[:6] == b"\xff" * 6
