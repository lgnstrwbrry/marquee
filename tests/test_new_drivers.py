import asyncio

import httpx
import pytest

from marquee.config import DeviceConfig
from marquee.drivers import DriverError, get_driver_class
from marquee.drivers.integra import encode, read_message
from marquee.drivers.ir import BroadlinkIRDriver, GlobalCacheIRDriver, _decode_code
from marquee.drivers.ir_codes import jvc_timings, nec_timings, parse_generated, to_broadlink, to_sendir_params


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


# --- JVC (LAN) ------------------------------------------------------------------

class FakeJVC:
    """Behaves like the real thing: one client at a time, PJ_NG if you reconnect too soon,
    commands on a kept-open connection, password as 16 bytes padded with NULs."""

    def __init__(self, password="", gap=0.5):
        self.password = password
        self.gap = gap
        self.power = b"0"
        self.input = b"6"
        self.ops: list[bytes] = []
        self.connections = 0
        self.refused = 0
        self.busy = False                 # warming up: take the connection, ignore queries
        self._active = False
        self._closed_at = -1e9

    async def start(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def close(self):
        self.server.close()
        await self.server.wait_closed()

    async def handle(self, reader, writer):
        loop = asyncio.get_running_loop()
        if self._active or loop.time() - self._closed_at < self.gap:
            self.refused += 1
            writer.write(b"PJ_NG")
            await writer.drain()
            writer.close()
            return
        self._active = True
        self.connections += 1
        try:
            writer.write(b"PJ_OK")
            await writer.drain()
            req = await reader.read(64)
            ok = b"PJREQ" + (b"_" + self.password.encode().ljust(16, b"\0") if self.password else b"")
            if req != ok:
                writer.write(b"PJNAK")
                await writer.drain()
                return
            writer.write(b"PJACK")
            await writer.drain()
            while True:
                try:
                    pkt = await reader.readuntil(b"\n")
                except (asyncio.IncompleteReadError, ConnectionError):
                    return
                header, cmd, data = pkt[0], pkt[3:5], pkt[5:-1]
                if self.busy and header == 0x3F:
                    continue                          # says nothing at all
                writer.write(b"\x06\x89\x01" + cmd + b"\n")
                if header == 0x3F:
                    value = {b"PW": self.power, b"IP": self.input}.get(cmd, b"0")
                    writer.write(b"\x40\x89\x01" + cmd + value + b"\n")
                else:
                    self.ops.append(cmd + data)
                    if cmd == b"PW":
                        self.power = b"1" if data == b"1" else b"2"
                    elif cmd == b"IP":
                        self.input = data
                await writer.drain()
        finally:
            writer.close()
            self._active = False
            self._closed_at = loop.time()



@pytest.mark.parametrize("password", ["", "secret123"])
async def test_jvc_lan(password):
    pj = FakeJVC(password)
    await pj.start()
    try:
        d = make("jvc", host="127.0.0.1", port=pj.port, password=password)
        await d.refresh()
        assert d.state["power"] == "off"
        await d.execute("power_on")
        await d.refresh()
        assert d.state["power"] == "on" and d.state["input"] == "hdmi1"
        await d.execute("set_input", input="hdmi2")
        await d.execute("menu")
        await d.execute("picture_mode", mode="natural")
        await d.execute("power_off")
        assert pj.ops == [b"PW1", b"IP7", b"RC732E", b"PMPM03", b"PW0"]
        assert d.state["power"] == "cooling"
    finally:
        await pj.close()


async def test_jvc_poll_shares_one_connection():
    """Power + input in one handshake; the old driver reconnected at once and got PJ_NG."""
    pj = FakeJVC()
    pj.power = b"1"
    await pj.start()
    try:
        d = make("jvc", host="127.0.0.1", port=pj.port)
        await d.refresh()
        assert d.state["power"] == "on" and d.state["input"] == "hdmi1" and d.state["online"] is True
        assert pj.connections == 1 and pj.refused == 0
        await d.stop()
    finally:
        await pj.close()


async def test_jvc_retries_when_busy():
    """A projector that needs longer between connections answers PJ_NG; we back off and get in."""
    pj = FakeJVC(gap=1.5)
    await pj.start()
    try:
        d = make("jvc", host="127.0.0.1", port=pj.port)
        await d.refresh()
        await d._close()                      # as if the keep-open timer ran out
        await d.refresh()                     # comes back 0 s later: PJ_NG, retry, OK
        assert pj.refused >= 1 and d.state["online"] is True and d.state["power"] == "off"
        await d.stop()
    finally:
        await pj.close()


async def test_jvc_silent_while_warming_stays_online():
    pj = FakeJVC()
    await pj.start()
    try:
        d = make("jvc", host="127.0.0.1", port=pj.port, timeout=0.4)
        await d.refresh()
        await d.execute("power_on")
        assert d.state["power"] == "warming"
        pj.busy = True
        await d._close()
        await d.refresh()                     # connected, but no answer: keep "warming", stay online
        assert d.state["online"] is True and d.state["power"] == "warming"
        await d.stop()
    finally:
        await pj.close()


async def test_jvc_unreachable_goes_offline_quickly():
    pj = FakeJVC()
    await pj.start()
    port = pj.port
    await pj.close()                          # nothing listening: refused
    d = make("jvc", host="127.0.0.1", port=port)
    t0 = asyncio.get_running_loop().time()
    with pytest.raises(DriverError, match="cannot connect"):
        await d.refresh()
    assert d.state["online"] is False and asyncio.get_running_loop().time() - t0 < 10


async def test_jvc_wrong_password():
    pj = FakeJVC("right")
    await pj.start()
    try:
        d = make("jvc", host="127.0.0.1", port=pj.port, password="wrong")
        with pytest.raises(DriverError, match="PJNAK|password"):
            await d.refresh()
    finally:
        await pj.close()


# --- Integra eISCP --------------------------------------------------------------

class FakeIntegra:
    def __init__(self):
        self.state = {"PWR": "00", "MVL": "50", "AMT": "00", "SLI": "10", "HDO": "01", "LMD": "00"}
        self.received: list[str] = []
        self.writers = []

    async def start(self):
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def close(self):
        for w in self.writers:
            w.close()
        self.server.close()
        await self.server.wait_closed()

    def push(self, msg):
        for w in self.writers:
            # real receivers terminate with EOF CR LF
            data = f"!1{msg}\x1a\r\n".encode()
            w.write(b"ISCP" + (16).to_bytes(4, "big") + len(data).to_bytes(4, "big") + b"\x01\x00\x00\x00" + data)

    async def handle(self, reader, writer):
        self.writers.append(writer)
        try:
            while True:
                msg = await read_message(reader)
                self.received.append(msg)
                cmd, val = msg[:3], msg[3:]
                if val == "QSTN":
                    self.push(cmd + self.state.get(cmd, "N/A"))
                elif cmd == "MVL" and val == "UP":
                    self.state["MVL"] = f"{int(self.state['MVL'], 16) + 1:02X}"
                    self.push("MVL" + self.state["MVL"])
                else:
                    self.state[cmd] = val
                    self.push(msg)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass


def test_eiscp_encoding():
    pkt = encode("PWR01")
    assert pkt[:4] == b"ISCP" and pkt[4:8] == (16).to_bytes(4, "big")
    assert pkt[8:12] == (8).to_bytes(4, "big") and pkt[12] == 1 and pkt[16:] == b"!1PWR01\r"


async def test_integra_driver():
    avr = FakeIntegra()
    await avr.start()
    d = make("integra", host="127.0.0.1", port=avr.port, max_volume=60,
             inputs={"appletv": "11", "zidoo": "10"})
    try:
        await d.start()
        await d.refresh()
        await wait_until(lambda: d.state.get("power") == "off" and d.state.get("input") == "zidoo")
        assert d.state["volume"] == 40.0  # 0x50 = 80 half-steps
        await d.execute("power_on")
        await d.execute("set_input", input="appletv")
        await d.execute("set_volume", level=75)  # clamped to 60 -> 120 = 0x78
        await d.execute("hdmi_output", output="sub")
        await wait_until(lambda: avr.state["MVL"] == "78" and avr.state["SLI"] == "11" and avr.state["HDO"] == "02")
        await d.execute("volume_up")
        await wait_until(lambda: d.state["volume"] == 60.5)
        avr.push("AMT01")
        await wait_until(lambda: d.state["muted"] is True)
        assert d.state["hdmi_output"] == "sub"
    finally:
        await d.stop()
        await avr.close()


async def test_integra_input_list_uses_the_receivers_names():
    avr = FakeIntegra()
    avr.state["NRI"] = ('<?xml version="1.0"?><response><device><selectorlist count="4">'
                        '<selector id="10" value="1" name="Zidoo" zone="1"/><selector id="11" value="1" name="Apple TV"/>'
                        '<selector id="02" value="0" name="GAME"/><selector id="2B" value="1" name="NET"/>'
                        '</selectorlist></device></response>')
    await avr.start()
    d = make("integra", host="127.0.0.1", port=avr.port, inputs={"appletv": "11"})
    try:
        await d.start()
        got = await d.input_choices()
        by_code = {i["code"]: i for i in got["inputs"]}
        assert got["live"] is True and got["error"] is None
        assert by_code["11"]["value"] == "appletv" and by_code["11"]["detail"] == "Apple TV"   # your name kept
        assert by_code["10"] == {"value": "10", "code": "10", "name": "Zidoo", "source": "device", "preset": "BD/DVD"}
        assert "02" not in {c for c, i in by_code.items() if i["source"] == "device"}           # disabled input
        assert by_code["02"]["source"] == "preset"                                              # still offered
    finally:
        await d.stop()
        await avr.close()


async def test_input_choices_fall_back_to_presets_when_the_device_is_off():
    d = make("integra", host="127.0.0.1", port=1)      # nothing listening
    got = await d.input_choices()
    assert got["live"] is False and got["error"]
    assert {i["name"] for i in got["inputs"]} >= {"BD/DVD", "GAME", "STRM BOX"}
    await d.stop()


# --- Zidoo --------------------------------------------------------------------

async def test_zidoo():
    awake = {"on": False}
    keys = []

    def handler(req: httpx.Request):
        if not awake["on"]:
            raise httpx.ConnectError("down")
        if req.url.path.endswith("/getModel"):
            return httpx.Response(200, json={"status": 200, "model": "Z9X"})
        if req.url.path.endswith("/sendkey"):
            keys.append(req.url.params["key"])
            return httpx.Response(200, json={"status": 200})
        return httpx.Response(200, json={"status": 200, "video": {"title": "Dune", "status": 1}})

    d = make("zidoo", host="z", wake_timeout=3)
    d.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    await d.refresh()
    assert d.state["power"] == "off"

    async def wake():
        await asyncio.sleep(0.5)
        awake["on"] = True

    asyncio.create_task(wake())
    await d.execute("power_on")
    assert d.state["power"] == "on" and d.state["model"] == "Z9X"
    await d.refresh()
    assert d.state["title"] == "Dune" and d.state["playing"] is True
    await d.execute("select")
    await d.execute("play_pause")
    await d.execute("power_off")
    assert keys == ["Key.Ok", "Key.MediaPlay", "Key.PowerOn.Standby"]


# --- LG webOS (fake aiowebostv client) -------------------------------------------

class FakeState:
    def __init__(self):
        self.is_on = True
        self.current_app_id = "com.webos.app.hdmi2"
        self.volume = 12
        self.muted = False


class FakeWebOs:
    def __init__(self):
        self.tv_state = FakeState()
        self.calls = []
        self.connected = False
        self.client_key = "k"

    async def register_state_update_callback(self, cb):
        self.cb = cb

    async def connect(self):
        self.connected = True

    def is_connected(self):
        return self.connected

    async def disconnect(self):
        self.connected = False

    def __getattr__(self, name):
        async def call(*a):
            self.calls.append((name, *a))
            if name == "power_off":
                self.tv_state.is_on = False
        return call


async def test_webos_driver():
    d = make("webos", host="tv", client_key="k", inputs={"avr": "HDMI_2"}, apps={"netflix": "netflix"})
    fake = FakeWebOs()
    d._make_client = lambda: fake
    await d.refresh()
    assert d.state["power"] == "on" and d.state["input"] == "avr" and d.state["volume"] == 12
    await d.execute("set_input", input="avr")
    await d.execute("launch_app", app="netflix")
    await d.execute("select")
    await d.execute("power_off")
    assert ("set_input", "HDMI_2") in fake.calls
    assert ("launch_app", "netflix") in fake.calls
    assert ("button", "ENTER") in fake.calls
    assert d.state["power"] == "off"


# --- Generated IR codes ----------------------------------------------------------

def test_jvc_ir_generation():
    t = jvc_timings(0x73, 0x05, repeats=0)
    assert t[:2] == [8400, 4200]
    bits = [1 if t[i] == 1574 else 0 for i in range(3, 3 + 32, 2)]
    addr = sum(b << i for i, b in enumerate(bits[:8]))
    cmd = sum(b << i for i, b in enumerate(bits[8:]))
    assert (addr, cmd) == (0x73, 0x05)
    assert len(jvc_timings(0x73, 0x05)) == len(t) + 2 * (len(t) - 2)


def test_generated_codes_for_blasters():
    t = parse_generated("jvc:73:06")
    pkt = to_broadlink(t)
    assert pkt[0] == 0x26 and int.from_bytes(pkt[2:4], "little") == len(pkt) - 4
    assert _decode_code("jvc:73:06") == pkt
    params = to_sendir_params(t).split(",")
    assert params[:3] == ["38000", "1", "1"] and len(params[3:]) % 2 == 0
    assert parse_generated("JgBQAAAB") is None


def test_nec32_matches_standard_nec():
    # LG's power code: logged as 0x20DF10EF, i.e. NEC address 0x04, command 0x08
    assert parse_generated("nec32:20DF10EF") == nec_timings(0x04, 0x08)
    assert parse_generated("20DF10EF:NEC:32") == nec_timings(0x04, 0x08)
    assert parse_generated("nec32:0x20df10ef") == nec_timings(0x04, 0x08)


def test_nec32_extended_address():
    # SMSL amp power (code set A): extended NEC, address bytes 0x12 0x34, command 0x01
    t = parse_generated("482C807F:NEC:32")
    assert t[:2] == [9000, 4500] and len(t) == 2 + 64 + 2
    bits = [1 if t[i] == 1687 else 0 for i in range(3, 3 + 64, 2)]
    byte = [sum(b << k for k, b in enumerate(bits[n:n + 8])) for n in range(0, 32, 8)]   # LSB first on air
    assert byte == [0x12, 0x34, 0x01, 0xFE]
    assert _decode_code("nec32:482C807F") == to_broadlink(t)


async def test_locked_broadlink_explains_how_to_unlock(monkeypatch):
    import sys
    import types

    class Dev:
        is_locked = True

        def auth(self):
            raise AssertionError("should not try to log in to a locked device")

    fake = types.SimpleNamespace(hello=lambda host: Dev())
    monkeypatch.setitem(sys.modules, "broadlink", fake)
    d = BroadlinkIRDriver(DeviceConfig(id="amp", type="broadlink_ir", host="10.0.0.9", codes={"mute_toggle": "nec:04:08"}))
    with pytest.raises(DriverError, match="Lock device"):
        await d.learn_code(timeout=1)
    assert d._dev is None

    class Unlocked(Dev):
        is_locked = False

        def auth(self):
            raise RuntimeError("[Errno -1] Authentication failed")

    fake.hello = lambda host: Unlocked()
    with pytest.raises(DriverError, match="refused the login.*Lock device"):
        await d.learn_code(timeout=1)


def test_bare_nec_value_is_rejected_with_a_hint():
    with pytest.raises(DriverError, match="nec32:482C807F"):
        _decode_code("482C807F")


async def test_ir_code_sequences():
    class FakeGC(GlobalCacheIRDriver):
        async def send_code(self, code):
            self.sent.append(code)

    d = FakeGC(DeviceConfig(id="pj", type="globalcache_ir", host="gc", sequence_delay=0.01,
                            codes={"power_on": "jvc:73:05", "power_off": ["jvc:73:06", "jvc:73:06"]}))
    d.sent = []
    await d.execute("power_off", force=True)
    assert d.sent == ["jvc:73:06", "jvc:73:06"]
    assert "sendir,1:1," in d._build("jvc:73:05")
    assert BroadlinkIRDriver  # imported for coverage of module


# --- Wake-on-LAN reliability -----------------------------------------------------

def test_wake_targets_cover_the_devices_network():
    import ipaddress

    from marquee.drivers.transports import wake_targets
    nets = [ipaddress.ip_network("192.168.1.0/24"), ipaddress.ip_network("10.42.0.0/24")]
    assert wake_targets("192.168.1.30", networks=nets) == ["255.255.255.255", "192.168.1.255", "192.168.1.30"]
    assert wake_targets("10.0.5.9", networks=nets) == ["255.255.255.255", "10.0.5.255", "10.0.5.9"]  # /24 guess
    assert wake_targets("lg-tv.local", networks=nets) == ["255.255.255.255"]


def test_neighbor_mac_reads_the_arp_table():
    from marquee.drivers.transports import neighbor_mac
    table = ("IP address       HW type     Flags       HW address            Mask     Device\n"
             "192.168.1.30     0x1         0x2         64:cb:e9:aa:bb:cc     *        eth0\n"
             "192.168.1.31     0x1         0x0         00:00:00:00:00:00     *        eth0\n")
    assert neighbor_mac("192.168.1.30", table) == "64:CB:E9:AA:BB:CC"
    assert neighbor_mac("192.168.1.31", table) is None


async def test_webos_learns_mac_and_keeps_waking(monkeypatch, tmp_path):
    import marquee.drivers.webos as webos

    sent = []

    async def fake_wake(macs, host=None, broadcast=None):
        sent.append(list(macs))
        return 1

    monkeypatch.setattr(webos, "wake_device", fake_wake)
    monkeypatch.setattr(webos, "neighbor_mac", lambda ip: "64:CB:E9:AA:BB:CC")
    d = make("webos", host="192.168.1.30", wake_on_lan="aa:bb:cc:dd:ee:01", wake_timeout=5)
    d.storage = tmp_path
    fake = FakeWebOs()
    d._make_client = lambda: fake
    await d.refresh()  # TV on: Marquee learns its real MAC
    assert d.wake_macs() == ["AA:BB:CC:DD:EE:01", "64:CB:E9:AA:BB:CC"]

    attempts = {"n": 0}

    async def flaky_connect():
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise OSError("no route to host")
        fake.connected = True

    fake.connected, fake.tv_state.is_on = False, False
    fake.connect = flaky_connect
    await d.execute("power_on")
    assert d.state["power"] == "on"
    assert len(sent) == 2 and sent[0] == ["AA:BB:CC:DD:EE:01", "64:CB:E9:AA:BB:CC"]  # resent while waiting


async def test_webos_power_on_explains_missing_mac(monkeypatch):
    d = make("webos", host="192.168.1.30", wake_timeout=0.1)
    fake = FakeWebOs()

    async def down():
        raise OSError("no route to host")

    fake.connect = down
    d._make_client = lambda: fake
    with pytest.raises(DriverError, match="Wake-on-LAN MAC"):
        await d.execute("power_on")


async def test_webos_saves_the_key_from_an_accepted_prompt(monkeypatch, tmp_path):
    """Accepting the TV's prompt during a normal connect must stick across restarts."""
    import aiowebostv

    made = []

    class Client(FakeWebOs):
        def __init__(self, host, key):
            super().__init__()
            made.append(key)
            self.client_key = key

        async def connect(self):
            self.connected = True
            if not self.client_key:
                self.client_key = "0123456789abcdef0123456789abcdef"   # user pressed Allow on the TV

    monkeypatch.setattr(aiowebostv, "WebOsClient", Client)
    monkeypatch.setattr("marquee.drivers.webos.neighbor_mac", lambda ip: None)
    first = make("webos", host="tv")
    first.storage = tmp_path
    await first.refresh()
    assert made == [None]

    again = make("webos", host="tv")          # restart / settings reload
    again.storage = tmp_path
    await again.refresh()
    assert made[-1] == "0123456789abcdef0123456789abcdef"   # no second prompt

    stale = make("webos", host="tv", client_key="ffffffffffffffffffffffffffffffff")
    stale.storage = tmp_path
    await stale.refresh()
    assert made[-1] == "0123456789abcdef0123456789abcdef"   # the TV's latest key beats an old typed one


def test_webos_ignores_ip_control_keycode_as_client_key():
    assert make("webos", host="tv", client_key="AB12CD34").client_key is None  # IP Control keycode
    assert make("webos", host="tv", client_key="0123456789abcdef0123456789abcdef").client_key


@pytest.mark.parametrize("loop_factory", ["asyncio", "uvloop"])
def test_udp_send_works_on_the_servers_event_loop(loop_factory):
    """uvicorn runs on uvloop, which lacks loop.sock_sendto(): Wake-on-LAN raised NotImplementedError."""
    import socket

    from marquee.drivers.transports import magic_packet, udp_send, wake_device
    factory = None
    if loop_factory == "uvloop":
        uvloop = pytest.importorskip("uvloop")
        factory = uvloop.new_event_loop
    rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    rx.bind(("127.0.0.1", 0))
    rx.settimeout(2)
    port = rx.getsockname()[1]
    with asyncio.Runner(loop_factory=factory) as runner:
        runner.run(udp_send("127.0.0.1", port, b"hello", broadcast=True))
        assert rx.recvfrom(64)[0] == b"hello"
        assert runner.run(wake_device(["64:cb:e9:aa:bb:cc"], "127.0.0.1")) > 0  # the full wake path, too
    rx.close()
    assert magic_packet("64:cb:e9:aa:bb:cc")[:6] == b"\xff" * 6


def test_command_args_for_value_commands():
    """Issue #3: the Devices tab asks for what a command needs, with choices where known."""
    integra = make("integra", host="10.0.0.2")
    args = integra.describe()["command_args"]
    assert args["hdmi_output"][0] == {"name": "output", "type": "text", "required": True,
                                      "choices": ["main", "sub", "both"],
                                      "help": "main / sub / both (codes configurable with ``hdmi_outputs``)."}
    assert args["volume_up"] == [{"name": "steps", "type": "int", "required": False, "default": 1}]
    assert args["mute"][0]["type"] == "bool"
    assert "power_on" not in args
    jvc = make("jvc", host="10.0.0.3")
    assert "hdr10" in jvc.command_args()["picture_mode"][0]["choices"]
    assert jvc.command_args()["lens_memory"][0]["type"] == "int"


def test_volume_range_for_the_slider():
    """Devices that take an absolute level say what range the remote's slider covers."""
    assert make("integra", host="h", max_volume=60).describe()["volume_range"] == {"min": 0, "max": 60.0, "step": 0.5}
    assert make("denon", host="h").describe()["volume_range"] == {"min": 0, "max": 98.0, "step": 0.5}
    assert make("anthem", host="h").describe()["volume_range"]["min"] < 0      # dB scale
    assert make("sony_bravia", host="h").describe()["volume_range"] == {"min": 0, "max": 100, "step": 1}
    # IR has no absolute level: no slider
    assert make("broadlink_ir", host="h").describe()["volume_range"] is None



async def test_roku_refused_keypress_explains_the_setting():
    """A 403 means "Control by mobile apps" is off or Limited, not that the TV is offline."""
    import httpx

    d = make("roku", host="10.0.0.9")

    def handler(request):
        return httpx.Response(403, text="ECP command not allowed in Limited mode")
    d.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    with pytest.raises(DriverError, match="Control by mobile apps") as e:
        await d.keypress("InputHDMI1")
    assert "Limited mode" in str(e.value)
    assert d.state["online"] is True
